"""What the model sees. Each row uses only that day and earlier days."""

import numpy as np
import pandas as pd

from engine import indicators

LAGS = (1, 2, 3, 5, 10, 20)
FEATURES = [*(f"return_{n}" for n in LAGS), "ema_20_gap", "ema_50_gap", "ema_cross", "rsi", "macd", "band_position",
            "volume_ratio", "volatility_ratio", "day_range"]
KEYS = ["symbol", "date", "close", "scale"]


def build(candles: pd.DataFrame, horizon: int) -> pd.DataFrame:
    """Features and answer for one symbol.

    Everything is divided by the symbol's own recent volatility, so Bitcoin and a calm bank stock can
    train one shared model. `target` is the future return in those units, and `target_date` is the day it
    became known. Both are empty for the newest rows, which are the ones we forecast.
    """
    d = indicators.add_all(candles.sort_values("date").reset_index(drop=True))
    close, log_close = d["close"], np.log(d["close"])
    vol = d["volatility_20"].where(d["volatility_20"] > 1e-6)
    out = pd.DataFrame({"symbol": d["symbol"], "date": d["date"], "close": close, "scale": vol * np.sqrt(horizon)})
    for n in LAGS:
        out[f"return_{n}"] = (log_close - log_close.shift(n)) / (vol * np.sqrt(n))
    out["ema_20_gap"] = (close / d["ema_20"] - 1) / vol
    out["ema_50_gap"] = (close / d["ema_50"] - 1) / vol
    out["ema_cross"] = (d["ema_20"] / d["ema_50"] - 1) / vol
    out["rsi"] = d["rsi_14"] / 50 - 1
    out["macd"] = d["macd_hist"] / close / vol
    out["band_position"] = (close - d["bb_mid"]) / (d["bb_upper"] - d["bb_mid"]).where(lambda width: width > 0)
    # Indices report no volume; 1 means "normal".
    out["volume_ratio"] = (d["volume"] / d["volume_avg_20"].where(d["volume_avg_20"] > 0)).fillna(1).clip(0, 10)
    out["volatility_ratio"] = vol / vol.rolling(60).mean()
    out["day_range"] = (d["high"] - d["low"]) / close / vol
    out["target"] = (log_close.shift(-horizon) - log_close) / out["scale"]
    out["target_date"] = d["date"].shift(-horizon)
    return out.replace([np.inf, -np.inf], np.nan).dropna(subset=["scale", *FEATURES]).reset_index(drop=True)


SCHEMA = ", ".join(["symbol string", "date string", "close double", "scale double",
                    *(f"{f} double" for f in FEATURES), "target double", "target_date string"])


def with_spark(candles, horizon: int):
    """Same as build(), one symbol per Spark task."""
    def one(pdf: pd.DataFrame) -> pd.DataFrame:
        out = build(pdf, horizon)
        out["target_date"] = out["target_date"].astype(object).where(out["target_date"].notna(), None)
        return out
    return candles.groupBy("symbol").applyInPandas(one, schema=SCHEMA)
