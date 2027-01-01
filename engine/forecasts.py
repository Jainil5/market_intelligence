"""Checks every forecast against what really happened. Plain Python, so it runs without Spark or Java.

A forecast is written once and never changed. When its target day has a final price, the result is filled in.
The yardstick is the simplest forecast there is: "the price will not change".
"""

import json
import math

import pandas as pd

from engine import database, keep

HORIZONS = (1, 5)  # trading days ahead
MIN_DAYS = 20  # separate days of results needed before we judge a model
WARNING = ("Experimental model estimate, not advice and not a price target. "
           "Daily prices are close to random, so treat it with caution.")


def check_due() -> int:
    """Fill in the real price for every live forecast whose target day has passed. Returns how many."""
    checked = 0
    with database.connect() as db:
        due = db.execute("SELECT * FROM predictions WHERE kind = 'live' AND actual_date IS NULL").fetchall()
        for p in due:
            bars = db.execute("SELECT date, close FROM candles WHERE symbol = ? AND date >= ? ORDER BY date LIMIT ?",
                              (p["symbol"], p["as_of"], p["horizon"] + 1)).fetchall()
            if len(bars) <= p["horizon"] or bars[0]["date"] != p["as_of"]:
                continue
            # Scaling the original base price keeps the result right even if a split restated the history.
            actual = p["base_price"] * bars[-1]["close"] / bars[0]["close"]
            db.execute("UPDATE predictions SET actual_date=?, actual_price=?, checked_at=? WHERE id=?",
                       (bars[-1]["date"], actual, database.now(), p["id"]))
            checked += 1
    return checked


def score(done: pd.DataFrame, horizon: int) -> dict:
    """How good a set of finished forecasts was, next to forecasting no change."""
    if done.empty:
        return {"forecasts": 0, "days": 0, "verdict": "Not enough results yet"}
    base = done["base_price"]
    real, guess = done["actual_price"] / base - 1, done["predicted_price"] / base - 1
    error, plain_error = (real - guess).abs(), real.abs()
    moved = real != 0
    # Stocks move together, so one day is one observation, not one per stock. Longer forecasts
    # overlap, so only every horizon-th day is independent.
    gain = (plain_error - error).groupby(done["as_of"]).mean().sort_index().iloc[::horizon]
    n = len(gain)
    spread = gain.std(ddof=1) if n > 1 else math.nan
    t = gain.mean() / (spread / math.sqrt(n)) if n > 1 and spread > 0 else 0.0
    if n < MIN_DAYS:
        verdict = "Not enough results yet"
    elif t > 2:
        verdict = "Better than assuming no change"
    elif t < -2:
        verdict = "Worse than assuming no change"
    else:
        verdict = "No better than assuming no change"
    return {
        "forecasts": len(done), "days": n,
        "average_error_pct": float(error.mean() * 100),
        "no_change_error_pct": float(plain_error.mean() * 100),
        "direction_right_pct": float(((real > 0) == (guess > 0))[moved].mean() * 100) if moved.any() else None,
        "always_up_right_pct": float((real > 0)[moved].mean() * 100) if moved.any() else None,
        "inside_range_pct": float(done["actual_price"].between(done["low"], done["high"]).mean() * 100),
        "t_statistic": float(t), "verdict": verdict,
    }


@keep.until_changed("predictions")
def track_record(horizon: int, kind: str = "live", symbol: str | None = None) -> dict:
    found = database.rows(
        """SELECT * FROM predictions WHERE kind = ? AND horizon = ? AND actual_date IS NOT NULL
           AND (? IS NULL OR symbol = ?)""", (kind, horizon, symbol, symbol))
    return {"horizon_days": horizon, "kind": kind, **score(pd.DataFrame(found), horizon)}


def verdict(horizon: int) -> str:
    """Live results if there are enough, otherwise the test on days the model never saw."""
    live = track_record(horizon)
    return live["verdict"] if live["days"] >= MIN_DAYS else track_record(horizon, "backtest")["verdict"]


def latest(symbol: str) -> list[dict]:
    """The newest forecast for each horizon, with its reliability."""
    symbol = database.instrument(symbol)["symbol"]
    found = database.rows(
        """SELECT horizon AS horizon_days, as_of, base_price, predicted_price, low, high, model_version,
                  actual_date, actual_price, MAX(as_of) AS _ FROM predictions
           WHERE symbol = ? AND kind = 'live' GROUP BY horizon ORDER BY horizon""", (symbol,))
    for f in found:
        del f["_"]
        f["change_pct"] = (f["predicted_price"] / f["base_price"] - 1) * 100
        f["reliability"] = verdict(f["horizon_days"])
        f["warning"] = WARNING
    return found


def history(symbol: str, kind: str = "live", limit: int = 100) -> list[dict]:
    symbol = database.instrument(symbol)["symbol"]
    return database.rows("SELECT * FROM predictions WHERE symbol = ? AND kind = ? ORDER BY as_of DESC, horizon LIMIT ?",
                         (symbol, kind, limit))


def models() -> list[dict]:
    return [{**m, "metrics": json.loads(m["metrics"]), "active": bool(m["active"])}
            for m in database.rows("SELECT * FROM models ORDER BY trained_at DESC, horizon")]
