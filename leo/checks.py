"""Checks on everything the AI writes, before anyone sees it."""

import re

from engine.evidence import Evidence

_CITE = re.compile(r"\[(E\d+)\]")
_CITES = re.compile(r"\[E\d+\](?:[\s,;]*(?:and\s+)?\[E\d+\])*")  # labels in a row belong together
_NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
# Facts such as "your buy price" or "a sell-off" are fine. Telling someone what to do is not.
_ALLOWED = re.compile(r"\b(?:sell-?offs?|buy price|buying price|buybacks?|buy-backs?|holdings?)\b", re.I)
_ADVICE = re.compile(
    r"\b(?:buy|buying|sell|selling|hold on|hold (?:it|this|the|your|on to|onto)|should hold|recommend\w*|"
    r"(?:price|profit) targets?|target price|stop[- ]loss|accumulate|book profits?|good entry|entry point|"
    r"go (?:long|short)|you should|undervalued|overvalued|guaranteed?)\b", re.I)


def _numbers(text: str) -> list[str]:
    return [n.replace(",", "") for n in _NUMBER.findall(text)]


def _supported(number: str, facts: list[str]) -> bool:
    """True if a fact is this number, or rounds to it."""
    places = len(number.partition(".")[2])
    return any(abs(float(number) - float(f)) <= 0.5 * 10 ** -places + 1e-9 if places < len(f.partition(".")[2])
               else float(number) == float(f) for f in facts)


def _wrongly_cited(answer: str, known: dict[str, Evidence]) -> list[str]:
    """Numbers that the label behind them does not lead to, such as "15% [E2]" when only E3 says 15%."""
    wrong, start = [], 0
    for group in _CITES.finditer(answer):
        facts = [n for label in _CITE.findall(group[0]) if label in known for n in _numbers(known[label].text)]
        labels = " ".join(_CITE.findall(group[0]))
        wrong += [f"{n} is not in {labels}" for n in _numbers(answer[start:group.start()]) if not _supported(n, facts)]
        start = group.end()
    return list(dict.fromkeys(wrong))


def advises(text: str) -> str | None:
    """The words in which a text tells someone what to do with an investment, or None."""
    found = _ADVICE.search(_ALLOWED.sub("", text))
    return found and found.group()


def problems(answer: str, evidence: list[Evidence]) -> list[str]:
    """Reasons to reject an answer. Empty means it passed."""
    found = []
    if not answer.strip():
        return ["The answer was empty"]
    known = {e.id: e for e in evidence}
    cited = set(_CITE.findall(answer))
    if not cited:
        found.append("No evidence was cited")
    if unknown := sorted(cited - known.keys()):
        found.append(f"Cited evidence that does not exist: {', '.join(unknown)}")
    if re.search(r"https?://|www\.", answer):
        found.append("Contains a web address; cite evidence labels only")
    facts = [n for e in evidence for n in _numbers(e.text)]
    body = _CITE.sub("", answer)
    if invented := sorted({n for n in _numbers(body) if not _supported(n, facts)}):
        found.append(f"Numbers that are not in the evidence: {', '.join(invented)}")
    elif wrong := _wrongly_cited(answer, known):
        found.append(f"Numbers that are not in the evidence cited right after them: {', '.join(wrong)}")
    if advice := advises(body):
        found.append(f"Sounds like advice: {advice!r}")
    if len(answer) > 1800:
        found.append("Too long")
    return found
