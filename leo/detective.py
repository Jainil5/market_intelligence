"""Market Detective: which stocks moved in an unusual way, and what was filed or reported at the same time.

Worked out by Python from saved prices, filings and news. It never guesses: without evidence it says so.
"""

from datetime import UTC, date, datetime, timedelta

import pandas as pd

from engine import config, database, events, keep, market, notify
from engine.evidence import Evidence
from engine.text import moved
from leo.agents import NewsAgent, strength

MARKETS = ("IN", "US")  # two coins are too few to say what a market did
TIMES_USUAL = 3  # with these two limits, a normal day has about 7 cases in the Nifty 500
AT_LEAST_PCT = 2
NO_REASON = "No clear reason found."
NOT_SAVED = "News of that day was not saved, so there is nothing to check."
_DAYS = 60  # what counts as usual for a stock
_FEED = {"IN": "BSE announcements", "US": "Yahoo Finance"}


@keep.until_changed("candles", *keep.FOLLOWED)
def _moves(code: str, back: int) -> pd.DataFrame:
    """Daily moves of the newest `back` trading days, next to the market, the sector and the stock's own habits."""
    since = (datetime.now(UTC).date() - timedelta(days=150 + back * 2)).isoformat()
    d = pd.DataFrame(database.rows(
        """SELECT c.symbol, i.name, i.sector, c.date, c.close, c.volume FROM candles c JOIN tracked i USING (symbol)
           WHERE i.market = ? AND i.sector != 'Index' AND c.date >= ? ORDER BY c.symbol, c.date""", (code, since)))
    if d.empty:
        return d
    stock, day = d.groupby("symbol"), d.groupby("date")
    d["change"] = stock["close"].pct_change() * 100
    d["previous"] = stock["close"].shift()
    gap = (pd.to_datetime(d["date"]) - pd.to_datetime(stock["date"].shift())).dt.days
    d.loc[gap > 10, "change"] = None  # days are missing, so this is not one day's move
    d["count"], d["market"] = day["change"].transform("count"), day["change"].transform("median")
    d["peers"] = d.groupby(["date", "sector"])["change"].transform("count")
    d["sector_change"] = d.groupby(["date", "sector"])["change"].transform("median")
    d["own"] = d["change"] - d["market"]
    stock = d.groupby("symbol")
    usual = stock["own"].transform(lambda s: s.shift().rolling(_DAYS, min_periods=40).std())
    d["times"] = d["own"].abs() / usual.where(usual > 0)
    average = stock["volume"].transform(lambda s: s.shift().rolling(20).mean())
    d["volume_ratio"] = d["volume"] / average.where(average > 0)
    # A day counts once most stocks have it, so one early price does not make a market.
    sizes = d.groupby("date")["change"].count()
    days = sorted(sizes[(sizes >= 5) & (sizes >= sizes.tail(20).median() / 2)].index)[-back:]
    return d[d["date"].isin(days)]


def _events(symbol: str, day: str, own_pct: float, previous: float) -> list[Evidence]:
    """Results or share events on that day or the trading day before it."""
    d = date.fromisoformat(day)
    before = d - timedelta(days=3 if d.weekday() == 0 else 1)
    found = []
    for e in database.rows("""SELECT * FROM events WHERE symbol = ? AND date BETWEEN ? AND ? AND kind != 'expected'""",
                           (symbol, before.isoformat(), day)):
        if e["kind"] == "dividend" and not (e["date"] == day and e["amount"] and own_pct < 0
                                            and e["amount"] / previous * 100 >= -own_pct / 2):
            continue  # a price falls by about the dividend, so a small one explains nothing
        if e["kind"] in ("results", "meeting", "dividend"):
            found.append(Evidence("filing", f"{e['what']} on {e['date']}.", e["source"], e["date"], e["url"], symbol))
    return found


def _news_saved(code: str, day: str) -> bool:
    """Were filings and headlines being collected around that day? If not, silence means nothing."""
    if code == "IN" and database.rows("SELECT 1 FROM announcements WHERE date = ? LIMIT 1", (day,)):
        return True
    zone = market.ZONES[code]
    start = datetime.combine(date.fromisoformat(day), datetime.min.time(), zone)
    return bool(database.rows("SELECT 1 FROM news_items WHERE source = ? AND published_at >= ? "
                              "AND published_at < ? LIMIT 1",
                              (_FEED[code], start.astimezone(UTC).isoformat(timespec="seconds"),
                               (start + timedelta(days=1)).astimezone(UTC).isoformat(timespec="seconds"))))


