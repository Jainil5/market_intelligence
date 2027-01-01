"""Filter a whole market by price, trend and company numbers. It lists what matches and does not judge it."""

import math
from dataclasses import dataclass
from datetime import date, timedelta

import pandas as pd

from engine import config, database, keep, market


@dataclass(frozen=True)
class Field:
    label: str
    help: str
    unit: str = "%"  # "%", "x", "" or "money"


FIELDS = {
    "market_cap": Field("Market value", "Latest close times the number of shares", "money"),
    "pe_ratio": Field("PE", "Price to earnings, using the last full year. Empty for a loss", "x"),
    "price_to_book": Field("Price to book", "Market value to the company's net worth", "x"),
    "profit_margin_pct": Field("Profit margin", "Net profit out of each 100 of revenue, last full year"),
    "return_on_equity_pct": Field("Return on equity", "Net profit as a share of net worth, last full year"),
    "revenue_growth_pct": Field("Revenue growth", "Last full year against the year before"),
    "dividend_yield_pct": Field("Dividend yield", "Dividends of the past 365 days, out of each 100 of price"),
    "debt_to_equity": Field("Debt to equity", "Total debt to net worth. Empty for banks and other finance companies, "
                                              "where debt is their raw material", "x"),
    "change_1d_pct": Field("Change, 1 day", "Close against the close before"),
    "change_1w_pct": Field("Change, 1 week", "Over 7 days"),
    "change_1mo_pct": Field("Change, 1 month", "Over 30 days"),
    "change_3mo_pct": Field("Change, 3 months", "Over 91 days"),
    "change_1y_pct": Field("Change, 1 year", "Over 365 days. Dividends are not included"),
    "from_1y_high_pct": Field("From 1-year high", "0 is at the high, −20 is 20% below it"),
    "from_1y_low_pct": Field("From 1-year low", "0 is at the low, 50 is 50% above it"),
    "from_50d_average_pct": Field("From 50-day average", "Above 0 means the price is over its 50-day average"),
    "rsi_14": Field("RSI (14)", "0 to 100. Under 30 is often called oversold, over 70 overbought", ""),
    "volume_vs_usual": Field("Volume against usual", "2 means twice the average of the 20 days before", "x"),
    "usual_daily_move_pct": Field("Usual daily move", "How much it normally moves in a day"),
}
EXAMPLES = {
    "Near its 1-year high": {"from_1y_high_pct": (-5, None)},
    "Far below its 1-year high": {"from_1y_high_pct": (None, -30)},
    "Profitable, with little debt": {"return_on_equity_pct": (15, None), "debt_to_equity": (None, 0.5)},
    "Pays a dividend above 3%": {"dividend_yield_pct": (3, None)},
    "Growing, with a PE under 25": {"revenue_growth_pct": (15, None), "pe_ratio": (None, 25)},
    "Unusual volume in the latest session": {"volume_vs_usual": (2, None)},
}
TOO_OLD = timedelta(days=640)  # a yearly report older than this says little about the company now


def _company_numbers(code: str) -> dict[str, dict]:
    """Ratios for every followed company in a market. Numbers from different years are never mixed."""
    facts = pd.DataFrame(database.rows(
        "SELECT f.symbol, f.field, f.period_end, f.value, i.sector FROM fundamentals f "
        "JOIN tracked i USING (symbol) WHERE i.market = ? ORDER BY f.period_end", (code,)))
    found = {}
    if facts.empty:
        return found
    for symbol, rows in facts.groupby("symbol"):
        years = {end: dict(zip(g["field"], g["value"], strict=True)) for end, g in rows.groupby("period_end")}
        shares = [y["shares"] for _, y in sorted(years.items()) if "shares" in y]
        reports = [end for end in sorted(years) if "net_income" in years[end] or "revenue" in years[end]]
        numbers = {"shares": shares[-1] if shares else None}
        if reports and date.fromisoformat(reports[-1]) >= date.today() - TOO_OLD:
            last, end = years[reports[-1]], date.fromisoformat(reports[-1])
            profit, revenue, worth = last.get("net_income"), last.get("revenue"), last.get("equity")
            before = next((years[e].get("revenue") for e in reports[-2::-1]
                           if 350 <= (end - date.fromisoformat(e)).days <= 380), None)
            numbers |= {"report": reports[-1], "profit": profit, "worth": worth}
            if profit is not None and (revenue or 0) > 0:
                numbers["profit_margin_pct"] = profit / revenue * 100
            if profit is not None and (worth or 0) > 0:
                numbers["return_on_equity_pct"] = profit / worth * 100
            if revenue is not None and (before or 0) > 0:
                numbers["revenue_growth_pct"] = (revenue / before - 1) * 100
            if "total_debt" in last and (worth or 0) > 0 and rows["sector"].iloc[0] != "Financial Services":
                numbers["debt_to_equity"] = last["total_debt"] / worth
        found[symbol] = numbers
    return found


