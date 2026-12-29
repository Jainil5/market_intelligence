"""Bitcoin and Ethereum from Binance, with Coinbase as backup. No key needed.

Binance quotes against USDT, a coin that tracks the dollar. We treat 1 USDT as 1 USD.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pandas as pd

from sources.base import SourceError, get_json

BINANCE = "https://data-api.binance.vision/api/v3"  # Binance's public address for market data only
COINBASE = "https://api.exchange.coinbase.com/products"
COLUMNS = ["date", "open", "high", "low", "close", "volume"]


def _day(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).date().isoformat()


def _binance_candles(symbol: str, days: int) -> pd.DataFrame:
    start = int((datetime.now(UTC) - timedelta(days=days)).timestamp() * 1000)
    rows: list[list] = []
    while True:
        page = get_json(f"{BINANCE}/klines",
                        {"symbol": f"{symbol}USDT", "interval": "1d", "startTime": start, "limit": 1000})
        rows += [[_day(k[0] / 1000), *map(float, k[1:6])] for k in page]
        if len(page) < 1000:
            return pd.DataFrame(rows, columns=COLUMNS)
        start = page[-1][0] + 1


def _coinbase_candles(symbol: str, days: int) -> pd.DataFrame:
    end, rows = datetime.now(UTC), []
    first = end - timedelta(days=days)
    while end > first:
        start = max(first, end - timedelta(days=290))  # the limit is 300 candles a call
        page = get_json(f"{COINBASE}/{symbol}-USD/candles",
                        {"granularity": 86400, "start": start.isoformat(), "end": end.isoformat()})
        rows += [[_day(t), float(o), float(h), float(low), float(c), float(v)] for t, low, h, o, c, v in page]
        end = start
    return pd.DataFrame(rows, columns=COLUMNS).drop_duplicates("date").sort_values("date")


def _binance_quote(symbol: str):
    data = get_json(f"{BINANCE}/ticker/price", {"symbol": f"{symbol}USDT"})
    return Decimal(data["price"]), datetime.now(UTC)


def _coinbase_quote(symbol: str):
    data = get_json(f"{COINBASE}/{symbol}-USD/ticker")
    return Decimal(data["price"]), datetime.fromisoformat(data["time"])


def _first(*attempts):
    errors = []
    for name, call in attempts:
        try:
            return call(), name
        except (SourceError, KeyError, TypeError, ValueError, ArithmeticError) as e:
            errors.append(f"{name}: {e}")
    raise SourceError("; ".join(errors))


def candles(symbol: str, days: int) -> tuple[pd.DataFrame, str]:
    return _first(("Binance", lambda: _binance_candles(symbol, days)),
                  ("Coinbase", lambda: _coinbase_candles(symbol, days)))


def quote(symbol: str) -> tuple[Decimal, datetime, str, str]:
    (price, at), name = _first(("Binance", lambda: _binance_quote(symbol)),
                               ("Coinbase", lambda: _coinbase_quote(symbol)))
    return price, at, "live", name
