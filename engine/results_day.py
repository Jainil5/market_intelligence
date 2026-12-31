"""What a company's newest quarterly results say, what they changed, and how the share price took them."""

import time as clock
from dataclasses import asdict
from datetime import UTC, date, datetime, time, timedelta

from engine import config, database, events, filings, market, notify, research
from sources import sec_edgar, yahoo
from sources.base import SourceError

# A company gives results within about 60 days of a quarter's end, and the next ones over 95 days after it.
OWN_DAYS = 85
NEXT_DAYS = 97  # from the newest quarter saved to the first day the next one can come out
OLD_DAYS = 200
TELL_DAYS, WAIT_DAYS = 7, 10
GROUP_WAIT = timedelta(minutes=45)  # the figures of the whole group often come minutes after the parent company's
ASK_AGAIN = 6 * 3600
CLOSE = {"IN": time(15, 30), "US": time(16, 0)}
_asked: dict[tuple[str, str], float] = {}


def _announcements(symbol: str) -> list[dict]:
    """The days results came out, newest first. `at` is None if only the day is known.

    NSE's data file can follow hours after the news itself, so only its day is used."""
    zone = market.ZONES[database.instrument(symbol)["market"]]
    found = {}
    for e in database.rows("SELECT date, source, url FROM events WHERE symbol = ? AND kind = 'results' AND date <= ?",
                           (symbol, datetime.now(zone).date().isoformat())):
        found[e["date"]] = {"day": e["date"], "at": None, "source": e["source"], "url": e["url"]}
    for n in database.rows("""SELECT n.published_at, n.url FROM news_items n JOIN news_links l ON l.news_id = n.id
                              WHERE l.symbol = ? AND n.source = ? AND n.title LIKE '%(8-K):%financial results%'""",
                           (symbol, sec_edgar.NAME)):
        day = datetime.fromisoformat(n["published_at"]).astimezone(zone).date().isoformat()
        found[day] = {"day": day, "at": n["published_at"], "source": sec_edgar.NAME, "url": n["url"]}
    for f in filings.filed(symbol):
        day = datetime.fromisoformat(f["filed_at"]).astimezone(zone).date().isoformat()
        found[day] = {"day": day, "at": None, "source": "NSE", "url": f["url"]}
    return sorted(found.values(), key=lambda a: a["day"], reverse=True)


def _days(end: str, day: str) -> int:
    return (date.fromisoformat(day) - date.fromisoformat(end)).days


def reaction(symbol: str, said: dict) -> dict | None:
    """The price move in the first session that could know the results. None while that session is not over."""
    code = database.instrument(symbol)["market"]
    bars = market.candles(symbol)
    if bars.empty:
        return None
    first, sessions = said["day"], 2  # only the day is known, so it can be that session or the next
    if said["at"]:
        at, sessions = datetime.fromisoformat(said["at"]).astimezone(market.ZONES[code]), 1
        first = (at.date() + timedelta(days=at.time() >= CLOSE[code])).isoformat()
    close = bars.set_index("date")["close"]
    before, after = close[close.index < first], close[close.index >= first]
    if before.empty or len(after) < sessions:
        return None
    last = after.index[sessions - 1]
    usual = before.tail(250).pct_change().std() * 100
    index = market.candles(research.INDEX[code]).set_index("date")["close"]
    held = {d: index.get(d) for d in (before.index[-1], last)}
    return {"change_pct": float((after.iloc[sessions - 1] / before.iloc[-1] - 1) * 100), "day": last,
            "sessions": sessions, "usual_pct": None if usual != usual else float(usual * sessions ** .5),
            "index": database.instrument(research.INDEX[code])["name"],
            "index_pct": float((held[last] / held[before.index[-1]] - 1) * 100) if all(held.values()) else None}


def _line(facts: dict, field: str, end: str) -> dict | None:
    """One number of the quarter, a year before and a quarter before."""
    have = dict(facts.get(field, []))
    if end not in have:
        return None
    year = research.year_before(facts[field], end)
    last = next((v for e, v in reversed(facts[field]) if 80 <= _days(e, end) <= 100), None)
    change = lambda old: (have[end] / old - 1) * 100 if old and old > 0 else None  # noqa: E731
    return {"now": have[end], "year_before": year, "quarter_before": last, "change_pct": change(year),
            "quarter_change_pct": change(last)}


