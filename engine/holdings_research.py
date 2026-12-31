"""Every company the user owns, looked at together: what changed, what they share, and why the user owns each.

It uses the rules of engine/research.py and adds none of its own about what is good or bad.
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import UTC, date, datetime

from engine import database, events, funds, market, portfolio, research, screener

FEWEST = 2  # companies that must have the same problem before it is called shared
DAYS_AHEAD = 120  # far enough to hold the next results of every company
# What several companies can have in common: how it is said, and the points it covers.
SHARED = [
    ("Falling profit, or a loss", ("profit",)),
    ("Falling revenue", ("revenue",)),
    ("Heavy debt or interest", ("debt", "interest")),
    ("Profit that did not arrive as cash", ("cash",)),
    ("A profit that rests on something one-time", ("one_time",)),
    ("Warning signs in company notices", ("flag",)),
    ("A price well above similar companies", ("price",)),
    ("A price below its 200-day average", ("trend",)),
    ("A price that swings more than the market", ("swings",)),
]
NOTES = [
    "What changed is about the facts, not about the share price from day to day.",
    "A shared problem does not say that the companies will fall together. It shows what to read about first.",
    "The rules look at each company in the same way, so a problem that is normal in one business can still be listed.",
]


def _topics(points: list[research.Point], results: dict) -> dict[str, research.Point]:
    """The points against a company by topic, the weightiest of each. A year only speaks if the quarter is unknown."""
    found = {}
    for p in points:
        if p.side != research.AGAINST:
            continue
        topic = p.key
        if topic.startswith("flag:"):
            topic = "flag"
        elif topic.startswith(("quarter_", "year_")):
            period, _, topic = topic.partition("_")
            if period == "year" and (results.get("quarter") or {}).get(topic):
                continue
        found.setdefault(topic, p)
    return found


def _shared(companies: list[dict]) -> list[dict]:
    found = []
    for label, topics in SHARED:
        have = [(c, next((c["topics"][t] for t in topics if t in c["topics"]), None)) for c in companies]
        have = [(c, p) for c, p in have if p]
        if len(have) < FEWEST:
            continue
        found.append({"label": label, "share_pct": sum(c["share_pct"] or 0 for c, _ in have),
                      "companies": [{"symbol": c["symbol"], "name": c["name"], "share_pct": c["share_pct"],
                                     "text": p.text} for c, p in have]})
    return sorted(found, key=lambda t: -t["share_pct"])


def _weight(company: dict) -> tuple:
    """The heaviest change first, then the largest holding."""
    since, weights = company["since_last"], {p["key"]: p["weight"] for p in company["for"] + company["against"]}
    return max((weights.get(p["key"], 1) for p in since["new"] + since["gone"]), default=0), company["share_pct"] or 0


def build(today: date | None = None, remember: bool = False) -> dict:
    """`remember` keeps today's points, so that the next visit can say what is new."""
    today = today or datetime.now(UTC).date()
    summary = portfolio.summary()
    held = [h for h in summary["holdings"] if h["quantity"]]
    total = summary["total"]["value"]
    owned = [h for h in held if research.is_company(h)]
    symbols = [h["symbol"] for h in owned]
    with ThreadPoolExecutor(4) as pool:  # most of the wait is for reports that are a day old
        list(pool.map(market.fundamentals, symbols))
    tables = {code: screener.table(code) for code in {h["market"] for h in owned}}
    planned = {}
    for e in events.upcoming(symbols, DAYS_AHEAD):
        if e["kind"] in ("results", "expected"):
            planned.setdefault(e["symbol"], {"date": e["date"], "sure": e["kind"] == "results"})
    companies = []
    for h in owned:
        info = database.instrument(h["symbol"])
        found, points, known, _ = research.weigh(info, today, tables[info["market"]])
        companies.append({
            "symbol": h["symbol"], "name": h["name"], "sector": h["sector"], "currency": h["currency"],
            "share_pct": h["value_inr"] / total * 100 if h["value_inr"] and total else None,
            "for": [asdict(p) for p in points if p.side == research.FOR],
            "against": [asdict(p) for p in points if p.side == research.AGAINST],
            "topics": _topics(points, found["results"]), "quarter": found["results"].get("quarter"),
            "has_numbers": bool(known), "reason": research.reason(h["symbol"]),
            "next_results": planned.get(h["symbol"]),
            "since_last": research.compare_with_last(h["symbol"], points, today.isoformat(), keep=remember)})
    companies.sort(key=lambda c: -(c["share_pct"] or 0))
    shared = _shared(companies)
    for c in companies:
        del c["topics"]
    return {"day": today.isoformat(), "companies": companies, "shared": shared,
            "share_of": f"your {funds.shares_or_money()}",
            "changed": sorted((c for c in companies if c["since_last"] and (
                c["since_last"]["new"] or c["since_last"]["gone"])), key=_weight, reverse=True),
            "first_look": [c["name"] for c in companies if not c["since_last"]],
            "no_reason": [c["symbol"] for c in companies if not c["reason"]],
            "no_numbers": [c["name"] for c in companies if not c["has_numbers"]],
            "no_price": [c["name"] for c in companies if c["share_pct"] is None],
            "left_out": [h["name"] for h in held if not research.is_company(h)], "notes": NOTES}
