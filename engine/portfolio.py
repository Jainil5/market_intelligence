"""Portfolio maths: first in, first out, per account, in Decimal. Brokerage and charges are not included."""

import sqlite3
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

from engine import database, market

ZERO = Decimal(0)
NOTES = [
    "Brokerage and charges are not included.",
    "Dollar amounts are converted to rupees at the latest saved rate, not the rate on the day you bought.",
]


@dataclass
class Lot:
    date: str
    quantity: Decimal
    price: Decimal  # cost per unit


@dataclass
class Sale:
    bought: str
    sold: str
    quantity: Decimal
    cost: Decimal  # for all of these units
    proceeds: Decimal


def replay(transactions: list[dict], sales: list[Sale] | None = None) -> tuple[list[Lot], Decimal]:
    """Open lots and booked profit for one symbol in one account.

    buy/sell: quantity at price. bonus: extra units received at no cost.
    split: quantity is the number of new units for each old one (5 for a 1-into-5 split).
    `sales`, if given, is filled with what each sale used up.
    """
    lots: list[Lot] = []
    booked = ZERO
    for t in sorted(transactions, key=lambda t: (t["date"], t["id"])):
        quantity, price = Decimal(t["quantity"]), Decimal(t["price"])
        if t["type"] == "buy":
            # Zerodha does not say when shares were bought, only that it was before today.
            lots.append(Lot("" if t.get("source") == "zerodha" else t["date"], quantity, price))
        elif t["type"] == "bonus":
            if not lots:
                raise ValueError(f"Bonus on {t['date']} but no units were held then")
            lots.append(Lot(t["date"], quantity, ZERO))
        elif t["type"] == "split":
            if not lots:
                raise ValueError(f"Split on {t['date']} but no units were held then")
            for lot in lots:
                lot.quantity *= quantity
                lot.price /= quantity
        else:
            held = sum((lot.quantity for lot in lots), ZERO)
            if quantity > held:
                raise ValueError(f"Cannot sell {quantity} on {t['date']}: only {held.normalize():f} held then")
            left = quantity
            while left:
                used = min(left, lots[0].quantity)
                booked += used * (price - lots[0].price)
                if sales is not None:
                    sales.append(Sale(lots[0].date, t["date"], used, used * lots[0].price, used * price))
                lots[0].quantity -= used
                left -= used
                if not lots[0].quantity:
                    lots.pop(0)
    return lots, booked


def _number(value, label: str, minimum_exclusive: bool = True) -> Decimal:
    try:
        number = Decimal(str(value).strip().replace(",", ""))
    except InvalidOperation as e:
        raise ValueError(f"{label} is not a number: {value!r}") from e
    if not number.is_finite() or number < 0 or (minimum_exclusive and number == 0) or number > Decimal("1e12"):
        raise ValueError(f"{label} must be {'above' if minimum_exclusive else 'at least'} 0")
    return number


def insert(db: sqlite3.Connection, *, symbol: str, type: str, quantity, price=0, date: str,
           account: str = "Main", source: str = "manual", note: str = "", fingerprint: str | None = None) -> int:
    """Validate and add one transaction inside the caller's database transaction."""
    symbol, account = symbol.strip().upper(), account.strip() or "Main"
    if not db.execute("SELECT 1 FROM instruments WHERE symbol = ?", (symbol,)).fetchone():
        raise ValueError(f"Unknown symbol {symbol!r}. Add it as an instrument first.")
    if type not in ("buy", "sell", "bonus", "split"):
        raise ValueError(f"Unknown transaction type {type!r}")
    quantity = _number(quantity, "Quantity")
    price = _number(price, "Price") if type in ("buy", "sell") else ZERO
    day = _date(date)
    return db.execute(
        "INSERT INTO transactions (symbol,type,quantity,price,date,account,source,note,fingerprint) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (symbol, type, str(quantity), str(price), day, account, source, note.strip(), fingerprint),
    ).lastrowid


def _date(value: str) -> str:
    day = date.fromisoformat(value)
    if day > date.today():
        raise ValueError(f"Date {day} is in the future")
    return day.isoformat()


def check(db: sqlite3.Connection, symbol: str, account: str) -> None:
    """Raise if the history no longer adds up, for example more sold than was held."""
    found = db.execute("SELECT * FROM transactions WHERE symbol = ? AND account = ?", (symbol, account))
    try:
        replay([dict(r) for r in found])
    except ValueError as e:
        raise ValueError(f"{symbol}: {e}") from e


def add(**fields) -> dict:
    with database.connect() as db:
        new_id = insert(db, **fields)
        row = dict(db.execute("SELECT * FROM transactions WHERE id = ?", (new_id,)).fetchone())
        check(db, row["symbol"], row["account"])
    return row


