"""Two sides argue about a company, using only saved facts. Written by the AI on this computer, checked by code.

One side speaks for the company and one against it. Each answers the other, and then someone neutral says what is still
open. Nobody wins: a verdict would be advice. A turn that fails the checks is left out.
"""

from engine import outside, research
from engine.evidence import Evidence, as_dicts, number
from leo import checks, client, prompts
from leo.agents import DataAgent, NewsAgent

LENGTH = "three or four"
STEPS = [  # (who, what they are asked)
    ("The case for", "Make the strongest honest case for {name} as a business and a share, from the evidence marked "
                     "FOR and anything else here that supports it."),
    ("The case against", "Make the strongest honest case against {name}, from the evidence marked AGAINST and anything "
                         "else here that supports it. Answer the case for it, which was:\n{last}"),
    ("The case for, answering", "Answer the case against {name}, which is below. Admit a point that the evidence does "
                                "not let you answer.\n{last}"),
    ("The case against, answering", "Answer the case for {name}, which is below. Admit a point that the evidence does "
                                    "not let you answer.\n{last}"),
    ("What is still open", "You are neutral. Both sides are below. Say what they really disagree about, which facts "
                           "neither side has, and what in the next results or notices would settle it. Do not say who "
                           "is right.\n{last}"),
]
REASON = "Your own reason, tested"
TEST = ("The newest item, {id}, is the reason the owner of {name} wrote down for owning it. It is their opinion, not a "
        "fact. Say which other evidence supports it, which speaks against it, and which part the evidence cannot tell.")


def evidence(found: dict) -> list[Evidence]:
    """The points of both sides, then the chart and the news, which belong to neither."""
    symbol = found["symbol"]
    items = [Evidence("fundamental", f"{side.upper()}: {p['text']}", p["source"], p["time"], p["url"], symbol)
             for side in (research.FOR, research.AGAINST) for p in found[side]]
    assumes = found["price_assumes"]
    if assumes["growth_pct"] is not None:
        items.append(Evidence(
            "fundamental", f"Today's price fits cash flow that grows {assumes['growth_pct']:.0f}% a year for "
            f"{assumes['years']} years, for an owner who wants {assumes['wanted_pct']:.0f}% a year.",
            "Calculated from the price and company reports", found["day"], symbol=symbol))
    around = found["outside"]
    if line := outside.mood_line(around["mood"]):
        items.append(Evidence("mood", line, "StockTwits", found["day"], symbol=symbol))
    items += [Evidence("odds", outside.bet_line(b), "Polymarket", found["day"], symbol=symbol) for b in around["bets"]]
    return number([*items, *DataAgent().chart(symbol)[:3], *NewsAgent().recent([symbol], days=30, limit=5)])


def _turn(question: str, facts: list[Evidence]) -> str | None:
    """One turn that passed the checks, or None after two tries. Raises ConnectionError if there is no AI."""
    issues: list[str] = []
    for _ in range(2):
        text = client.write(prompts.SYSTEM.format(length=LENGTH), prompts.user(question, facts, issues))
        if text is None:
            raise ConnectionError
        issues = checks.problems(text, facts)
        if not issues:
            return text
    return None


def run(found: dict, tell=lambda words: None) -> dict:
    """`found` is research.build(). Without a local AI there are no turns, and the lists of points are the answer."""
    facts, turns, said = evidence(found), [], {}
    result = {"turns": turns, "evidence": as_dicts(facts), "left_out": 0, "ai": True}
    if not found["for"] and not found["against"]:
        return result
    try:
        for step, (who, task) in enumerate(STEPS):
            # Each answers the last thing the other side said. The neutral one hears both.
            heard = [said.get(1), said.get(2), said.get(3)] if step == 4 else [said.get(step - 1)]
            if step and not any(heard):
                result["left_out"] += 1
                continue
            tell(f"{who}…")
            text = _turn(task.format(name=found["name"], last="\n\n".join(h for h in heard if h)), facts)
            if text:
                said[step] = text
                turns.append({"who": who, "text": text})
            else:
                result["left_out"] += 1
        if found["reason"]:
            tell("Testing your reason…")
            facts = number([*facts, Evidence("portfolio", f"The owner's own reason: {found['reason']}", "You",
                                             symbol=found["symbol"])])
            result["evidence"] = as_dicts(facts)
            text = _turn(TEST.format(name=found["name"], id=facts[-1].id), facts)
            if text:
                turns.append({"who": REASON, "text": text})
            else:
                result["left_out"] += 1
    except ConnectionError:
        result["ai"] = bool(turns)
    return result
