"""Put several stocks, indices or coins side by side."""

from datetime import date, timedelta

import numpy as np
import pandas as pd

from engine import database, market

PERIODS = {"1 month": 30, "3 months": 91, "6 months": 182, "1 year": 365, "3 years": 1095, "5 years": 1825}
MOST = 5


def compare(symbols: list[str], days: int) -> dict:
    """Percent change from the first day they all have a price. Dividends are not in it, and each keeps its currency."""
    symbols = list(dict.fromkeys(database.instrument(s)["symbol"] for s in symbols))
    if not 1 <= len(symbols) <= MOST:
        raise ValueError(f"Choose 1 to {MOST}")
    since = (date.today() - timedelta(days=days)).isoformat()
    closes = {}
    for s in symbols:
        bars = market.candles(s)
        closes[s] = bars[bars["date"] >= since].set_index("date")["close"]
    missing = [s for s, c in closes.items() if len(c) < 2]
    used = {s: c for s, c in closes.items() if s not in missing}
    if not used:
        return {"since": None, "rows": [], "lines": [], "together": {}, "no_prices": missing}
    start = max(c.index[0] for c in used.values())
    # Markets close on different days, so each keeps its last price until its next one.
    table = pd.DataFrame(used).sort_index().ffill()
    table = table[table.index >= start]
    change = (table / table.iloc[0] - 1) * 100
    # Weekly steps, so that markets in different time zones can be compared fairly.
    weekly = table.set_axis(pd.to_datetime(table.index)).resample("W").last().pct_change().dropna()
    together = weekly.corr() if len(weekly) >= 12 else pd.DataFrame()
    rows = []
    for s in used:
        own = used[s][used[s].index >= start]
        info = database.instrument(s)
        rows.append({
            "symbol": s, "name": info["name"], "currency": info["currency"], "change_pct": float(change[s].iloc[-1]),
            "biggest_fall_pct": float((own / own.cummax() - 1).min() * 100),
            "usual_daily_move_pct": float(np.log(own).diff().std() * 100) if len(own) > 5 else None})
    return {
        "since": start, "no_prices": missing, "rows": rows,
        "lines": [{"symbol": s, "points": [{"date": d, "change_pct": round(float(v), 4)}
                                           for d, v in change[s].items()]} for s in used],
        "together": {a: {b: round(float(together.loc[a, b]), 2) for b in together} for a in together}}
