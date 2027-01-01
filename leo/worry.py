"""What needs a look today, and how much was checked and put aside. It ranks; it never says what to do."""

import json
from datetime import date, datetime, timedelta
from decimal import Decimal

from engine import checkup, database, events, funds, market, notify, portfolio, redflags, results_day, taxwatch
from engine.text import money, moved
from leo import detective, mywhy

MOST = 3  # a longer list is no longer a short list. Serious flags are always shown, however many there are
MATTERS_PCT = Decimal("0.5")  # percent of the whole portfolio from which one stock's move is worth a look
LARGE_PCT = 10  # percent of the portfolio from which a holding's smaller news is worth a look
SETTING, TOLD = "one_message", "worry_told"


def one_message() -> bool:
    found = database.rows("SELECT value FROM settings WHERE key = ?", (SETTING,))
    return bool(found) and found[0]["value"] == "1"


def set_one_message(on: bool) -> None:
    with database.connect() as db:
        db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (SETTING, "1" if on else "0"))


def _inr(amount) -> str:
    return money(abs(amount), "INR", 0)


def _day(found: dict, week: float | None) -> tuple[str, bool | None]:
    """The day's move next to a usual one, and whether it was far outside it."""
    usual = mywhy.usual_day(week)
    if not found["holdings"]:
        return mywhy.line(found), None
    if not usual:
        return mywhy.line(found), None
    times = float(abs(found["total"])) / usual
    if times < 1.5:
        said = f"That is within what is usual for your holdings, about {_inr(usual)} a day up or down."
    else:
        said = f"That is {times:.1f} times a usual day for your holdings, which is about {_inr(usual)}."
    return f"{mywhy.line(found)} {said}", times >= 2.5


def build(today: date | None = None) -> dict:
    today = today or datetime.now(market.ZONES["IN"]).date()
    owned = portfolio.owned_symbols()
    why = mywhy.build(reasons=0)
    check = checkup.build()
    total = check["total"] if check["holdings"] else None
    share = {h["symbol"]: h["share_pct"] for h in check["holdings"]}
    shown, aside = [], []

    def put(item: dict, enough: bool, reason: str = "") -> None:
        key = item.pop("key", f"{item['kind']}:{item['symbol']}")
        (shown if enough else aside).append(
            {"url": None, "source": "", "level": "look", "amount": None, **item, "aside": reason, "key": key})

    for f in redflags.find(owned, 7, today):
        serious = f["level"] == redflags.SERIOUS
        put({"kind": "flag", "key": f"flag:{f['symbol']}:{f['kind']}", "level": f["level"],
             "symbol": f["symbol"], "title": f"{f['name']}: {f['label'].lower()}",
             "text": f"{f['meaning']} Notice of {f['date']}: {f['title']}", "source": f["source"], "url": f["url"],
             "amount": total * share[f["symbol"]] / 100 if f["symbol"] in share else None},
            serious or share.get(f["symbol"], 0) >= LARGE_PCT, "common, and a small part of your "
            + funds.shares_or_money())

    for r in results_day.fresh(events.mine(), today):
        put({"kind": "results", "key": results_day.key(r), "symbol": r["symbol"],
             "title": f"{r['name']} gave its results", "text": results_day.summary(r), "source": r["source"],
             "url": r["url"] or r["announced"]["url"],
             "amount": total * share[r["symbol"]] / 100 if r["symbol"] in share else None}, True)

    old = mywhy.is_old(why, today)
    unusual = {c["symbol"]: c for code in detective.MARKETS for c in detective.cases(code)["cases"]
               if c["symbol"] in owned and (today - date.fromisoformat(c["date"])).days <= 4}
    for h in [] if old else why["holdings"]:
        c = unusual.pop(h["symbol"], None)
        large = total and abs(h["change"]) / total * 100 >= MATTERS_PCT
        if c and c["date"] == h["date"]:
            reason = c["evidence"][0] if c["evidence"] else None
            put({"kind": "move", "key": f"move:{h['symbol']}:{h['date']}", "symbol": h["symbol"],
                 "amount": abs(h["change"]),
                 "title": f"{h['name']} {moved(c['change_pct'])}, {c['times_usual']:g} times its usual move",
                 "text": f"It {'added' if h['change'] > 0 else 'took away'} {_inr(h['change'])}. "
                         + (f"At the same time: {reason['text']}" if reason else c["reason"]),
                 "source": reason["source"] if reason else "", "url": reason["url"] if reason else None},
                bool(large), "unusual, but small for your money")
        elif h["change"]:
            put({"kind": "move", "symbol": h["symbol"], "amount": abs(h["change"]),
                 "title": f"{h['name']} {moved(float(h['change_pct']))}", "text": ""}, False, "a usual move for it")

    line = check["limit_pct"]
    for h in check["holdings"]:
        if line is not None and h["share_pct"] > line and h["sector"] != "Index":
            put({"kind": "share", "symbol": h["symbol"], "amount": h["value"],
                 "title": f"{h['name']} is {h['share_pct']:.0f}% of your {funds.shares_or_money()}",
                 "text": f"You asked to be told above {line.normalize():f}%."}, True)

    for t in taxwatch.due(taxwatch.build(today)):
        put({"kind": "tax", "key": t["key"], "symbol": t["symbol"], "title": t["title"], "text": t["text"],
             "amount": t["amount"], "source": "Your trades and the tax rates"}, True)

    held = events.holdings()
    for e in events.upcoming(owned, 1, today):
        if e["kind"] != "expected":
            put({"kind": "event", "symbol": e["symbol"], "title": f"{events.day_name(e['date'])}: {e['name']}",
                 "text": events.line(e, held), "source": e["source"], "url": e["url"],
                 "amount": total * share[e["symbol"]] / 100 if e["symbol"] in share else None},
                e["kind"] == "results" and share.get(e["symbol"], 0) >= LARGE_PCT, "a planned date")

    # Money at stake is not the same for a tax date and a red flag, so the kind decides first.
    order = {"flag": 1, "results": 2, "move": 3, "tax": 4, "event": 5, "share": 6}
    shown.sort(key=lambda i: (i["level"] != redflags.SERIOUS, order[i["kind"]], -(i["amount"] or 0)))
    most = max(MOST, sum(i["level"] == redflags.SERIOUS for i in shown))
    for i in shown[most:]:
        aside.append({**i, "aside": "less pressing than the ones above"})
    text, far = _day(why, check["swing"]["usual_week"] if check["swing"] else None)
    return {"date": today.isoformat(), "owned": len(owned), "look": shown[:most], "aside": aside,
            "notices_checked": redflags.checked(owned, 7, today), "today": text, "unusual_day": bool(far),
            "prices_old": old and bool(owned),
            "why": {k: why[k] for k in ("date", "total", "market", "sectors", "own")}, "one_message": one_message()}


