"""What if: what a fall of the market, a dearer dollar or dearer oil might do to the user's holdings.

Each holding's weekly moves over two years are compared with those of its market, oil and, in India, the dollar. That
gives how far it usually moved with each of them, and the same step is then applied to the move the user asks about. It
is a sum with past habits, not a forecast that any of it will happen.
"""

import numpy as np
import pandas as pd

from engine import config, database, funds, market, outside, portfolio
from engine.research import INDEX

WEEKS, FEWEST = 104, 40
CLEAR = 2.0  # times its own uncertainty: a weaker link may be chance and is counted as none
# key: (name, the lowest and highest change that can be asked for, in percent)
FACTORS = {
    "india": ("Indian market (Nifty 50)", -60, 60),
    "us": ("US market (S&P 500)", -60, 60),
    "dollar": ("Price of a dollar in rupees", -30, 30),
    "oil": ("Oil price (Brent)", -70, 150),
}
EXAMPLES = {
    "Indian market falls 20%": {"india": -20},
    "US market falls 20%": {"us": -20},
    "Dollar costs 10% more": {"dollar": 10},
    "Oil jumps 40%": {"oil": 40},
    "A bad year everywhere": {"india": -25, "us": -25, "dollar": 8, "oil": 30},
}
NOTES = [
    "It uses how each holding moved in the past two years. That can change, and in a real panic most shares fall "
    "further than their usual link says.",
    "A link to oil or the dollar counts only if it is clear in the numbers. No clear link does not mean no effect.",
    "Each move you enter is taken on its own. If you enter only a fall in India, the US market is assumed to stay put.",
    "It does not say how likely any of this is.",
]


def _closes(symbol: str) -> pd.Series:
    rows = database.rows("SELECT date, close FROM candles WHERE symbol = ? AND date >= ? ORDER BY date",
                         (symbol, market.days_ago((WEEKS + 6) * 7)))
    return pd.Series([r["close"] for r in rows], index=pd.to_datetime([r["date"] for r in rows]), dtype=float)


def _weekly(closes: pd.Series) -> pd.Series:
    if closes.empty:
        return closes
    # The newest week may not be over, and the first has nothing before it.
    return closes.resample("W-FRI").last().pct_change(fill_method=None).iloc[1:-1].tail(WEEKS)


def factors() -> tuple[dict[str, pd.Series], list[str]]:
    """(weekly moves of each factor that we have, what could not be had)."""
    found = {"india": _weekly(_closes(INDEX["IN"])), "us": _weekly(_closes(INDEX["US"]))}
    problems = []
    for key, number in (("dollar", "usdinr"), ("oil", "oil")):
        points, problem = outside.history(number)
        found[key] = _weekly(pd.Series({pd.Timestamp(d): v for d, v in points}, dtype=float))
        if problem:
            problems.append(f"{FACTORS[key][0]}: {problem}")
    return {k: s for k, s in found.items() if s.count() >= FEWEST}, problems


def links(own: pd.Series, given: dict[str, pd.Series], main: str) -> dict | None:
    """How many percent a holding moved for each percent of a factor, with the others held still. None if the history
    is too short. The link to its own market always counts; the others only if they are clear."""
    table = pd.DataFrame({"own": own, **given}).dropna()
    if len(table) < FEWEST or main not in given or not table["own"].var():
        return None
    x = np.column_stack([np.ones(len(table)), *(table[k] for k in given)])
    y = table["own"].to_numpy()
    fit, _, rank, _ = np.linalg.lstsq(x, y, rcond=None)
    if rank < x.shape[1]:
        return None
    left = y - x @ fit
    spread = np.sqrt(np.diag(np.linalg.inv(x.T @ x)) * (left @ left) / (len(y) - x.shape[1]))
    clear = {k: float(b) for k, b, s in zip(given, fit[1:], spread[1:], strict=True)
             if k == main or s == 0 or abs(b / s) >= CLEAR}
    return {"links": clear, "explained_pct": float(1 - left.var() / y.var()) * 100, "weeks": len(y)}