def build(symbol: str) -> dict | None:
    """The report on the newest quarter, or None if no quarter is known."""
    info = database.instrument(symbol)
    symbol = info["symbol"]
    if info["market"] == "CRYPTO" or info["sector"] == "Index":
        raise ValueError(f"{info['name']} is not a company, so it has no results")
    facts, worked_out, alone = research.facts(symbol)
    ends = [facts[f][-1][0] for f in filings.FIELDS if facts.get(f)]
    if alone:  # newer, but it cannot be put next to the older numbers
        lines = {k: v and {"now": v, "year_before": None, "quarter_before": None, "change_pct": None,
                           "quarter_change_pct": None} for k, v in (("revenue", alone["revenue"]),
                                                                    ("profit", alone["profit"]))}
        end = alone["period_end"]
    elif ends:
        end = max(ends)
        lines = {"revenue": _line(facts, "quarter_revenue", end), "profit": _line(facts, "quarter_profit", end)}
    else:
        return None
    share = lambda key: (lines["profit"][key] / lines["revenue"][key] * 100  # noqa: E731
                         if lines["profit"] and lines["revenue"] and lines["profit"][key] is not None
                         and (lines["revenue"][key] or 0) > 0 else None)
    margin = {k: share(k) for k in ("now", "year_before", "quarter_before")}
    # In India the first notice counts, as the data file can come a day later. In the US the last one does: some
    # companies give a few numbers, such as cars delivered, before the results.
    days = [a for a in _announcements(symbol) if 0 < _days(end, a["day"]) <= OWN_DAYS]
    said = days[-1 if info["market"] == "IN" else 0] if days else None
    mine = next((f for f in filings.filed(symbol) if f["period_end"] == end), None)
    notes = []
    year_ago = next((e for e in worked_out if 350 <= _days(e, end) <= 380), None)
    if _days(end, events.today().isoformat()) > OLD_DAYS:
        notes.append("These are old: no source this app reads has newer quarterly figures for this company.")
    if year_ago:
        notes.append(f"The figures for the quarter to {year_ago} are worked out: the whole year less the other three "
                     "quarters.")
    if alone:
        notes.append("The company's own figures are in, but Yahoo counts this company differently or has not caught "
                     "up. So there is no comparison yet.")
    if info["sector"] == research.FINANCE and lines["revenue"]:
        notes.append("For a bank, revenue is what it earned less the interest it paid.")
    return {"symbol": symbol, "name": info["name"], "currency": info["currency"], "end": end, **lines,
            "margin_pct": margin, "announced": said, "reaction": reaction(symbol, said) if said else None,
            "one_time": mine["one_time"] if mine and mine["one_time"] else None,
            "one_time_known": bool(mine), "changed": None if alone else _changed(info, facts, end),
            "history": {k: [list(p) for p in facts.get(f, [])[-6:]] for f, k in filings.FIELDS.items()},
            "source": "NSE filing" if alone or mine else yahoo.NAME, "url": mine["url"] if mine else None,
            "filed_at": mine["filed_at"] if mine else None,
            "group": bool(mine["consolidated"]) if mine else None, "reason": research.reason(symbol), "notes": notes}


def _changed(info: dict, facts: dict, end: str) -> dict:
    """Which points for and against the company these results added, turned round or ended."""
    def points(known: dict) -> dict[str, dict]:
        found = {"results": research.results(known)}
        return {p.key: asdict(p) for p in research.company_points(info, known, found)}
    before = points({k: [r for r in rows if r[0] < end] for k, rows in facts.items()})
    now = points(facts)
    turned = {k for k in before.keys() & now.keys() if before[k]["side"] != now[k]["side"]}
    return {"new": [now[k] for k in now if k not in before or k in turned],
            "gone": [before[k] for k in before if k not in now or k in turned],
            "same": [now[k] for k in now if k in before and k not in turned]}


