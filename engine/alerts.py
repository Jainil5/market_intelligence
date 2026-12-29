"""Price, RSI and buy-price alerts. Python decides when one is due; no AI is involved.

An alert fires once when its condition becomes true. It gets ready again only after the value has clearly
moved back, so a price wobbling around the line does not send the same message over and over.
"""

import logging
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation

import pandas as pd

from engine import database, indicators, market, notify, portfolio
from engine.text import money

log = logging.getLogger(__name__)

CONDITIONS = {
    "price_above": "price is at or above {price}",
    "price_below": "price is at or below {price}",
    "rsi_above": "RSI is at or above {value}",
    "rsi_below": "RSI is at or below {value}",
    "up_from_buy_price": "price is {value}% or more above your average buy price",
    "down_from_buy_price": "price is {value}% or more below your average buy price",
}
TOO_OLD = timedelta(days=5)


def describe(alert: dict) -> str:
    info = database.instrument(alert["symbol"])
    value = Decimal(alert["value"])
    return f"{info['name']}: " + CONDITIONS[alert["condition"]].format(
        price=money(value, info["currency"]), value=f"{value.normalize():f}")


def validate(symbol: str, condition: str, value) -> dict:
    """A checked alert, not saved yet."""
    info = database.instrument(symbol)
    if condition not in CONDITIONS:
        raise ValueError(f"Condition must be one of {', '.join(CONDITIONS)}")
    try:
        number = Decimal(str(value).strip().replace(",", ""))
    except InvalidOperation as e:
        raise ValueError(f"Not a number: {value!r}") from e
    if not number.is_finite() or not 0 < number < Decimal("1e12"):
        raise ValueError("The value must be above 0")
    if condition.startswith("rsi") and number >= 100:
        raise ValueError("RSI is always between 0 and 100")
    if condition == "down_from_buy_price" and number >= 100:
        raise ValueError("A price cannot fall by 100% or more")
    alert = {"symbol": info["symbol"], "condition": condition, "value": str(number)}
    return {**alert, "text": describe(alert)}


def create(symbol: str, condition: str, value) -> dict:
    alert = validate(symbol, condition, value)
    with database.connect() as db:
        new_id = db.execute("INSERT INTO alerts (symbol, condition, value, created_at) VALUES (?,?,?,?)",
                            (alert["symbol"], condition, alert["value"], database.now())).lastrowid
    return get(new_id)


def get(alert_id: int) -> dict:
    found = [a for a in every() if a["id"] == alert_id]
    if not found:
        raise database.NotFound(f"No alert {alert_id}")
    return found[0]


def every() -> list[dict]:
    return [{**a, "active": bool(a["active"]), "ready": bool(a["ready"]), "text": describe(a)}
            for a in database.rows("SELECT * FROM alerts ORDER BY id DESC")]


def set_active(alert_id: int, active: bool) -> dict:
    """Pause or resume. A resumed alert is ready to fire again."""
    get(alert_id)
    with database.connect() as db:
        db.execute("UPDATE alerts SET active = ?, ready = 1 WHERE id = ?", (int(active), alert_id))
    return get(alert_id)


def delete(alert_id: int) -> None:
    get(alert_id)
    with database.connect() as db:
        db.execute("DELETE FROM alerts WHERE id = ?", (alert_id,))


def _reading(alert: dict, quote: dict, average: Decimal | None) -> tuple[Decimal, Decimal, str] | None:
    """(value now, the line it must cross, value in words), or None if it cannot be measured."""
    line, price = Decimal(alert["value"]), quote["price"]
    if alert["condition"].startswith("price"):
        return price, line, f"The price is {money(price, quote['currency'])}"
    if alert["condition"].startswith("rsi"):
        bars = market.candles(alert["symbol"])[["date", "close"]]
        if len(bars) < 30:
            return None
        if quote["date"] > bars["date"].iloc[-1]:
            bars = pd.concat([bars, pd.DataFrame([{"date": quote["date"], "close": float(price)}])], ignore_index=True)
        rsi = Decimal(str(round(indicators.rsi(bars["close"]).iloc[-1], 1)))
        return rsi, line, f"RSI is {rsi} and the price is {money(price, quote['currency'])}"
    if not average:
        return None
    change = (price / average - 1) * 100
    side = "above" if change >= 0 else "below"
    words = (f"The price is {money(price, quote['currency'])}, {abs(change):.1f}% {side} your average buy price of "
             f"{money(average, quote['currency'])}")
    return change, -line if alert["condition"].startswith("down") else line, words


def _margin(alert: dict, line: Decimal) -> Decimal:
    """How far back the value must move before the alert is ready again."""
    return line / 100 if alert["condition"].startswith("price") else Decimal(2 if "rsi" in alert["condition"] else 1)


def check() -> int:
    """Check every active alert once. Returns how many fired."""
    active = database.rows("SELECT * FROM alerts WHERE active = 1")
    averages = {p["symbol"]: p["average_price"] for p in portfolio.positions()} if active else {}
    fired = 0
    for alert in active:
        symbol = alert["symbol"]
        try:
            fired += _check_one(alert, market.fresh_quote(symbol, stock_wait=300), averages.get(symbol))
        except Exception:  # one odd alert must not silence the others
            log.exception("Could not check alert %s", alert["id"])
    return fired


def _check_one(alert: dict, quote: dict | None, average: Decimal | None) -> bool:
    if not quote or datetime.now(UTC).date() - date.fromisoformat(quote["date"]) > TOO_OLD:
        return False
    reading = _reading(alert, quote, average)
    if not reading:
        return False
    now, line, words = reading
    rising = alert["condition"].endswith("above") or alert["condition"].startswith("up")
    past = now >= line if rising else now <= line
    margin = _margin(alert, line)
    back = now < line - margin if rising else now > line + margin
    with database.connect() as db:
        if past and alert["ready"]:
            # The condition on `ready` means two checks at the same moment still send one message.
            claimed = db.execute("UPDATE alerts SET ready = 0, last_triggered = ? WHERE id = ? AND ready = 1 "
                                 "AND active = 1", (database.now(), alert["id"])).rowcount
            if claimed:
                notify.queue(db, "alert", f"Alert: {describe(alert)}",
                             f"{words} ({quote['status']}, {quote['time'][:16].replace('T', ' ')}).")
                return True
        elif back and not alert["ready"]:
            db.execute("UPDATE alerts SET ready = 1 WHERE id = ?", (alert["id"],))
    return False
