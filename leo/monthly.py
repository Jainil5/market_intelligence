"""The review of a finished month: what it did to the user's money, three things that changed, and one to check.

Every number is worked out in Python from saved trades, prices and notices. It describes; it never says what to do.
"""

from datetime import date, timedelta

import pandas as pd

from engine import checkup, database, events, funds, portfolio, redflags, returns
from engine.text import money
from leo import detective

RECENT = 75  # days; unusual moves are not worked out for months before that


def name(month: str) -> str:
    return f"{date.fromisoformat(month + '-01'):%B %Y}"


def _ends(month: str) -> tuple[str, str]:
    first = date.fromisoformat(month + "-01")
    return first.isoformat(), ((first + timedelta(days=32)).replace(day=1) - timedelta(days=1)).isoformat()


def before(today: date) -> str:
    return (today.replace(day=1) - timedelta(days=1)).isoformat()[:7]


def months(today: date | None = None, most: int = 24) -> list[str]:
    """Finished months since the first trade, newest first."""
    today = today or date.today()
    trades = portfolio.transactions()
    if not trades:
        return []
    first, found, month = min(t["date"] for t in trades)[:7], [], before(today)
    while month >= first and len(found) < most:
        found.append(month)
        month = before(date.fromisoformat(month + "-01"))
    return found


def _figures(lines: pd.DataFrame, start: str, end: str) -> dict | None:
    """What the user and the same money in the index gained between two days."""
    now, then = lines[lines.index <= end], lines[lines.index < start]
    if now.empty or now.index[-1] < start:
        return None
    a, b = now.iloc[-1], then.iloc[-1] if len(then) else pd.Series({"yours": 0.0, "nifty": 0.0, "put_in": 0.0})
    put_in = float(a["put_in"] - b["put_in"])
    return {"put_in": put_in, "gain": float(a["yours"] - b["yours"]) - put_in,
            "nifty_gain": float(a["nifty"] - b["nifty"]) - put_in}


def _gains(stocks: dict[str, dict], names: dict, start: str, end: str) -> list[dict]:
    found = []
    for symbol, days in stocks.items():
        line = pd.Series(days, dtype=float).sort_index()
        now, then = line[line.index <= end], line[line.index < start]
        gain = (now.iloc[-1] if len(now) else 0.0) - (then.iloc[-1] if len(then) else 0.0)
        if abs(gain) >= 1:
            found.append({"symbol": symbol, "name": names[symbol], "gain": float(gain)})
    return sorted(found, key=lambda g: -abs(g["gain"]))


def _headlines(symbol: str, start: str, end: str) -> dict | None:
    """The unusual day of that month with the best evidence, if its notices were saved."""
    if (date.today() - date.fromisoformat(start)).days > RECENT:
        return None
    info = database.instrument(symbol)
    if info["market"] not in detective.MARKETS:
        return None
    days = [c for c in detective.cases(info["market"], back=50)["cases"]
            if c["symbol"] == symbol and start <= c["date"] <= end and c["evidence"]]
    if not days:
        return None
    best = max(days, key=lambda c: c["times_usual"])
    return {"date": best["date"], "change_pct": best["change_pct"], **best["evidence"][0]}


def _changes(month: str, gains: list[dict], flags: list[dict], names: dict) -> list[dict]:
    start, end = _ends(month)
    inr = lambda amount: money(abs(amount), "INR", 0)  # noqa: E731
    recent = (date.today() - date.fromisoformat(start)).days <= RECENT
    found = []
    for f in [f for f in flags if f["level"] == redflags.SERIOUS][:2]:
        found.append({"symbol": f["symbol"], "title": f"{f['name']}: {f['label'].lower()}", "source": f["source"],
                      "text": f"{f['meaning']} Notice of {f['date']}: {f['title']}", "url": f["url"]})
    trades = [t for t in portfolio.transactions() if start <= t["date"] <= end and t["type"] in ("buy", "sell")]
    for g in gains[:2]:
        why = _headlines(g["symbol"], start, end)
        if why:
            text = (f"Its largest unusual day with a notice or news was {why['date']} ({why['change_pct']:+.1f}%): "
                    f"{why['text']}")
        else:
            text = ("No unusual day with a notice or news was found." if recent else
                    "It is too long ago to look for the reason of single days.")
        found.append({"symbol": g["symbol"], "source": why["source"] if why else "", "url": why["url"] if why else None,
                      "title": f"{g['name']} {'added' if g['gain'] > 0 else 'took away'} {inr(g['gain'])}",
                      "text": text})
    if trades:
        bought, sold = (sorted({names[t["symbol"]] for t in trades if t["type"] == k}) for k in ("buy", "sell"))
        found.append({"symbol": None, "source": "Your trades", "url": None,
                      "title": f"You traded {len(trades)} time{'' if len(trades) == 1 else 's'}",
                      "text": " ".join(f"{word}: {', '.join(who)}." for word, who in
                                       (("Bought", bought), ("Sold", sold)) if who)})
    for g in gains[2:3]:
        found.append({"symbol": g["symbol"], "source": "", "url": None, "text": "",
                      "title": f"{g['name']} {'added' if g['gain'] > 0 else 'took away'} {inr(g['gain'])}"})
    return found[:3]