def summary(r: dict) -> str:
    """The report in a few sentences."""
    big = lambda v: research.big(v, r["currency"])  # noqa: E731
    parts = []
    for word, line in (("Net profit", r["profit"]), ("revenue" if r["profit"] else "Revenue", r["revenue"])):
        if not line:
            continue
        now, old, change = line["now"], line["year_before"], line["change_pct"]
        amount = big(abs(now))
        if now < 0:
            word = "Net loss"
        if old is None:
            parts.append(f"{word} {amount}")
        elif change is None or now < 0:
            parts.append(f"{word} {amount}, against {f'a loss of {big(-old)}' if old < 0 else big(old)} a year before")
        else:
            parts.append(f"{word} {amount}, {'up' if change >= 0 else 'down'} {abs(change):.0f}% on a year before")
    text = "; ".join(parts) + "."
    if m := r["reaction"]:
        when = "in the first session after" if m["sessions"] == 1 else "over the two sessions around them"
        text += f" The share price {'rose' if m['change_pct'] >= 0 else 'fell'} {abs(m['change_pct']):.1f}% {when}"
        text += "." if m["index_pct"] is None else f", and the {m['index']} {m['index_pct']:+.1f}%."
    return text


def companies(symbols: list[str]) -> list[str]:
    return [s for s in symbols if (i := database.instrument(s))["market"] != "CRYPTO" and i["sector"] != "Index"]


def recent(symbols: list[str] | None = None) -> list[dict]:
    """The newest report of each company the user owns or watches, those that came out last first."""
    found = [r for s in companies(events.mine() if symbols is None else symbols) if (r := build(s))]
    return sorted(found, key=lambda r: (r["announced"] or {"day": r["end"]})["day"], reverse=True)


def waiting(symbols: list[str] | None = None) -> list[dict]:
    """Companies whose results are out while their figures are not here yet."""
    found = []
    for s in companies(events.mine() if symbols is None else symbols):
        said = next(iter(_announcements(s)), None)
        info = database.instrument(s)
        if not said or _days(said["day"], datetime.now(market.ZONES[info["market"]]).date().isoformat()) > WAIT_DAYS:
            continue
        facts, _, alone = research.facts(s)
        ends = [facts[f][-1][0] for f in filings.FIELDS if facts.get(f)]
        newest = max(ends + ([alone["period_end"]] if alone else []), default=None)
        if newest is None or _days(newest, said["day"]) >= NEXT_DAYS:
            found.append({"symbol": s, "name": info["name"], **said})
    return found


def due() -> bool:
    """True if something the user owns or watches gives results today or did yesterday, so it pays to look often."""
    today = events.today()
    marks = ",".join("?" * len(mine := events.mine()))
    return bool(mine and database.rows(
        f"SELECT 1 FROM events WHERE kind = 'results' AND date BETWEEN ? AND ? AND symbol IN ({marks})",
        ((today - timedelta(days=1)).isoformat(), today.isoformat(), *mine)))


def refresh() -> list[str]:
    """Look for new results. Returns one line for each source that failed."""
    if config.is_demo():
        return []
    failures = filings.refresh()
    for w in waiting():
        key = (str(database.path()), w["symbol"])
        if clock.monotonic() - _asked.get(key, float("-inf")) < ASK_AGAIN:
            continue
        _asked[key] = clock.monotonic()
        info = database.instrument(w["symbol"])
        try:
            market.save_fundamentals(info["symbol"], yahoo.fundamentals(info["yahoo"], info["currency"]), yahoo.NAME)
        except SourceError as e:
            failures.append(f"Results of {info['name']}: {e}")
    return failures


def fresh(symbols: list[str], today: date | None = None) -> list[dict]:
    """Reports that came out in the past week and are complete enough to tell the user about."""
    now, found = datetime.now(UTC), []
    for r in recent(symbols):
        said = r["announced"]
        if not said or not 0 <= _days(said["day"], (today or now.date()).isoformat()) <= TELL_DAYS:
            continue
        if r["group"] is False and now - datetime.fromisoformat(r["filed_at"]) < GROUP_WAIT:
            continue
        found.append(r)
    return found


def key(r: dict) -> str:
    return f"results:{r['symbol']}:{r['end']}"


def tell() -> int:
    """One message for each new report on something the user owns or watches."""
    told = 0
    for r in fresh(events.mine()):
        with database.connect() as db:
            told += notify.queue(db, "results", f"Results: {r['name']}", f"Quarter to {events.day_name(r['end'])}. "
                                 f"{summary(r)} See the Results tab.", key=key(r))
    return told
