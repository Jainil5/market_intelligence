"""Backtesting: how a simple rule would have done on saved prices, next to just holding the stock and to the index.

A rule looks at the closing price and trades at the next day's opening price, so it never uses what it could not have
known. This is a "what if", not the user's money, so it is worked out in ordinary numbers, not in Decimal.
"""

import math
from dataclasses import dataclass
from datetime import date
from itertools import pairwise

import numpy as np
import pandas as pd

from engine import database, indicators, jumps, keep, market, returns

START = 100_000  # rupees, or dollars for a US stock
COST_PCT = 0.2  # of each purchase and each sale
SHORTEST = 250  # trading days a test must cover: about a year
FEW = 10  # finished trades, below which a result says little
INDEX = {"IN": "NIFTY50", "US": "SP500"}
JUMP = (0.6, 1.6)  # a one-day change outside this is nearly always a split or break-up that the source missed


@dataclass(frozen=True)
class Setting:
    label: str
    default: int
    low: int
    high: int


@dataclass(frozen=True)
class Rule:
    name: str
    text: str  # filled in with the settings
    settings: dict[str, Setting]


RULES = {
    "trend": Rule("Follow the trend", "Own it while its average price of the last {short} days is above that of the "
                  "last {long} days.", {"short": Setting("Shorter average, days", 50, 5, 100),
                                   "long": Setting("Longer average, days", 200, 20, 300)}),
    "dip": Rule("Buy the dip", "Buy when RSI falls below {buy}. Sell when it rises above {sell}.",
                {"buy": Setting("Buy when RSI is below", 30, 5, 50),
                 "sell": Setting("Sell when RSI is above", 55, 40, 95)}),
    "breakout": Rule("Buy new highs", "Buy at the highest close in {high} days. "
                     "Sell at the lowest close in {low} days.",
                     {"high": Setting("Buy at a high of, days", 100, 10, 250),
                      "low": Setting("Sell at a low of, days", 50, 5, 250)}),
}


def settings(rule: str, given: dict[str, int] | None = None) -> dict[str, int]:
    """The rule's settings, with its defaults for what is not given. Raises ValueError with a readable reason."""
    if rule not in RULES:
        raise ValueError(f"Rule must be one of {', '.join(RULES)}")
    known, given = RULES[rule].settings, given or {}
    if unknown := given.keys() - known.keys():
        raise ValueError(f"Unknown setting {', '.join(sorted(unknown))}. This rule has {', '.join(known)}")
    chosen = {name: given.get(name, s.default) for name, s in known.items()}
    for name, value in chosen.items():
        if not known[name].low <= value <= known[name].high:
            raise ValueError(f"{known[name].label}: choose {known[name].low} to {known[name].high}")
    if rule == "trend" and chosen["short"] >= chosen["long"]:
        raise ValueError("The shorter average must be shorter than the longer one")
    if rule == "dip" and chosen["buy"] >= chosen["sell"]:
        raise ValueError("RSI to buy must be lower than RSI to sell")
    return chosen


def _wanted(close: pd.Series, rule: str, s: dict[str, int]) -> tuple[np.ndarray, int]:
    """After each close, should the stock be owned? And the first day on which the rule can tell."""
    if rule == "trend":
        short, long = close.rolling(s["short"]).mean(), close.rolling(s["long"]).mean()
        return (short > long).to_numpy(), s["long"] - 1
    if rule == "dip":
        rsi = indicators.rsi(close)
        buy, sell, first = rsi < s["buy"], rsi > s["sell"], 14
    else:
        # Today's close is compared with the days before it.
        buy = close > close.shift().rolling(s["high"]).max()
        sell = close < close.shift().rolling(s["low"]).min()
        first = max(s["high"], s["low"])
    own, held = np.zeros(len(close), dtype=bool), False
    for i, (b, x) in enumerate(zip(buy.to_numpy(), sell.to_numpy(), strict=True)):
        if i >= first:
            held = not x if held else bool(b)
        own[i] = held
    return own, first