def headline(found: dict) -> str:
    n = len(found["look"])
    if not found["owned"]:
        return "Add what you own on the Portfolio tab first."
    if n:
        return f"{n} thing{'' if n == 1 else 's'} to look at. {len(found['aside'])} put aside."
    return f"Nothing stood out. {len(found['aside'])} small thing{'' if len(found['aside']) == 1 else 's'} put aside."


def one_line(found: dict) -> str:
    """For the morning brief."""
    if found["look"]:
        first = found["look"][0]
        return f"One thing to check: {first['title']}. {first['text']}" + (f" {first['url']}" if first["url"] else "")
    return ""


def tell(now: datetime) -> bool:
    """The one evening message. Nothing is sent when there is nothing to say."""
    found = build(now.date())
    tomorrow = (now.date() + timedelta(days=1)).isoformat()
    held = events.holdings()
    dates = [e for e in events.upcoming(events.mine(), 0, date.fromisoformat(tomorrow)) if e["kind"] != "expected"]
    # A serious flag was told the moment it was found, and planned dates have their own lines.
    items = [i for i in found["look"] if i["kind"] != "event" and i["level"] != redflags.SERIOUS]
    told = _told(now.date())
    fresh = [i for i in items if i["key"] not in told]
    if not fresh and not dates and not found["unusual_day"]:
        return False
    lines = [found["today"]] if not found["prices_old"] else []
    lines += [f"• {i['title']}. {i['text']}" + (f" {i['url']}" if i["url"] else "") for i in fresh]
    if dates:
        lines += [f"Tomorrow, {events.day_name(tomorrow)}:", *(f"• {events.line(e, held)}" for e in dates)]
    if found["aside"]:
        lines.append(f"Put aside: {len(found['aside'])}. See the What matters tab.")
    title = f"{len(fresh)} to look at" if fresh else "Tomorrow" if dates else "An unusual day"
    with database.connect() as db:
        new = notify.queue(db, "worry", title, "\n".join(lines), key=f"worry:{now.date()}")
        if new:
            told |= {i["key"]: now.date().isoformat() for i in fresh}
            db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (TOLD, json.dumps(told)))
        return new


def _told(today: date) -> dict[str, str]:
    """What an earlier evening message said, so that it is not said again for a month."""
    saved = database.rows("SELECT value FROM settings WHERE key = ?", (TOLD,))
    since = (today - timedelta(days=30)).isoformat()
    return {k: day for k, day in json.loads(saved[0]["value"]).items() if day >= since} if saved else {}
