"""Indicators. Every value uses only the current and earlier rows, so it is safe for model training."""

import numpy as np
import pandas as pd


def ema(close: pd.Series, span: int) -> pd.Series:
    return close.ewm(span=span, adjust=False, min_periods=span).mean()


def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """Wilder's RSI: 100 when there were only gains, 50 when the price did not change at all."""
    change = close.diff()
    smooth = {"alpha": 1 / period, "adjust": False, "min_periods": period}
    gain = change.clip(lower=0).ewm(**smooth).mean()
    loss = (-change.clip(upper=0)).ewm(**smooth).mean()
    total = gain + loss
    return (100 * gain / total.where(total > 0)).where(total != 0, 50.0)


def last_rsi(close: np.ndarray, period: int = 14) -> float | None:
    """The last value of `rsi`, without working out the earlier ones. Needs prices without gaps."""
    change = np.diff(close)
    if len(change) < period:
        return None
    weight = (1 - 1 / period) ** np.arange(len(change) - 1, -1, -1.0)
    weight[1:] /= period
    gain, loss = weight @ np.maximum(change, 0), weight @ np.maximum(-change, 0)
    return 100 * gain / (gain + loss) if gain + loss > 0 else 50.0


def macd(close: pd.Series) -> pd.DataFrame:
    line = ema(close, 12) - ema(close, 26)
    signal = line.ewm(span=9, adjust=False, min_periods=9).mean()
    return pd.DataFrame({"macd": line, "macd_signal": signal, "macd_hist": line - signal})


def bollinger(close: pd.Series, period: int = 20, width: float = 2) -> pd.DataFrame:
    mid = close.rolling(period).mean()
    sd = close.rolling(period).std(ddof=0)
    return pd.DataFrame({"bb_mid": mid, "bb_upper": mid + width * sd, "bb_lower": mid - width * sd})


def add_all(candles: pd.DataFrame) -> pd.DataFrame:
    """Candles in date order, plus one column per indicator."""
    close = candles["close"]
    out = candles.copy()
    out["ema_20"], out["ema_50"] = ema(close, 20), ema(close, 50)
    out["rsi_14"] = rsi(close)
    out = out.join(macd(close)).join(bollinger(close))
    out["volume_avg_20"] = candles["volume"].rolling(20).mean()
    out["volatility_20"] = np.log(close).diff().rolling(20).std()
    return out


def resample(candles: pd.DataFrame, timeframe: str) -> pd.DataFrame:
    """Daily candles to weekly ('1w') or monthly ('1mo'), dated by the last trading day in each period."""
    if timeframe == "1d" or candles.empty:
        return candles
    period = pd.to_datetime(candles["date"]).dt.to_period({"1w": "W", "1mo": "M"}[timeframe])
    return candles.groupby(period).agg(
        date=("date", "last"), open=("open", "first"), high=("high", "max"),
        low=("low", "min"), close=("close", "last"), volume=("volume", "sum"),
    ).reset_index(drop=True)
