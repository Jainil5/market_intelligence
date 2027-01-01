"""How a share price has behaved: its deep falls and how long they lasted, what holding it for a while brought, and how
it moved when its market rose or fell. All of it is the past, and none of it says what comes next."""

from datetime import date

import pandas as pd

from engine import database, market
from engine.research import INDEX

DEEP = 10.0  # percent below the last high from which a fall is listed
MOST = 5
FEWEST_DAYS, FEWEST_WEEKS = 120, 40
# (name, days held, fewest days to start on before it is worth showing)
HELD = [("3 months", 91, 60), ("1 year", 365, 120), ("2 years", 730, 120), ("3 years", 1095, 120)]
NOTES = [
    "Prices are saved for five years at most, so a fall before that is not here, and a holding period of two or three "
    "years covers only a few separate stretches of time.",
    "Dividends are not counted. Splits are.",
    "A share that always came back in the past can still fall and stay down.",
]


def _days(start: str, end: str) -> int:
    return (date.fromisoformat(end) - date.fromisoformat(start)).days


def falls(close: pd.Series) -> list[dict]:
    """The deepest falls. Each starts at a high and lasts until that high is reached again."""
    found, high, low = [], close.index[0], None
    for day, value in close.items():
        if value >= close[high]:
            if low:
                found.append((high, low, day))
            high, low = day, None
        elif low is None or value < close[low]:
            low = day
    if low:
        found.append((high, low, None))
    rows = [{"from": h, "low": lowest, "back": b, "pct": float((close[lowest] / close[h] - 1) * 100),
             "days_down": _days(h, lowest), "days_back": _days(lowest, b) if b else None}
            for h, lowest, b in found]
    return sorted((r for r in rows if r["pct"] <= -DEEP), key=lambda r: r["pct"])[:MOST]


def held(close: pd.Series) -> list[dict]:
    """What came of buying on any day and keeping it for a fixed time."""
    line = close.copy()
    line.index = pd.to_datetime(line.index)
    every = line.resample("D").last().ffill()  # the last known price on a day without trading
    found = []
    for name, days, fewest in HELD:
        later = every.shift(-days).reindex(line.index)
        gain = ((later / line - 1) * 100).dropna()
        if len(gain) >= fewest:
            found.append({"name": name, "days": days, "starts": len(gain), "lost_pct": float((gain < 0).mean() * 100),
                          "worst_pct": float(gain.min()), "middle_pct": float(gain.median()),
                          "best_pct": float(gain.max())})
    return found


def with_market(close: pd.Series, index: pd.Series) -> dict | None:
    """What the share did in weeks when its market rose, and in weeks when it fell."""
    both = pd.DataFrame({"own": close, "market": index}).dropna()
    both.index = pd.to_datetime(both.index)
    weekly = both.resample("W-FRI").last().pct_change(fill_method=None).iloc[1:-1].dropna() * 100
    up, down = weekly[weekly["market"] > 0], weekly[weekly["market"] < 0]
    if len(weekly) < FEWEST_WEEKS or min(len(up), len(down)) < 10:
        return None
    return {"weeks": len(weekly), "up_weeks": len(up), "down_weeks": len(down),
            "own_up_pct": float(up["own"].mean()), "market_up_pct": float(up["market"].mean()),
            "own_down_pct": float(down["own"].mean()), "market_down_pct": float(down["market"].mean()),
            "rose_while_market_fell_pct": float((down["own"] > 0).mean() * 100)}


def build(symbol: str) -> dict:
    info = database.instrument(symbol)
    close = market.candles(info["symbol"]).set_index("date")["close"]
    result = {"symbol": info["symbol"], "name": info["name"], "since": None, "falls": [], "held": [],
              "market": None, "index": None, "days": None, "notes": NOTES}
    if len(close) < FEWEST_DAYS:
        return result
    moves = close.pct_change().dropna() * 100
    code = INDEX.get(info["market"])
    result |= {"since": close.index[0], "falls": falls(close), "held": held(close),
               "now_below_high_pct": float((close.iloc[-1] / close.max() - 1) * 100),
               "days": {"usual_pct": float(moves.abs().median()),
                        "best": [(d, float(v)) for d, v in moves.nlargest(3).items()],
                        "worst": [(d, float(v)) for d, v in moves.nsmallest(3).items()]}}
    if code and info["symbol"] != code and info["sector"] != "Index":
        result["index"] = database.instrument(code)["name"]
        result["market"] = with_market(close, market.candles(code).set_index("date")["close"])
    return result


def often(pct: float) -> str:
    """A share of the time, without calling something rare never."""
    return ("never" if pct == 0 else "less than 1% of the time" if pct < 1 else "always" if pct == 100 else
            "more than 99% of the time" if pct > 99 else f"{pct:.0f}% of the time")


def lines(found: dict) -> list[str]:
    """The same in sentences, for Leo."""
    said, name = [], found["name"]
    if found["falls"]:
        f = found["falls"][0]
        end = (f"It was back at its old high on {f['back']}, {f['days_back']} days after the low." if f["back"]
               else "It has not been back at its old high since.")
        said.append(f"The deepest fall of {name} since {found['since']} was {-f['pct']:.0f}%, from {f['from']} to "
                    f"{f['low']}. {end}")
    elif found["since"]:
        said.append(f"{name} has not fallen {DEEP:.0f}% or more from a high since {found['since']}.")
    for h in found["held"]:
        if h["name"] in ("1 year", "3 years"):
            said.append(f"Holding {name} for {h['name']} from any day since {found['since']} lost money: "
                        f"{often(h['lost_pct'])}. The middle result was {h['middle_pct']:+.0f}%, the worst "
                        f"{h['worst_pct']:+.0f}%. Dividends are not counted.")
    if m := found["market"]:
        said.append(f"In weeks when the {found['index']} fell, it lost {-m['market_down_pct']:.1f}% on average and "
                    f"{name} changed by {m['own_down_pct']:+.1f}%. In weeks when it rose, it gained "
                    f"{m['market_up_pct']:.1f}% and {name} changed by {m['own_up_pct']:+.1f}%.")
    return said