def delete(transaction_id: int) -> None:
    with database.connect() as db:
        row = db.execute("SELECT * FROM transactions WHERE id = ?", (transaction_id,)).fetchone()
        if not row:
            raise database.NotFound(f"No transaction {transaction_id}")
        db.execute("DELETE FROM transactions WHERE id = ?", (transaction_id,))
        check(db, row["symbol"], row["account"])


def transactions(symbol: str | None = None) -> list[dict]:
    return database.rows("SELECT * FROM transactions WHERE ? IS NULL OR symbol = ? ORDER BY date, id",
                         (symbol, symbol))


def owned_symbols() -> list[str]:
    return [h["symbol"] for h in positions() if h["quantity"]]


def positions() -> list[dict]:
    """Holdings before prices are applied, one per symbol across all accounts."""
    groups: dict[str, dict[str, list[dict]]] = defaultdict(lambda: defaultdict(list))
    for t in transactions():
        groups[t["symbol"]][t["account"]].append(t)
    result = []
    for symbol, accounts in sorted(groups.items()):
        lots, booked = [], ZERO
        for history in accounts.values():
            account_lots, account_booked = replay(history)
            lots += account_lots
            booked += account_booked
        quantity = sum((lot.quantity for lot in lots), ZERO)
        cost = sum((lot.quantity * lot.price for lot in lots), ZERO)
        result.append({
            "symbol": symbol, "quantity": quantity, "cost": cost, "booked_profit": booked, "lots": lots,
            "average_price": cost / quantity if quantity else None, "accounts": sorted(accounts),
            "notes": [t["note"] for history in accounts.values() for t in history if t["note"]],
        })
    return result


def summary() -> dict:
    """Every holding with its price, and one total in rupees.

    A holding without a price or an exchange rate is listed in `not_in_total` and left out of both the
    cost and the value, so the profit shown is never wrong because of a gap in the data.
    """
    holdings, missing = [], []
    total = {k: ZERO for k in ("value", "cost", "paper_profit", "today_change", "booked_profit")}
    split_market: dict[str, Decimal] = defaultdict(lambda: ZERO)
    split_sector: dict[str, Decimal] = defaultdict(lambda: ZERO)
    split_asset: dict[str, Decimal] = defaultdict(lambda: ZERO)
    rates = {"INR": {"rate": Decimal(1), "date": None, "source": None}, "USD": market.usd_inr()}

    for p in positions():
        info = database.instrument(p["symbol"])
        fx = rates[info["currency"]]
        if fx:
            total["booked_profit"] += p["booked_profit"] * fx["rate"]
        elif p["booked_profit"]:
            missing.append({"symbol": p["symbol"], "reason": "No USD to INR rate for its booked profit"})
        lots = p.pop("lots")
        h = {**info, **p, "price": None, "price_time": None, "price_status": None, "value": None,
             "paper_profit": None, "paper_profit_pct": None, "today_change": None, "value_inr": None}
        holdings.append(h)
        if not h["quantity"]:
            continue
        quote = market.quote(h["symbol"])
        if not quote:
            missing.append({"symbol": h["symbol"], "reason": "No price yet"})
            continue
        price = quote["price"]
        h.update(price=price, price_time=quote["time"], price_status=quote["status"], value=h["quantity"] * price)
        h["paper_profit"] = h["value"] - h["cost"]
        h["paper_profit_pct"] = h["paper_profit"] / h["cost"] * 100 if h["cost"] else None
        if quote["previous_close"] is not None:
            # Units bought today only moved since they were bought.
            h["today_change"] = sum(
                (lot.quantity * (price - (lot.price if lot.date == quote["date"] else quote["previous_close"]))
                 for lot in lots), ZERO)
        if not fx:
            missing.append({"symbol": h["symbol"], "reason": "No USD to INR rate yet"})
            continue
        h["value_inr"] = h["value"] * fx["rate"]
        for key in ("value", "cost", "paper_profit"):
            total[key] += h[key] * fx["rate"]
        if h["today_change"] is None:
            missing.append({"symbol": h["symbol"], "reason": "No recent previous close, so not in today's change"})
        else:
            total["today_change"] += h["today_change"] * fx["rate"]
        split_market[info["market"]] += h["value_inr"]
        split_sector[info["sector"]] += h["value_inr"]
        split_asset["Crypto" if info["market"] == "CRYPTO" else "Stocks"] += h["value_inr"]

    def share(split: dict[str, Decimal]) -> dict[str, Decimal]:
        return {k: v / total["value"] * 100 for k, v in sorted(split.items(), key=lambda kv: -kv[1])}

    return {
        "currency": "INR",
        "total": {**total, "paper_profit_pct": total["paper_profit"] / total["cost"] * 100 if total["cost"] else None},
        "holdings": holdings,
        "split_pct": {"asset": share(split_asset), "market": share(split_market), "sector": share(split_sector)},
        "usd_inr": rates["USD"],
        "not_in_total": missing,
        "notes": NOTES,
    }
