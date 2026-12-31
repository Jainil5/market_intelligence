"""Indian and US daily prices, USD/INR and fundamentals from Yahoo Finance. No key needed.

This is an unofficial address meant for personal use. Replace this one file with a licensed source
before offering the app to other people.
"""

import math
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from urllib.parse import quote as url_quote
from zoneinfo import ZoneInfo

import pandas as pd

from sources.base import SourceError, get_json

HOST = "https://query1.finance.yahoo.com"
NAME = "Yahoo Finance"
FIELDS = {
    "annualOrdinarySharesNumber": "shares", "quarterlyOrdinarySharesNumber": "shares",
    "annualOperatingRevenue": "revenue", "annualNetIncome": "net_income",
    "annualTotalDebt": "total_debt", "annualStockholdersEquity": "equity", "annualFreeCashFlow": "free_cash_flow",
    "annualOperatingCashFlow": "operating_cash_flow", "annualEBIT": "operating_profit",
    "annualInterestExpense": "interest", "annualCashAndCashEquivalents": "cash",
    "quarterlyOperatingRevenue": "quarter_revenue", "quarterlyNetIncome": "quarter_profit",
}


def _chart(symbol: str, days: int) -> dict:
    end = datetime.now(UTC)
    data = get_json(f"{HOST}/v8/finance/chart/{url_quote(symbol, safe='')}", {
        "interval": "1d", "events": "div,split", "period1": int((end - timedelta(days=days)).timestamp()),
        "period2": int(end.timestamp()) + 86400})
    try:
        return data["chart"]["result"][0]
    except (KeyError, IndexError, TypeError) as e:
        raise SourceError(f"{NAME} has no data for {symbol}") from e


def history(symbol: str, days: int) -> tuple[pd.DataFrame, tuple, list]:
    """Daily candles, the latest price, and dividends and splits, which arrive in one response."""
    data = _chart(symbol, days)
    return _candles(symbol, data), _quote(symbol, data), _actions(symbol, data)


def actions(symbol: str, days: int) -> list[tuple[str, str, float]]:
    """(date, 'dividend', amount paid on one share that day) and (date, 'split', new units for each old one)."""
    return _actions(symbol, _chart(symbol, days))


def _actions(symbol: str, data: dict) -> list[tuple[str, str, float]]:
    events = data.get("events") or {}
    try:
        day = lambda e: datetime.fromtimestamp(e["date"], UTC).date().isoformat()  # noqa: E731
        splits = [(day(e), e["numerator"] / e["denominator"]) for e in events.get("splits", {}).values()]
        # Yahoo divides old dividends by later splits. Undo that, to get what was really paid.
        paid = [(day(e), "dividend", round(e["amount"] * math.prod(r for d, r in splits if d > day(e)), 4))
                for e in events.get("dividends", {}).values()]
    except (KeyError, TypeError, ZeroDivisionError) as e:
        raise SourceError(f"{NAME} sent dividends for {symbol} in a new format") from e
    return sorted([*paid, *((d, "split", r) for d, r in splits)])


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


def splits(symbol: str, days: int) -> list[tuple[str, float]]:
    """(date, new units for each old one) for recent splits and bonus issues."""
    return [(day, ratio) for day, kind, ratio in actions(symbol, days) if kind == "split"]


def _share_change(splits: list[tuple[str, float]], counted: str, today: str) -> float | None:
    """What to multiply a number of shares by, for splits after the day it was counted. None if we cannot tell.

    Prices are restated for a split at once. Yahoo restates the old share count too, but months later: splits up to
    55 days old were not included and those of 127 days or more were, when checked on 12 companies in December 2026.
    """
    change = 1.0
    for day, ratio in splits:
        age = (date.fromisoformat(today) - date.fromisoformat(day)).days
        if day <= counted or age >= 120:
            continue
        if age > 60:
            return None
        change *= ratio
    return change


def fundamentals(symbol: str, currency: str) -> list[tuple[str, str, float]]:
    """(field, period end, value) facts from yearly reports, and revenue and profit by quarter.

    Some Indian companies, such as Infosys, are reported in dollars. Those amounts are left out rather than
    shown with the wrong sign. Only the newest number of shares is kept.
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
                if point and kind in FIELDS and (FIELDS[kind] == "shares"
                                                 or point["currencyCode"] == currency):
                    facts.append((FIELDS[kind], point["asOfDate"], float(point["reportedValue"]["raw"])))
        counts = sorted((f for f in facts if f[0] == "shares"), key=lambda f: f[1])
        facts = [f for f in facts if f[0] != "shares"]
        if counts:
            _, day, shares = counts[-1]
            change = _share_change(splits(symbol, 400), day, end.date().isoformat())
            facts += [("shares", day, shares * change)] if change else []
    except (LookupError, TypeError, ValueError, ZeroDivisionError) as e:
        raise SourceError(f"{NAME} sent fundamentals for {symbol} in a new format") from e
    if not facts:
        raise SourceError(f"{NAME} has no fundamentals for {symbol}")
    return facts