def _run(opens: np.ndarray, closes: np.ndarray, own: np.ndarray, paid: np.ndarray, cost: float) -> tuple[list, list]:
    """The value at each close, and the trades as (day bought, day sold or None, result). `own[i]` is the decision
    after close i, carried out at open i + 1. Dividends are put back into the stock."""
    opens, closes, paid = opens.tolist(), closes.tolist(), paid.tolist()  # plain numbers are faster and safe to send
    cash, units, values, trades, spent, since = float(START), 0.0, [], [], 0.0, 0
    for i in range(len(closes)):
        before, wants = units, bool(i and own[i - 1])
        if wants and not units:
            spent, since = cash, i
            units, cash = cash / (opens[i] * (1 + cost)), 0.0
        elif units and not wants:
            cash, units = units * opens[i] * (1 - cost), 0.0
        if paid[i] and before:  # it goes to whoever held the share the evening before
            if units:
                units += before * paid[i] / closes[i]
            else:
                cash += before * paid[i]
        if before and not units:
            trades.append((since, i, cash / spent - 1))
        values.append(cash + units * closes[i])
    if units:
        trades.append((since, None, values[-1] / spent - 1))
    return values, trades


def _usable(bars: pd.DataFrame, code: str) -> tuple[pd.DataFrame, dict | None]:
    """The bars after the last jump that cannot be a real move."""
    if code == "CRYPTO":
        return bars, None
    change = bars["close"] / bars["close"].shift()
    jumps = bars.index[(change < JUMP[0]) | (change > JUMP[1])]
    if not len(jumps):
        return bars, None
    at = jumps[-1]
    return (bars.loc[at:].reset_index(drop=True),
            {"date": bars.loc[at, "date"], "change_pct": round((change[at] - 1) * 100, 1)})


def _dividends(symbol: str, days: list[str]) -> tuple[np.ndarray, bool]:
    """Paid on one of today's shares, by trading day, and whether they are known for the whole time."""
    paid, place = np.zeros(len(days)), {d: i for i, d in enumerate(days)}
    known = database.rows("SELECT since FROM actions_checked WHERE symbol = ?", (symbol,))
    if not known or known[0]["since"] > days[0]:
        return paid, False
    found = database.rows("SELECT date, kind, value FROM actions WHERE symbol = ?", (symbol,))
    for d in found:
        if d["kind"] == "dividend" and d["date"] in place:
            # Prices are restated after a split, but dividends are saved as they were paid.
            later = math.prod(s["value"] for s in found if s["kind"] == "split" and s["date"] > d["date"])
            paid[place[d["date"]]] += d["value"] / later
    return paid, True


def _line(days: list[str], values: list[float]) -> dict:
    """What a series of values comes to."""
    v, years = np.array(values), (date.fromisoformat(days[-1]) - date.fromisoformat(days[0])).days / 365.25
    ends = {d[:4]: x for d, x in zip(days, values, strict=True)}  # the last value of each year
    marks = [START, *ends.values()]
    return {"became": round(values[-1]), "change_pct": round((values[-1] / START - 1) * 100, 1),
            "yearly_pct": round(((values[-1] / START) ** (1 / years) - 1) * 100, 1),
            "biggest_fall_pct": round(float((v / np.maximum.accumulate(np.maximum(v, START)) - 1).min() * 100), 1),
            "by_year": {y: round((b / a - 1) * 100, 1) for y, (a, b) in zip(ends, pairwise(marks), strict=True)}}


def _test(bars: pd.DataFrame, rule: str, s: dict[str, int], cost: float, paid: np.ndarray, start: int) -> tuple:
    """Rule and holding over the same days, `start` being the first close on which the rule may decide."""
    own, _ = _wanted(bars["close"], rule, s)
    o, c, p = (bars["open"].to_numpy()[start:], bars["close"].to_numpy()[start:], paid[start:])
    return _run(o, c, own[start:], p, cost), _run(o, c, np.ones(len(c), dtype=bool), p, cost)[0], own[start:]


