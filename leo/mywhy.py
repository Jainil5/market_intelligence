"""Why the user's own money moved: each holding's change in rupees, split into the market, its sector and itself."""

from datetime import date
from decimal import Decimal

from engine import database, market, portfolio
from engine.portfolio import ZERO
from engine.text import money
from leo import detective
from leo.agents import DataAgent, NewsAgent, strength

FEWEST = 5  # stocks needed before a middle one says what a market or sector did
INDEX = {"IN": "NIFTY50", "US": "SP500"}
NOTES = [
    "“The market” is what your shares would have done if each had moved like the typical stock of its market, or like "
    "its index while the day's prices are not all in. “Sectors” is the extra its sector moved. The rest is the stock's "
    "own.",
    "News at the same time is a clue, not proof.",
]


def _changes(code: str, day: str) -> dict[str, tuple[str, float]]:
    """{symbol: (sector, percent)} for one market on one day."""
    return {r["symbol"]: (r["sector"], (r["close"] / r["previous"] - 1) * 100) for r in database.rows(
        """SELECT symbol, sector, close, previous FROM (
             SELECT c.symbol, i.sector, c.date, c.close,
                    LAG(c.close) OVER (PARTITION BY c.symbol ORDER BY c.date) AS previous
             FROM candles c JOIN tracked i USING (symbol)
             WHERE i.market = ? AND i.sector != 'Index' AND c.date BETWEEN date(?, '-10 day') AND ?)
           WHERE date = ? AND previous > 0""", (code, day, day, day))}


def _whole(code: str, day: str, changes: dict) -> tuple[bool, Decimal | None]:
    """(are most prices of that day in, what the index did if they are not)."""
    n = database.rows("SELECT COUNT(*) AS n FROM tracked WHERE market = ? AND sector != 'Index'", (code,))[0]["n"]
    if len(changes) >= max(FEWEST, n / 2):
        return True, None
    quote = market.quote(INDEX[code]) if code in INDEX else None
    return False, quote["change_pct"] if quote and quote["date"] == day else None


def _middle(values: list[float]) -> Decimal | None:
    if len(values) < FEWEST:
        return None
    values, half = sorted(values), len(values) // 2
    return Decimal(str(values[half] if len(values) % 2 else (values[half - 1] + values[half]) / 2))


def build(reasons: int = 3) -> dict:
    """The latest session. The parts always add up to the total, to the paisa."""
    market.freshen([*portfolio.owned_symbols(), *INDEX.values()])  # first, so no price changes half way through
    summary = portfolio.summary()
    rates = {"INR": Decimal(1), "USD": summary["usd_inr"]["rate"] if summary["usd_inr"] else None}
    held = [h for h in summary["holdings"] if h["today_change"] is not None and rates[h["currency"]]]
    lots = {}
    for p in portfolio.positions():
        lots.setdefault(p["symbol"], []).extend(p["lots"])
    known: dict[tuple, dict] = {}
    whole_day: dict[tuple, tuple] = {}
    rows = []
    for h in held:
        quote, rate = market.quote(h["symbol"]), rates[h["currency"]]
        day, change = quote["date"], h["today_change"] * rate
        if (h["market"], day) not in known:
            known[h["market"], day] = _changes(h["market"], day)
            whole_day[h["market"], day] = _whole(h["market"], day, known[h["market"], day])
        everyone, (complete, index) = known[h["market"], day], whole_day[h["market"], day]
        others = {s: v for s, v in everyone.items() if s != h["symbol"]} if complete else {}
        whole = _middle([pct for _, pct in others.values()]) if complete else index
        peers = _middle([pct for sector, pct in others.values() if sector == h["sector"]])
        # Shares bought that day did not take part in the whole move, so only older ones are split.
        older = sum((lot.quantity for lot in lots[h["symbol"]] if lot.date != day), ZERO)
        before = older * quote["previous_close"] * rate
        by_market = before * whole / 100 if whole is not None else ZERO
        by_sector = before * (peers - whole) / 100 if whole is not None and peers is not None else ZERO
        rows.append({"symbol": h["symbol"], "name": h["name"], "sector": h["sector"], "date": day, "change": change,
                     "change_pct": quote["change_pct"], "market": by_market, "sector_part": by_sector,
                     "own": change - by_market - by_sector, "compared": whole is not None,
                     "sector_known": peers is not None, "strength": None, "reason": None, "evidence": []})
    rows.sort(key=lambda r: -abs(r["change"]))
    data, news = DataAgent(), NewsAgent()
    for r in rows[:reasons]:
        if not (move := data.move(r["symbol"])):
            continue
        stories = detective._events(r["symbol"], r["date"], float(r["change_pct"]), float(move["previous_close"]))
        stories += news.around(r["symbol"], r["date"], limit=3)
        r["strength"], r["reason"] = strength(move, stories)
        if not stories and r["strength"] == "Unclear":
            code = move["market"]
            saved = code in detective._FEED and detective._news_saved(code, r["date"])
            r["reason"] = detective.NO_REASON if saved else detective.NOT_SAVED
        r["evidence"] = [{"text": e.text, "source": e.source, "time": e.time, "url": e.url} for e in stories]
    add = lambda key: sum((r[key] for r in rows), ZERO)  # noqa: E731
    return {"currency": "INR", "date": max((r["date"] for r in rows), default=None), "total": add("change"),
            "market": add("market"), "sectors": add("sector_part"), "own": add("own"), "holdings": rows,
            "not_counted": summary["not_in_total"], "notes": NOTES}


def line(found: dict) -> str:
    """The day in one or two sentences."""
    if not found["holdings"]:
        return "Nothing you own has a price for the latest session yet."
    total = found["total"]
    inr = lambda amount: money(abs(amount), "INR", 0)  # noqa: E731
    if abs(total) < 1:
        return "Your portfolio did not change in the latest session."
    word = lambda n: "added" if n > 0 else "took away"  # noqa: E731
    parts = [(abs(found[k]), f"{name} {word(found[k])} {inr(found[k])}") for k, name in
             (("market", "the market"), ("sectors", "sectors"), ("own", "what your stocks did on their own"))
             if abs(found[k]) >= 1]
    text = f"Your holdings {'gained' if total > 0 else 'lost'} {inr(total)}: " + ", ".join(
        p for _, p in sorted(parts, reverse=True)) + "."
    top = found["holdings"][0]
    if len(found["holdings"]) > 1 and abs(top["change"]) >= 1:
        text += f" The largest part was {top['name']}, which {word(top['change'])} {inr(top['change'])}."
    return text


def usual_day(week: float | None) -> float | None:
    """A usual day from a usual week: five days that do not depend on each other."""
    return week / 5 ** 0.5 if week else None


def is_old(found: dict, today: date) -> bool:
    return not found["date"] or (today - date.fromisoformat(found["date"])).days > 4
