"""Indian and US daily prices, USD/INR and fundamentals from Yahoo Finance. No key needed.

This is an unofficial address meant for personal use. Replace this one file with a licensed source
before offering the app to other people.
"""

import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from urllib.parse import quote as url_quote
from zoneinfo import ZoneInfo

import pandas as pd

from sources.base import SourceError, get_json

HOST = "https://query1.finance.yahoo.com"
NAME = "Yahoo Finance"
FIELDS = {
    "annualOrdinarySharesNumber": "shares", "annualOperatingRevenue": "revenue", "annualNetIncome": "net_income",
    "annualTotalDebt": "total_debt", "annualStockholdersEquity": "equity", "annualFreeCashFlow": "free_cash_flow",
}


def _chart(symbol: str, days: int) -> dict:
    end = datetime.now(UTC)
    data = get_json(f"{HOST}/v8/finance/chart/{url_quote(symbol, safe='')}", {
        "interval": "1d", "events": "split", "period1": int((end - timedelta(days=days)).timestamp()),
        "period2": int(end.timestamp()) + 86400})
    try:
        return data["chart"]["result"][0]
    except (KeyError, IndexError, TypeError) as e:
        raise SourceError(f"{NAME} has no data for {symbol}") from e


def history(symbol: str, days: int) -> tuple[pd.DataFrame, tuple]:
    """Daily candles and the latest price, which arrive in one response."""
    data = _chart(symbol, days)
    return _candles(symbol, data), _quote(symbol, data)


def _candles(symbol: str, data: dict) -> pd.DataFrame:
    try:
        zone = ZoneInfo(data["meta"]["exchangeTimezoneName"])
        bars = pd.DataFrame(data["indicators"]["quote"][0])[["open", "high", "low", "close", "volume"]]
        bars.insert(0, "date", [datetime.fromtimestamp(t, zone).date().isoformat() for t in data["timestamp"]])
    except (KeyError, IndexError, TypeError, ValueError) as e:
        raise SourceError(f"{NAME} sent prices for {symbol} in a new format") from e
    return bars.round({"open": 4, "high": 4, "low": 4, "close": 4})


def quote(symbol: str) -> tuple[Decimal, datetime, str, str]:
    return _quote(symbol, _chart(symbol, 5))


def _quote(symbol: str, data: dict) -> tuple[Decimal, datetime, str, str]:
    try:
        meta = data["meta"]
        at = datetime.fromtimestamp(meta["regularMarketTime"], UTC)
        return Decimal(str(round(meta["regularMarketPrice"], 4))), at, "delayed", NAME
    except (KeyError, TypeError, ArithmeticError) as e:
        raise SourceError(f"{NAME} has no latest price for {symbol}") from e


def _splits(symbol: str, days: int) -> list[tuple[str, float]]:
    """(date, new units for each old one) for recent splits and bonus issues."""
    found = _chart(symbol, days).get("events", {}).get("splits", {}).values()
    return [(datetime.fromtimestamp(s["date"], UTC).date().isoformat(), s["numerator"] / s["denominator"])
            for s in found]


def fundamentals(symbol: str, currency: str) -> list[tuple[str, str, float]]:
    """(field, period end, value) facts from yearly reports.

    Some Indian companies, such as Infosys, are reported in dollars. Those amounts are left out rather than
    shown with the wrong sign. Share counts are adjusted for later splits, because prices are too.
    """
    end = datetime.now(UTC)
    data = get_json(f"{HOST}/ws/fundamentals-timeseries/v1/finance/timeseries/{url_quote(symbol, safe='')}", {
        "type": ",".join(FIELDS), "period1": int((end - timedelta(days=5 * 365)).timestamp()),
        "period2": int(end.timestamp())})
    facts = []
    try:
        for series in data["timeseries"]["result"]:
            kind = series["meta"]["type"][0]
            for point in series.get(kind) or []:
                if point and kind in FIELDS and (kind == "annualOrdinarySharesNumber"
                                                 or point["currencyCode"] == currency):
                    facts.append((FIELDS[kind], point["asOfDate"], float(point["reportedValue"]["raw"])))
        splits = _splits(symbol, 5 * 365) if any(f[0] == "shares" for f in facts) else []
        facts = [(field, end, value * math.prod(r for day, r in splits if day > end) if field == "shares" else value)
                 for field, end, value in facts]
    except (LookupError, TypeError, ValueError, ZeroDivisionError) as e:
        raise SourceError(f"{NAME} sent fundamentals for {symbol} in a new format") from e
    if not facts:
        raise SourceError(f"{NAME} has no fundamentals for {symbol}")
    return facts