def run(symbol: str, rule: str, given: dict[str, int] | None = None, cost_pct: float = COST_PCT) -> dict:
    """Test one rule on one stock, over every saved day on which the rule can tell."""
    s, info = settings(rule, given), database.instrument(symbol)
    if not 0 <= cost_pct <= 5:
        raise ValueError("Cost must be 0 to 5 percent")
    symbol, code, cost = info["symbol"], info["market"], cost_pct / 100
    bars, jump = _usable(market.candles(symbol), code)
    first = _wanted(bars["close"], rule, s)[1]
    if len(bars) - first < SHORTEST:
        raise ValueError(f"Not enough saved prices for {symbol}. This rule needs {first + SHORTEST} trading days, and "
                         f"{len(bars)} can be used")
    if code != "CRYPTO":
        market.actions_since({symbol: bars["date"].iloc[0]})
    paid, known = _dividends(symbol, list(bars["date"]))
    (values, trades), held, own = _test(bars, rule, s, cost, paid, first)
    days = list(bars["date"])[first:]
    opens = bars["open"].to_numpy()[first:]
    lines = {"rule": values, "hold": held}
    notes = [f"Decided at the close, bought and sold at the next day's opening price, with {cost_pct:g}% taken off for "
             "costs each time. Tax is not counted. Selling often means paying tax more often.",
             "While the rule is out of the stock, its money earns nothing."]
    index = INDEX.get(code)
    if index and info["sector"] != "Index":
        series, with_dividends = _index(index, days[0])
        points = [series.on(d) for d in days]
        if all(points):
            # Bought at the first close: the index has no opening price for a fund.
            lines["index"] = [START * (1 - cost) * float(p / points[0]) for p in points]
            if not with_dividends:
                notes.append("The index's dividends are not counted.")
    if code != "CRYPTO" and info["sector"] != "Index":
        notes.append("Dividends are counted, before tax." if known and paid.any() else
                     "It paid no dividends in this time." if known else
                     "The stock's dividends could not be looked up, so they are left out for the rule and for holding.")
        notes.append("If the company split off a small part of itself, that can look like a fall in price here.")
        if broken := [c["date"] for c in jumps.corrections(symbol) if c["reason"] == "breakup" and c["date"] > days[0]]:
            notes.append(f"The company was broken up on {broken[0]}. Prices before that are lowered to match, as if "
                         "the new company's shares were put back into this one.")
    if jump:
        notes.insert(0, f"The test starts after {jump['date']}. The price changed by {jump['change_pct']:+.0f}% that "
                     "day, which is nearly always a split or a break-up that the price source missed.")
    finished = [t for t in trades if t[1] is not None]
    near = _nearby(bars, rule, s, cost, paid, first)
    return {
        "symbol": symbol, "name": info["name"], "currency": info["currency"], "rule": rule, "settings": s,
        "rule_text": RULES[rule].text.format(**s), "cost_pct": cost_pct, "since": days[0], "until": days[-1],
        "started_with": START, "index_name": database.instrument(index)["name"] if "index" in lines else None,
        "results": {name: _line(days, v) for name, v in lines.items()},
        "time_owned_pct": round(float(own[:-1].mean() * 100)), "trades_finished": len(finished),
        "trades_with_profit": sum(t[2] > 0 for t in finished), "too_few_trades": len(finished) < FEW,
        "similar_settings": near,
        "trades": [{"bought": days[a], "bought_at": round(float(opens[a]), 2), "sold": None if b is None else days[b],
                    "sold_at": None if b is None else round(float(opens[b]), 2), "result_pct": round(r * 100, 1),
                    "days": (date.fromisoformat(days[-1 if b is None else b]) - date.fromisoformat(days[a])).days}
                   for a, b, r in trades],
        "lines": {name: [(d, round(x, 2)) for d, x in zip(days, v, strict=True)] for name, v in lines.items()},
        "notes": notes}