def _dividends(code: str) -> dict[str, float]:
    """Paid on one of today's shares over the past year. Zero if we looked and found none."""
    since = (date.today() - timedelta(days=365)).isoformat()
    found = dict.fromkeys((r["symbol"] for r in database.rows(
        "SELECT symbol FROM actions_checked JOIN tracked USING (symbol) WHERE market = ? AND since <= ?",
        (code, since))), 0.0)
    recent = database.rows("SELECT * FROM actions WHERE date > ?", (since,))
    splits = [r for r in recent if r["kind"] == "split"]
    for r in recent:
        if r["kind"] == "dividend" and r["symbol"] in found:
            later = math.prod(s["value"] for s in splits if s["symbol"] == r["symbol"] and s["date"] > r["date"])
            found[r["symbol"]] += r["value"] / later
    return found


@keep.until_changed("candles", "fundamentals", "actions", "actions_checked", *keep.FOLLOWED)
def table(code: str) -> list[dict]:
    """Every followed stock in a market with all the fields. A number we do not have is None, never a guess."""
    if code not in config.MARKETS:
        raise ValueError(f"Market must be one of {', '.join(config.MARKETS)}")
    prices, companies, rows = market.table(code), _company_numbers(code), []
    paid = _dividends(code)
    if not prices:
        return []
    # A share that stopped trading must not be compared with today's prices.
    recent = (date.fromisoformat(max(r["date"] for r in prices)) - timedelta(days=7)).isoformat()
    for r in prices:
        if r["sector"] == "Index" or r["date"] < recent:
            continue
        c = companies.get(r["symbol"], {})
        value = r["close"] * c["shares"] if c.get("shares") else None
        numbers = {**r, **c, "market_cap": value}
        for name, base in (("pe_ratio", "profit"), ("price_to_book", "worth")):
            if value and (c.get(base) or 0) > 0:
                numbers[name] = value / c[base]
        if r["symbol"] in paid:
            numbers["dividend_yield_pct"] = paid[r["symbol"]] / r["close"] * 100
        rows.append({**{k: r[k] for k in ("symbol", "name", "sector", "currency", "date", "close")},
                     "report": c.get("report"),
                     **{f: None if numbers.get(f) is None else round(numbers[f], 2) for f in FIELDS}})
    return rows


def screen(code: str, filters: dict[str, tuple[float | None, float | None]] | None = None,
           sectors: list[str] | None = None, sort_by: str = "change_1mo_pct", highest_first: bool = True) -> dict:
    """Stocks that pass every filter. Each filter is field: (at least, at most), either of which can be None.

    A stock without a number for a filter cannot pass it. `no_data` says how many that left out.
    """
    filters = filters or {}
    for name in [*filters, sort_by]:
        if name not in FIELDS:
            raise ValueError(f"Unknown field {name!r}. Choose from: {', '.join(FIELDS)}")
    for name, (low, high) in filters.items():
        if low is not None and high is not None and low > high:
            raise ValueError(f"{FIELDS[name].label}: the minimum is above the maximum")
    everything = table(code)
    known_sectors = sorted({r["sector"] for r in everything})
    wanted = {s.strip().lower() for s in sectors or []}
    if unknown := wanted - {s.lower() for s in known_sectors}:
        if everything:
            raise ValueError(f"Unknown sector {', '.join(sorted(unknown))}. Choose from: {', '.join(known_sectors)}")
    pool = [r for r in everything if not wanted or r["sector"].lower() in wanted]
    active = {n: f for n, f in filters.items() if f != (None, None)}
    found = [r for r in pool if all(
        r[n] is not None and (low is None or r[n] >= low) and (high is None or r[n] <= high)
        for n, (low, high) in active.items())]
    sign = -1 if highest_first else 1
    found.sort(key=lambda r: (r[sort_by] is None, sign * (r[sort_by] or 0), r["symbol"]))
    return {"market": code, "searched": len(pool), "matching": len(found), "sectors": known_sectors,
            "no_data": {n: missing for n in active if (missing := sum(r[n] is None for r in pool))}, "stocks": found}