@keep.until_changed("candles", "news_items", "news_links", "events", "announcements", *keep.FOLLOWED)
def cases(code: str = "IN", back: int = 1, only: str | None = None) -> dict:
    """Unusual moves of the newest `back` trading days, the user's own stocks first. `only` is one symbol."""
    if code not in MARKETS:
        raise ValueError(f"Market must be one of {', '.join(MARKETS)}")
    moves = _moves(code, back)
    if moves.empty:
        return {"market": code, "days": [], "cases": []}
    mine, agent, found = set(events.mine()), NewsAgent(), []
    saved = {day: _news_saved(code, day) for day in moves["date"].unique()}
    picked = moves[(moves["times"] >= TIMES_USUAL) & (moves["own"].abs() >= AT_LEAST_PCT)]
    if only:
        picked = picked[picked["symbol"] == only]
    for m in picked.to_dict("records"):
        evidence = _events(m["symbol"], m["date"], m["own"], m["previous"])
        evidence += agent.around(m["symbol"], m["date"], limit=4)
        ratio = None if pd.isna(m["volume_ratio"]) else round(m["volume_ratio"], 1)
        level, reason = strength({"times_usual": m["times"], "volume_ratio": ratio, "change_pct": m["change"],
                                  "market_change_pct": m["market"], "market_count": m["count"]}, evidence)
        sector = m["sector_change"] - m["market"]
        with_sector = m["peers"] >= 5 and sector * m["own"] > 0 and abs(sector) >= abs(m["own"]) / 2
        if not evidence and level == "Unclear":
            if with_sector:
                level, reason = "Likely", f"Its sector moved with it: the typical {m['sector']} stock " \
                                          f"{moved(m['sector_change'])}."
            else:
                reason = NO_REASON if saved[m["date"]] else NOT_SAVED
        found.append({
            "symbol": m["symbol"], "name": m["name"], "sector": m["sector"], "date": m["date"], "close": m["close"],
            "change_pct": round(m["change"], 2), "market_change_pct": round(m["market"], 2),
            "times_usual": round(m["times"], 1), "volume_ratio": ratio, "strength": level, "reason": reason,
            "evidence": [{"text": e.text, "source": e.source, "time": e.time, "url": e.url} for e in evidence],
            "mine": m["symbol"] in mine})
    found.sort(key=lambda c: (c["mine"], c["times_usual"]), reverse=True)
    found.sort(key=lambda c: c["date"], reverse=True)
    return {"market": code, "days": sorted(saved, reverse=True), "cases": found}


def line(case: dict) -> str:
    """One case in a sentence or two."""
    volume = f", on {case['volume_ratio']} times its usual volume" if case["volume_ratio"] else ""
    return (f"{case['name']} {moved(case['change_pct'])} while the typical stock {moved(case['market_change_pct'])}. "
            f"That is {case['times_usual']} times its usual daily move{volume}.")


def report(code: str) -> bool:
    """One message about the newest day, if something the user owns or watches is in it. Sent once for each day."""
    found = cases(code)
    mine = [c for c in found["cases"] if c["mine"]]
    if not mine:
        return False
    day = found["days"][0]
    if (datetime.now(UTC).date() - date.fromisoformat(day)).days > 4:
        return False  # old prices are not news
    lines = [f"• {line(c)} " + (f"At the same time: {c['evidence'][0]['text']} {c['evidence'][0]['url'] or ''}".strip()
                                if c["evidence"] else c["reason"]) for c in mine[:6]]
    if more := len(found["cases"]) - len(mine):
        lines.append(f"{more} more in {config.MARKETS[code]}. See the Detective tab.")
    with database.connect() as db:
        return notify.queue(db, "moves", f"Unusual moves in your stocks, {events.day_name(day)}", "\n".join(lines),
                            key=f"moves:{code}:{day}")
