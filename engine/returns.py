"""Return a year on the user's own trades, against the same money in the Nifty 50.

Each time the user bought, the same rupees are put into the index at that day's close. When they sold those shares,
that index holding is sold too. So both sides have the same money at work for the same days.
"""

import math
from bisect import bisect_right
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

import pandas as pd

from engine import database, jumps, market, portfolio
from engine.portfolio import ZERO

WITHOUT_DIVIDENDS = "Dividends are left out on both sides, because the Nifty 50's are not known that far back."
NOTES = [
    "Dividends are counted before tax. Yours count as cash. The Nifty 50's are put back into the index, as measured by "
    "a real index fund (Nifty BeES).",
    "Your brokerage and taxes are left out.",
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
        self.put_in = self.taken_out = self.value = self.dividends = ZERO
        self.index_out = self.index_value = self.rupee_days = ZERO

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

    def pay(self, day: str, amount: Decimal) -> None:
        self.mine[day] += amount
        self.dividends += amount

    def result(self, today: date) -> dict:
        since = min(self.mine)
        long_enough = ((today - date.fromisoformat(since)).days >= 365
                       and self.put_in and self.rupee_days / self.put_in >= 182)
        gain = self.taken_out + self.dividends + self.value - self.put_in
        index_gain = self.index_out + self.index_value - self.put_in
        return {
            "since": since, "put_in": self.put_in, "taken_out": self.taken_out, "dividends": self.dividends,
            "value": self.value, "gain": gain, "nifty_gain": index_gain, "ahead_by": gain - index_gain,
            "yearly_pct": yearly(self.mine, self.value, today) if long_enough else None,
            "nifty_yearly_pct": yearly(self.index, self.index_value, today) if long_enough else None,
            "too_short": not long_enough,
        }


def units_before(history: list[dict], day: str) -> Decimal:
    """Units held when `day` began. Whoever holds a share then gets the dividend of that day."""
    units = ZERO
    for t in sorted(history, key=lambda t: (t["date"], t["id"])):
        if t["date"] >= day:
            break
        quantity = Decimal(t["quantity"])
        units = units * quantity if t["type"] == "split" else units + (-quantity if t["type"] == "sell" else quantity)
    return units


def nifty(first: str) -> tuple[Series, bool]:
    """The Nifty 50 by day, and whether its dividends are in it."""
    closes = {r["date"]: r["close"] for r in
              database.rows("SELECT date, close FROM candles WHERE symbol = 'NIFTY50' ORDER BY date")}
    fund = {r["date"]: r["close"] for r in
            database.rows("SELECT date, close FROM candles WHERE symbol = 'NIFTYBEES' ORDER BY date")}
    latest = market.quote("NIFTY50")
    if latest:
        closes.setdefault(latest["date"], float(latest["price"]))
    both = sorted(closes.keys() & fund.keys())
    if not both or date.fromisoformat(both[0]) > date.fromisoformat(first) + GAP:
        return Series({d: Decimal(str(c)) for d, c in closes.items()}), False
    # The fund keeps its dividends, so it slowly gains on the index. On a wild day its own price can be a few percent
    # off, so use the typical gap over about a month and the index's own close.
    gap = pd.Series({d: fund[d] / closes[d] for d in both}).rolling(21, center=True, min_periods=1).median()
    gap = gap.reindex(sorted(closes)).ffill().bfill()
    return Series({d: Decimal(str(round(c * gap[d], 8))) for d, c in closes.items()}), True


def _rates(needed: bool) -> Series:
    return Series({r["date"]: Decimal(r["rate"]) for r in
                   database.rows("SELECT date, rate FROM fx_rates WHERE pair = 'USDINR'")} if needed else {})


def _gather() -> dict:
    """Every trade in rupees next to the index, and the dividends. Used by all the views below."""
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
    found = {"today": today, "pieces": {}, "paid": {}, "info": info, "left_out": left_out, "with_dividends": False,
             "groups": groups, "unknown_dividends": [], "index": Series({}), "rates": Series({})}
    if not trades:
        return found
    first = {s: min(p["bought"] for p in pieces) for s, pieces in trades.items()}
    dollars = any(info[s]["currency"] == "USD" for s in trades)
    market.history_since(min(first.values()), dollars)
    market.actions_since(first)
    index, found["with_dividends"] = nifty(min(first.values()))
    rates = _rates(dollars)
    found |= {"index": index, "rates": rates}
    one = Decimal(1)
    for symbol, pieces in sorted(trades.items()):
        ready = []
        rate = rates.on if info[symbol]["currency"] == "USD" else lambda _: one
        for p in pieces:
            end = p["sold"] or today.isoformat()
            start_index, end_index = index.on(p["bought"]), index.on(end)
            start_rate, end_rate = rate(p["bought"]), rate(end)
            if not start_index or not end_index:
                left_out[symbol] = "No Nifty 50 price for the day of a trade"
            elif not start_rate or not end_rate:
                left_out[symbol] = "No USD to INR rate for the day of a trade"
            else:
                cost = p["cost"] * start_rate
                ready.append({**p, "cost": cost, "worth": p["worth"] * end_rate,
                              "index_worth": cost * end_index / start_index})
        if symbol not in left_out:
            found["pieces"][symbol] = ready
    known = {r["symbol"]: r["since"] for r in database.rows("SELECT symbol, since FROM actions_checked")}
    for symbol in found["pieces"]:
        if info[symbol]["market"] == "CRYPTO":
            continue
        if known.get(symbol, "9999") > first[symbol]:
            found["unknown_dividends"].append(symbol)
        rate = rates.on if info[symbol]["currency"] == "USD" else lambda _: one
        for d in reversed(market.dividends(symbol)):
            units = sum((units_before(h, d["date"]) for (s, _), h in groups.items() if s == symbol), ZERO)
            if units and (at := rate(d["date"])):
                found["paid"].setdefault(symbol, []).append(
                    {"date": d["date"], "units": units, "per_share": Decimal(str(d["amount"])),
                     "amount": units * Decimal(str(d["amount"])) * at})
    return found


def against_nifty() -> dict:
    """Totals in rupees, then each stock. A stock with anything missing is left out whole and named in `left_out`."""
    g = _gather()
    today, total, stocks = g["today"], _Sum(), []
    for symbol, pieces in g["pieces"].items():
        one = _Sum()
        for p in pieces:
            one.add(p, today)
            total.add(p, today)
        for d in g["paid"].get(symbol, []) if g["with_dividends"] else []:
            one.pay(d["date"], d["amount"])
            total.pay(d["date"], d["amount"])
        stocks.append({"symbol": symbol, "name": g["info"][symbol]["name"],
                       "held": any(not p["sold"] for p in pieces), **one.result(today)})
    result = {
        "currency": "INR", "notes": NOTES if g["with_dividends"] else [WITHOUT_DIVIDENDS, *NOTES[1:]],
        "with_dividends": g["with_dividends"], "stocks": sorted(stocks, key=lambda s: -s["ahead_by"]),
        "unknown_dividends": g["unknown_dividends"] if g["with_dividends"] else [],
        "left_out": [{"symbol": s, "reason": why} for s, why in sorted(g["left_out"].items())]}
    return {**result, **total.result(today)} if stocks else result


def dividends() -> dict:
    """Dividends on the user's shares, before tax, by the day the share went ex-dividend."""
    g = _gather()
    payments = [{"symbol": s, "name": g["info"][s]["name"], "currency": g["info"][s]["currency"], **p}
                for s, paid in g["paid"].items() for p in paid]
    years: dict[str, Decimal] = defaultdict(lambda: ZERO)
    for p in payments:
        years[p["date"][:4]] += p["amount"]
    year_ago = (g["today"] - timedelta(days=365)).isoformat()
    return {"currency": "INR", "total": sum((p["amount"] for p in payments), ZERO),
            "past_year": sum((p["amount"] for p in payments if p["date"] > year_ago), ZERO),
            "by_year": dict(sorted(years.items())), "payments": sorted(payments, key=lambda p: p["date"], reverse=True),
            "unknown": g["unknown_dividends"],
            "left_out": [{"symbol": s, "reason": why} for s, why in sorted(g["left_out"].items())]}


def history(by_stock: bool = False) -> dict:
    """Day by day in rupees, for a chart: money put in, what it became, and the same money in the Nifty 50.

    Money taken out and dividends stay in the lines, so selling does not look like a loss. Whole-number accuracy only.
    With `by_stock`, also what each stock had gained by each day, as {symbol: {day: rupees}}.
    """
    g = _gather()
    days = [d for d in g["index"].days if g["pieces"] and
            d >= min(p["bought"] for ps in g["pieces"].values() for p in ps)]
    if not days:
        return {"days": [], "not_shown": []}
    at = pd.Index(days)
    index = pd.Series({d: float(g["index"].points[d]) for d in days})
    totals = {k: pd.Series(0.0, at) for k in ("put_in", "yours", "nifty")}
    start, not_shown, gains = days[0], [], {}
    for symbol, pieces in g["pieces"].items():
        price = pd.Series({r["date"]: r["close"] for r in database.rows(
            "SELECT date, close FROM candles WHERE symbol = ? ORDER BY date", (symbol,))}, dtype=float)
        quote = market.quote(symbol)
        if price.empty or not quote:
            not_shown.append(symbol)
            continue
        price.loc[quote["date"]] = float(quote["price"])
        first = min(p["bought"] for p in pieces)
        if price.index[0] > first:  # the chart begins where every price is known
            start = max(start, price.index[0])
        price = price.sort_index()
        price = price.reindex(price.index.union(at)).ffill().reindex(at)
        # Saved prices are restated for splits, so count units the same way.
        for r in database.rows("SELECT date, value FROM actions WHERE symbol = ? AND kind = 'split'", (symbol,)):
            price[at < r["date"]] *= r["value"]
        # They are also restated for break-ups. The user's shares were worth the full price until then.
        for c in jumps.corrections(symbol):
            if c["reason"] == "breakup":
                price[at < c["date"]] /= c["factor"]
        units = pd.Series(0.0, at)
        for (s, _), transactions in g["groups"].items():
            if s == symbol:
                changes = sorted({t["date"] for t in transactions})
                for i, day in enumerate(changes):
                    until = changes[i + 1] if i + 1 < len(changes) else "9999"
                    held = float(units_before(transactions, (date.fromisoformat(day) + timedelta(days=1)).isoformat()))
                    units[(at >= day) & (at < until)] += held
        if g["info"][symbol]["currency"] == "USD":
            rate = pd.Series({d: float(r) for d, r in g["rates"].points.items()}).sort_index()
            price *= rate.reindex(rate.index.union(at)).ffill().reindex(at)
        yours, before = (units * price).fillna(0.0), totals["put_in"].copy()
        for p in pieces:
            cost, bought = float(p["cost"]), p["bought"]
            totals["put_in"][at >= bought] += cost
            begin = float(g["index"].on(bought))
            alive = (at >= bought) & (at < p["sold"] if p["sold"] else True)
            totals["nifty"][alive] += cost * index[alive] / begin
            if p["sold"]:
                yours[at >= p["sold"]] += float(p["worth"])
                totals["nifty"][at >= p["sold"]] += float(p["index_worth"])
        for d in g["paid"].get(symbol, []) if g["with_dividends"] else []:
            yours[at >= d["date"]] += float(d["amount"])
        totals["yours"] += yours
        gains[symbol] = yours - (totals["put_in"] - before)
    frame = pd.DataFrame(totals)[at >= start].round(2)
    return {"days": [{"date": d, **row} for d, row in frame.to_dict("index").items()], "not_shown": not_shown,
            **({"stocks": {s: g[at >= start].to_dict() for s, g in gains.items()}} if by_stock else {})}