def _check(moves: dict[str, float], fall_of: str | None, fall: float) -> dict[str, float]:
    for key, value in moves.items():
        if key not in FACTORS:
            raise ValueError(f"Unknown: {key}. Choose from {', '.join(FACTORS)}")
        name, low, high = FACTORS[key]
        if not low <= value <= high:
            raise ValueError(f"{name}: choose a change from {low}% to {high}%")
    if fall_of and not -100 <= fall <= 200:
        raise ValueError("Choose a change of one stock from -100% to 200%")
    moves = {k: float(v) for k, v in moves.items() if v}
    if not moves and not (fall_of and fall):
        raise ValueError("Choose at least one change")
    return moves


def build(moves: dict[str, float], stock: str | None = None, change: float = 0) -> dict:
    """What `moves` (percent, by factor) would do to today's holdings. `stock` can have a change of its own, which then
    takes the place of its usual link."""
    moves = _check(moves, stock, change)
    summary = portfolio.summary()
    held = [h for h in summary["holdings"] if h["value_inr"]]
    stock = database.instrument(stock)["symbol"] if stock else None
    if stock and stock not in {h["symbol"] for h in held}:
        raise ValueError(f"You do not own {stock}, or it has no price yet")
    series, problems = factors()
    rows, missing = [], {FACTORS[k][0] for k in moves if k not in series}
    for h in held:
        rupee = h["currency"] == "INR"
        main = "india" if rupee else "us"
        given = {k: series[k] for k in ((main, "dollar", "oil") if rupee else (main, "oil")) if k in series}
        known = links(_weekly(_closes(h["symbol"])), given, main)
        used = known["links"] if known else {main: 1.0}  # too new to measure: as much as its market
        # One after the other, so that two falls of 60% never add up to more than everything.
        parts = {k: used[k] * moves[k] for k in used if k in moves}
        if h["symbol"] == stock and change:
            parts = {"own": float(change)}
        total = 1.0
        for part in parts.values():
            total *= max(1 + part / 100, 0)
        if not rupee and "dollar" in moves:  # certain: its price is in dollars, and the user counts in rupees
            parts["dollar"] = moves["dollar"]
            total *= 1 + moves["dollar"] / 100
        value = float(h["value_inr"])
        rows.append({"symbol": h["symbol"], "name": h["name"], "value": value, "change_pct": (total - 1) * 100,
                     "amount": value * (total - 1), "links": used, "parts": parts, "measured": bool(known),
                     "explained_pct": known and known["explained_pct"]})
    rows.sort(key=lambda r: r["amount"])
    before, amount = sum(r["value"] for r in rows), sum(r["amount"] for r in rows)
    return {"currency": "INR", "moves": moves, "stock": stock, "stock_change_pct": change if stock else None,
            "value": before, "amount": amount, "change_pct": amount / before * 100 if before else None,
            "holdings": rows, "assumed": [r["name"] for r in rows if not r["measured"] and r["symbol"] != stock],
            "no_link": [FACTORS[k][0] for k in moves if k in series and not any(k in r["parts"] for r in rows)],
            "missing": sorted(missing), "problems": [] if config.is_demo() else problems,
            "not_counted": summary["not_in_total"], "funds_left_out": bool(funds.holdings()), "notes": NOTES}


def words(found: dict) -> str:
    """The moves asked about, in a few words."""
    way = lambda v: f"{'rises' if v > 0 else 'falls'} {abs(v):g}%"  # noqa: E731
    said = [f"{FACTORS[k][0]} {way(v)}" for k, v in found["moves"].items()]
    if found["stock"] and found["stock_change_pct"]:
        said.append(f"{database.instrument(found['stock'])['name']} {way(found['stock_change_pct'])}")
    return ", ".join(said)
