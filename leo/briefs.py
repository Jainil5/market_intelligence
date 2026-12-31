"""The morning brief and the weekly report. Written by Python from saved facts, so every number is right."""

from datetime import UTC, date, datetime, timedelta

from engine import checkup, config, database, events, forecasts, funds, market, notify, portfolio, wealth
from engine.text import money, moved
from leo import monthly, worry
from sources import news

INDIA = market.ZONES["IN"]


def _portfolio(changes: dict[str, float], period: str) -> list[str]:
    summary = portfolio.summary()
    held = [h for h in summary["holdings"] if h["price"] is not None and h["quantity"]]
    if not held and not funds.holdings():
        return []
    whole = wealth.build(summary)
    lines = [f"Your portfolio is worth {money(whole['total']['value'], 'INR', 0)}."]
    if f := whole["mutual_funds"]:
        lines[0] = lines[0][:-1] + f", with {money(f['value'], 'INR', 0)} of it in mutual funds."
    ranked = sorted((h for h in held if h["symbol"] in changes), key=lambda h: -abs(changes[h["symbol"]]))
    if ranked:
        lines.append(f"Biggest moves in what you own, {period}: "
                     + ", ".join(f"{h['name']} {moved(changes[h['symbol']])}" for h in ranked[:3]) + ".")
    if summary["not_in_total"]:
        lines.append("Not fully counted: " + ", ".join(sorted({m["symbol"] for m in summary["not_in_total"]})) + ".")
    return lines


def _mix(changes: dict[str, float]) -> list[str]:
    """How the portfolio is spread, and how this week compares with a usual one."""
    c = checkup.build()
    if not c["holdings"]:
        return []
    top = c["holdings"][0]
    lines = [f"Largest holding: {top['name']}, {top['share_pct']:.0f}% of your {funds.shares_or_money()}"]
    held = {h["symbol"]: float(h["value"]) for h in c["holdings"]}
    if len(held) > 1 and held.keys() <= changes.keys():
        before = {s: v / (1 + changes[s] / 100) for s, v in held.items()}
        share = before[top["symbol"]] / sum(before.values()) * 100
        lines[0] += f". With the shares you have now, it was {share:.0f}% a week ago"
        if c["swing"]:
            moved_by = sum(held.values()) - sum(before.values())
            lines.append(f"Prices moved your total by {money(moved_by, 'INR', 0)} this week. A usual week is about "
                         f"{money(c['swing']['usual_week'], 'INR', 0)} up or down.")
    lines[0] += "."
    return lines


def _markets(changes: dict[str, float] | None = None) -> list[str]:
    lines = []
    for code, name in config.MARKETS.items():
        view = market.overview(code)
        if not view["count"]:
            continue
        lead = view["indices"][0] if view["indices"] else None
        if changes is None:
            text = f"{name} on {view['date']}: {view['advancers']} rose and {view['decliners']} fell."
            lines.append(text + (f" {lead['name']} {moved(lead['change_pct'])}." if lead else ""))
        elif lead and lead["symbol"] in changes:
            lines.append(f"{lead['name']} {moved(changes[lead['symbol']])}.")
    return lines


def _own_news(days: int, limit: int) -> list[str]:
    owned = portfolio.owned_symbols()
    since = (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="seconds")
    items = news.important(news.latest(owned, since, limit=200))[:limit]
    lines = [f"• {n['title'][:140]} ({n['source']}) {n['url']}" for n in items]
    return ["News on what you own:", *lines] if lines else []


def _coming_up(today: date) -> list[str]:
    held = events.holdings()
    found = [e for e in events.upcoming(events.mine(), 7, today) if e["kind"] != "expected"]
    lines = [f"• {events.day_name(e['date'])}: {events.line(e, held)}" for e in found[:8]]
    return ["Coming up in the next 7 days:", *lines] if lines else []


def _week_changes(today: date) -> dict[str, float]:
    """Percent change of each symbol from its last close at least 7 days ago to its newest close."""
    cut = (today - timedelta(days=7)).isoformat()
    found = {}
    for row in database.rows(
            """SELECT symbol, (SELECT close FROM candles WHERE symbol = i.symbol AND date <= ? AND date >= ?
                               ORDER BY date DESC LIMIT 1) AS before,
                      (SELECT close FROM candles WHERE symbol = i.symbol AND date > ? ORDER BY date DESC LIMIT 1) AS now
               FROM tracked i""", (cut, (today - timedelta(days=14)).isoformat(), cut)):
        if row["before"] and row["now"]:
            found[row["symbol"]] = (row["now"] / row["before"] - 1) * 100
    return found


def morning(today: date) -> str:
    owned = {s: market.quote(s) for s in portfolio.owned_symbols()}
    changes = {s: float(q["change_pct"]) for s, q in owned.items() if q and q["change_pct"] is not None}
    lines = _portfolio(changes, "in their latest session")
    if lines and changes:
        found = worry.build(today)
        lines[1:1] = [] if found["prices_old"] else [found["today"]]
        lines += [one] if (one := worry.one_line(found)) else []
    lines += _markets() + _coming_up(today) + _own_news(1, 5)
    return "\n".join(lines or ["No prices are saved yet. Run: mi download"])


def weekly(today: date) -> str:
    changes = _week_changes(today)
    lines = (_portfolio(changes, "over the past week") + _mix(changes) + _markets(changes) + _coming_up(today)
             + _own_news(7, 8))
    fired = database.rows("SELECT COUNT(*) AS n FROM notifications WHERE kind = 'alert' AND created_at >= ?",
                          ((datetime.now(UTC) - timedelta(days=7)).isoformat(timespec="seconds"),))[0]["n"]
    if fired:
        lines.append(f"Alerts this week: {fired}.")
    record = forecasts.track_record(1)
    if record["forecasts"]:
        lines.append(f"Next-day model estimates checked so far: {record['forecasts']:,}. {record['verdict']}.")
    return "\n".join(lines or ["No prices are saved yet. Run: mi download"])


def make(kind: str, today: date | None = None) -> bool:
    """Save today's brief as a notification. Returns False if it already exists."""
    today = today or datetime.now(INDIA).date()
    title, text = {"morning": ("Morning brief", morning), "weekly": ("Weekly report", weekly),
                   "monthly": ("Review of", monthly.write)}[kind]
    key, when = f"{kind}:{today}", f", {today:%d %b %Y}"
    if kind == "monthly":  # once for each month, on whichever day the laptop is first on
        month = monthly.before(today)
        key, when = f"monthly:{month}", f" {monthly.name(month)}"
    with database.connect() as db:
        if db.execute("SELECT 1 FROM notifications WHERE key = ?", (key,)).fetchone():
            return False
    body = text(today)
    if not body:
        return False
    with database.connect() as db:
        return notify.queue(db, "brief", f"{title}{when}", body, key=key)