def _index(symbol: str, first: str) -> tuple[returns.Series, bool]:
    if symbol == "NIFTY50":
        return returns.nifty(first)
    bars = market.candles(symbol)
    return returns.Series(dict(zip(bars["date"], bars["close"], strict=True))), False


def _nearby(bars: pd.DataFrame, rule: str, s: dict[str, int], cost: float, paid: np.ndarray, start: int) -> dict:
    """The same test with each setting a fifth lower and higher. A rule that only works with exact numbers is luck."""
    became = []
    for name in s:
        for factor in (0.8, 1.2):
            try:
                other = settings(rule, {**s, name: round(s[name] * factor)})
            except ValueError:
                continue
            # Longer settings can tell later. Until then the money waits, as it would have.
            (values, _), _, _ = _test(bars, rule, other, cost, paid, start)
            became.append(round(values[-1]))
    return {"tests": len(became), "lowest": min(became, default=None), "highest": max(became, default=None)}


@keep.until_changed("candles", *keep.FOLLOWED)
def everywhere(code: str, rule: str, given: dict[str, int] | None = None, cost_pct: float = COST_PCT) -> dict:
    """The same rule on every followed stock of a market. One good result is easy to find; this shows how usual."""
    s = settings(rule, given)
    if code not in INDEX:
        raise ValueError(f"Market must be one of {', '.join(INDEX)}")
    if not 0 <= cost_pct <= 5:
        raise ValueError("Cost must be 0 to 5 percent")
    saved = pd.DataFrame(database.rows(
        """SELECT c.symbol, i.name, c.date, c.open, c.close FROM candles c JOIN tracked i USING (symbol)
           WHERE i.market = ? AND i.sector != 'Index' ORDER BY c.symbol, c.date""", (code,)))
    rows, skipped = [], 0
    for symbol, bars in saved.groupby("symbol") if len(saved) else ():
        bars, _ = _usable(bars.reset_index(drop=True), code)
        first = _wanted(bars["close"], rule, s)[1]
        if len(bars) - first < SHORTEST:
            skipped += 1
            continue
        (values, trades), held, _ = _test(bars, rule, s, cost_pct / 100, np.zeros(len(bars)), first)
        days = [bars["date"].iloc[first], bars["date"].iloc[-1]]
        v = np.array([values, held])
        falls = (v / np.maximum.accumulate(np.maximum(v, START), axis=1) - 1).min(axis=1) * 100
        rows.append({"symbol": symbol, "name": bars["name"].iloc[0], "since": days[0],
                     "rule_pct": round((values[-1] / START - 1) * 100, 1),
                     "hold_pct": round((held[-1] / START - 1) * 100, 1),
                     "rule_fall_pct": round(float(falls[0]), 1), "hold_fall_pct": round(float(falls[1]), 1),
                     "trades": sum(t[1] is not None for t in trades)})
    rows.sort(key=lambda r: r["rule_pct"] - r["hold_pct"], reverse=True)
    middle = lambda key: round(float(np.median([r[key] for r in rows])), 1) if rows else None  # noqa: E731
    return {
        "market": code, "rule": rule, "settings": s, "rule_text": RULES[rule].text.format(**s),
        "stocks": len(rows), "skipped": skipped, "beat_holding": sum(r["rule_pct"] > r["hold_pct"] for r in rows),
        "made_money": sum(r["rule_pct"] > 0 for r in rows),
        "smaller_fall": sum(r["rule_fall_pct"] > r["hold_fall_pct"] for r in rows),
        "typical": {k: middle(k) for k in ("rule_pct", "hold_pct", "rule_fall_pct", "hold_fall_pct")}, "rows": rows,
        "notes": ["Dividends are left out here, for the rule and for holding. Holding would have earned more of them.",
                  "These are the stocks you follow today. Companies that did badly and dropped out of the index are "
                  "missing, so every number here looks better than it really was."]}
