"""Indian and US daily prices, USD/INR and fundamentals from Yahoo Finance. No key needed.

This is an unofficial address meant for personal use. Replace this one file with a licensed source
before offering the app to other people.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from urllib.parse import quote as url_quote
from zoneinfo import ZoneInfo

import pandas as pd

from sources.base import SourceError, get_json

HOST = "https://query1.finance.yahoo.com"
NAME = "Yahoo Finance"
FIELDS = {
    "trailingMarketCap": "market_cap", "trailingPeRatio": "pe_ratio", "trailingPbRatio": "price_to_book",
    "annualTotalRevenue": "revenue", "annualNetIncome": "net_income", "annualDilutedEPS": "eps",
    "annualTotalDebt": "total_debt", "annualStockholdersEquity": "equity", "annualFreeCashFlow": "free_cash_flow",
}


def _chart(symbol: str, days: int) -> dict:
    end = datetime.now(UTC)
    data = get_json(f"{HOST}/v8/finance/chart/{url_quote(symbol, safe='')}", {
        "interval": "1d", "period1": int((end - timedelta(days=days)).timestamp()),
        "period2": int(end.timestamp()) + 86400})
    try:
        return data["chart"]["result"][0]
    except (KeyError, IndexError, TypeError) as e:
        raise SourceError(f"{NAME} has no data for {symbol}") from e


def candles(symbol: str, days: int) -> tuple[pd.DataFrame, str]:
    data = _chart(symbol, days)
    try:
        zone = ZoneInfo(data["meta"]["exchangeTimezoneName"])
        bars = pd.DataFrame(data["indicators"]["quote"][0])[["open", "high", "low", "close", "volume"]]
        bars.insert(0, "date", [datetime.fromtimestamp(t, zone).date().isoformat() for t in data["timestamp"]])
    except (KeyError, IndexError, TypeError, ValueError) as e:
        raise SourceError(f"{NAME} sent prices for {symbol} in a new format") from e
    return bars, NAME


def quote(symbol: str) -> tuple[Decimal, datetime, str, str]:
    meta = _chart(symbol, 5).get("meta", {})
    try:
        return (Decimal(str(meta["regularMarketPrice"])), datetime.fromtimestamp(meta["regularMarketTime"], UTC),
                "delayed", NAME)
    except (KeyError, TypeError, ArithmeticError) as e:
        raise SourceError(f"{NAME} has no latest price for {symbol}") from e


def fundamentals(symbol: str) -> list[tuple[str, str, float]]:
    """(field, period end, value) facts as reported, newest last."""
    end = datetime.now(UTC)
    data = get_json(f"{HOST}/ws/fundamentals-timeseries/v1/finance/timeseries/{url_quote(symbol, safe='')}", {
        "type": ",".join(FIELDS), "period1": int((end - timedelta(days=5 * 365)).timestamp()),
        "period2": int(end.timestamp())})
    facts = []
    try:
        for series in data["timeseries"]["result"]:
            kind = series["meta"]["type"][0]
            for point in series.get(kind) or []:
                if point and kind in FIELDS:
                    facts.append((FIELDS[kind], point["asOfDate"], float(point["reportedValue"]["raw"])))
    except (KeyError, IndexError, TypeError, ValueError) as e:
        raise SourceError(f"{NAME} sent fundamentals for {symbol} in a new format") from e
    if not facts:
        raise SourceError(f"{NAME} has no fundamentals for {symbol}")
    return facts