def _to_check(flags: list[dict], used: set[str], today: date) -> dict | None:
    """One thing: a warning first, then results that are coming, then one stock being a large part."""
    for f in flags:
        if f["title"] not in used and f["kind"] != "director_left":
            return {"symbol": f["symbol"], "title": f"{f['name']}: {f['label'].lower()}", "source": f["source"],
                    "text": f"{f['meaning']} Notice of {f['date']}: {f['title']}", "url": f["url"]}
    held = events.holdings()
    for e in events.upcoming(portfolio.owned_symbols(), 31, today):
        if e["kind"] == "results":
            return {"symbol": e["symbol"], "title": f"{e['name']} has results on {e['date']}", "url": e["url"],
                    "text": events.line(e, held), "source": e["source"]}
    c = checkup.build()
    if c["holdings"] and (top := c["holdings"][0])["share_pct"] >= 25 and top["sector"] != "Index":
        return {"symbol": top["symbol"], "url": None,
                "title": f"{top['name']} is {top['share_pct']:.0f}% of your {funds.shares_or_money()}",
                "text": "What happens to it decides much of what happens to your total.", "source": "Your holdings"}
    return None


def build(month: str | None = None, today: date | None = None) -> dict:
    """One finished month, such as 2026-11. The last month of a quarter also has the three months side by side."""
    today = today or date.today()
    possible = months(today)
    month = month or (possible[0] if possible else before(today))
    if possible and month not in possible:
        raise ValueError(f"Choose a finished month from {possible[-1]} to {possible[0]}")
    start, end = _ends(month)
    result = {"month": month, "name": name(month), "currency": "INR", "figures": None, "changes": [], "check": None,
              "quarter": [], "not_counted": [], "with_dividends": False}
    if not possible:
        return result
    past = returns.history(by_stock=True)
    result["not_counted"] = sorted({*past["not_shown"], *(p["symbol"] for p in portfolio.positions()
                                                         if p["symbol"] not in past.get("stocks", {}))})
    if not past["days"] or past["days"][0]["date"] > end:
        return result
    lines = pd.DataFrame(past["days"]).set_index("date")
    result["figures"] = _figures(lines, start, end)
    if not result["figures"]:
        return result
    names = {r["symbol"]: r["name"] for r in database.rows("SELECT symbol, name FROM instruments")}
    gains = _gains(past["stocks"], names, start, end)
    result["gains"] = gains
    # What was held in that month, not what is held today.
    held = {t["symbol"] for t in portfolio.transactions() if t["date"] <= end}
    days = (date.fromisoformat(end) - date.fromisoformat(start)).days
    flags = redflags.find(sorted(held), days, date.fromisoformat(end))
    result["changes"] = _changes(month, gains, flags, names)
    if month == before(today):  # an older month has nothing left to check
        result["check"] = _to_check(flags, {c["text"].split(": ", 1)[-1] for c in result["changes"]}, today)
    if month[5:] in ("03", "06", "09", "12"):
        one = month
        for _ in range(3):
            if figures := _figures(lines, *_ends(one)):
                result["quarter"].insert(0, {"month": one, "name": name(one), **figures})
            one = before(date.fromisoformat(one + "-01"))
    return result


def verdict(found: dict) -> str:
    f = found["figures"]
    if not f:
        return "There are not enough saved prices for this month."
    inr = lambda amount: money(abs(amount), "INR", 0)  # noqa: E731
    made = lambda amount: f"{'gained' if amount >= 0 else 'lost'} {inr(amount)}"  # noqa: E731
    text = f"Your {funds.shares_or_money()} {made(f['gain'])}. " \
           f"The same money in the Nifty 50 would have {made(f['nifty_gain'])}."
    if abs(f["put_in"]) >= 1:
        text += f" You put in {inr(f['put_in'])} more." if f["put_in"] > 0 else ""
    return text


def write(today: date) -> str:
    """The review of last month in plain text, for a message. Empty when there is nothing to review."""
    found = build(today=today)
    if not found["figures"]:
        return ""
    line = lambda c: f"{c['title']}. {c['text']}".strip() + (f" {c['url']}" if c["url"] else "")  # noqa: E731
    lines = [verdict(found)]
    if found["changes"]:
        lines += ["What changed:", *(f"• {line(c)}" for c in found["changes"])]
    if found["check"]:
        lines += ["One thing to check:", f"• {line(found['check'])}"]
    if len(found["quarter"]) == 3:
        inr = lambda amount: money(amount, "INR", 0)  # noqa: E731
        lines += ["The quarter:", *(f"• {q['name']}: you {inr(q['gain'])}, Nifty 50 {inr(q['nifty_gain'])}"
                                    for q in found["quarter"])]
    if found["not_counted"]:
        lines.append(f"Not counted: {', '.join(found['not_counted'])}.")
    return "\n".join(lines)

