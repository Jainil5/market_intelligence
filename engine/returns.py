"""Return a year on the user's own trades, against the same money in the Nifty 50.

Each time the user bought, the same rupees are put into the index at that day's close. When they sold those shares,
that index holding is sold too. So both sides have the same money at work for the same days.
"""

import math
from bisect import bisect_right
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from engine import database, market, portfolio
from engine.portfolio import ZERO

NOTES = [
    "Dividends are left out on both sides, so both real returns are a little higher.",
    "Your brokerage and taxes are left out too.",
    "If a company you held was broken up, the new company's shares count only if you add them.",
    "Dollar trades are converted to rupees at the rate on the day of each trade.",
]
TOO_SHORT = "A return a year means little until your first trade is a year old and your money has been in for six " \
            "months on average."
GAP = timedelta(days=10)  # the longest that a close or a rate may be out of date


class Series:
    """Daily values with gaps. Asking for a holiday gives the trading day before it."""

    def __init__(self, points: dict[str, Decimal]):
        self.days = sorted(points)
        self.points = points

    def on(self, day: str) -> Decimal | None:
        at = bisect_right(self.days, day) - 1
        if at < 0 or date.fromisoformat(day) - date.fromisoformat(self.days[at]) > GAP:
            return None
        return self.points[self.days[at]]


def yearly(flows: dict[str, Decimal], value: Decimal, today: date) -> float | None:
    """The steady yearly rate (XIRR) that turns the money put in (negative) and taken out into `value` today.

    None if there is no such rate, or more than one, which can happen with unusual patterns of buying and selling.
    """
    times = [((today - date.fromisoformat(day)).days / 365, float(amount)) for day, amount in flows.items() if amount]
    times.append((0.0, float(value)))
    size = sum(abs(a) for _, a in times)
    if not size:
        return None

    def worth(log_rate: float) -> float:  # everything carried forward to today
        return sum(a * math.exp(log_rate * t) for t, a in times) / size
    longest = max(t for t, _ in times)
    limit = min(5.0, 600 / longest) if longest else 5.0
    steps = [-limit + limit * i / 200 for i in range(401)]
    values = [worth(s) for s in steps]
    crossings = [i for i in range(400) if values[i] * values[i + 1] < 0 or values[i] == 0]
    if len(crossings) != 1:
        return None
    low, high = steps[crossings[0]], steps[crossings[0] + 1]
    if values[crossings[0]] == 0:
        return math.expm1(low) * 100
    rising = values[crossings[0]] < 0
    for _ in range(60):
        middle = (low + high) / 2
        if (worth(middle) < 0) == rising:
            low = middle
        else:
            high = middle
    return math.expm1(low) * 100


class _Sum:
    """Money in and out for some trades, and for the same money in the index."""

    def __init__(self):
        self.mine, self.index = defaultdict(lambda: ZERO), defaultdict(lambda: ZERO)
        self.put_in = self.taken_out = self.value = self.index_out = self.index_value = self.rupee_days = ZERO

    def add(self, piece: dict, today: date) -> None:
        cost = piece["cost"]
        self.mine[piece["bought"]] -= cost
        self.index[piece["bought"]] -= cost
        self.put_in += cost
        end = piece["sold"] or today.isoformat()
        self.rupee_days += cost * (date.fromisoformat(end) - date.fromisoformat(piece["bought"])).days
        if piece["sold"]:
            self.mine[end] += piece["worth"]
            self.index[end] += piece["index_worth"]
            self.taken_out += piece["worth"]
            self.index_out += piece["index_worth"]
        else:
            self.value += piece["worth"]
            self.index_value += piece["index_worth"]

    def result(self, today: date) -> dict:
        since = min(self.mine)
        long_enough = ((today - date.fromisoformat(since)).days >= 365
                       and self.put_in and self.rupee_days / self.put_in >= 182)
        gain, index_gain = self.taken_out + self.value - self.put_in, self.index_out + self.index_value - self.put_in
        return {
            "since": since, "put_in": self.put_in, "taken_out": self.taken_out, "value": self.value,
            "gain": gain, "nifty_gain": index_gain, "ahead_by": gain - index_gain,
            "yearly_pct": yearly(self.mine, self.value, today) if long_enough else None,
            "nifty_yearly_pct": yearly(self.index, self.index_value, today) if long_enough else None,
            "too_short": not long_enough,
        }


def against_nifty() -> dict:
    """Totals in rupees, then each stock. A stock with anything missing is left out whole and named in `left_out`."""
    today = date.today()
    groups, left_out = defaultdict(list), {}
    for t in portfolio.transactions():
        groups[(t["symbol"], t["account"])].append(t)
    info = {i["symbol"]: i for i in database.rows(
        "SELECT * FROM instruments WHERE symbol IN (SELECT symbol FROM transactions)")}
    trades: dict[str, list[dict]] = defaultdict(list)
    for (symbol, _), history in groups.items():
        sales: list[portfolio.Sale] = []
        lots, _ = portfolio.replay(history, sales)
        pieces = [{"bought": s.bought, "sold": s.sold, "cost": s.cost, "worth": s.proceeds} for s in sales]
        if lots:
            quote = market.quote(symbol)
            if not quote:
                left_out[symbol] = "No price for it"
                continue
            pieces += [{"bought": lot.date, "sold": None, "cost": lot.quantity * lot.price,
                        "worth": lot.quantity * quote["price"]} for lot in lots]
        if any(not p["bought"] for p in pieces):
            left_out[symbol] = "Loaded from Zerodha without a buy date. Import your tradebook to include it"
            continue
        trades[symbol] += pieces
    trades = {s: p for s, p in trades.items() if s not in left_out}

    empty = {"currency": "INR", "stocks": [], "notes": NOTES}
    if trades:
        dollars = any(info[s]["currency"] == "USD" for s in trades)
        market.history_since(min(p["bought"] for pieces in trades.values() for p in pieces), dollars)
        nifty = Series({r["date"]: Decimal(str(r["close"])) for r in
                        database.rows("SELECT date, close FROM candles WHERE symbol = 'NIFTY50'")})
        latest = market.quote("NIFTY50")
        if latest and latest["date"] not in nifty.points:
            nifty = Series({**nifty.points, latest["date"]: latest["price"]})
        rates = Series({r["date"]: Decimal(r["rate"]) for r in
                        database.rows("SELECT date, rate FROM fx_rates WHERE pair = 'USDINR'")} if dollars else {})
    total, stocks = _Sum(), []
    for symbol, pieces in sorted(trades.items()):
        one = _Sum()
        ready = []
        for p in pieces:
            end = p["sold"] or today.isoformat()
            start_index, end_index = nifty.on(p["bought"]), nifty.on(end)
            start_rate, end_rate = ((rates.on(p["bought"]), rates.on(end)) if info[symbol]["currency"] == "USD"
                                    else (Decimal(1), Decimal(1)))
            if not start_index or not end_index:
                left_out[symbol] = "No Nifty 50 price for the day of a trade"
            elif not start_rate or not end_rate:
                left_out[symbol] = "No USD to INR rate for the day of a trade"
            else:
                cost = p["cost"] * start_rate
                ready.append({**p, "cost": cost, "worth": p["worth"] * end_rate,
                              "index_worth": cost * end_index / start_index})
        if symbol in left_out:
            continue
        for p in ready:
            one.add(p, today)
            total.add(p, today)
        stocks.append({"symbol": symbol, "name": info[symbol]["name"], "held": any(not p["sold"] for p in ready),
                       **one.result(today)})
    missing = [{"symbol": s, "reason": why} for s, why in sorted(left_out.items())]
    if not stocks:
        return {**empty, "left_out": missing}
    return {**empty, **total.result(today), "left_out": missing,
            "stocks": sorted(stocks, key=lambda s: -s["ahead_by"])}
