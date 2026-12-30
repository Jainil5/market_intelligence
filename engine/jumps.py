"""False jumps in saved Indian prices, checked against NSE's own daily file and corrected.

Yahoo restates old prices after a split or bonus, but sometimes stops at a 1 January and leaves everything before it as
it was. It also shows a company break-up as a fall, though the owner got shares of the new company. Prices before such a
day are multiplied by the factor worked out here. Prices from that day on are never touched.
"""

from collections.abc import Callable
from datetime import UTC, date, datetime

import pandas as pd

from engine import config, database
from sources import nse_calendar
from sources.base import SourceError

BIG_GAP = (0.8, 1.3)  # an opening price this far from the last close is looked up
SAME = 0.02  # two ratios this close are the same
REASONS = {"split": "a split or bonus that the price source missed", "breakup": "a company break-up"}
PRICES = ["open", "high", "low", "close"]


def correct(symbol: str, bars: pd.DataFrame) -> pd.DataFrame:
    """Freshly downloaded prices with the known corrections. If the source has since repaired a jump, it is left."""
    known = database.rows("SELECT * FROM price_checks WHERE symbol = ? AND factor != 1 ORDER BY date", (symbol,))
    if not known:
        return bars
    bars = bars.sort_values("date").reset_index(drop=True)
    bars = bars.astype(dict.fromkeys([*PRICES, "volume"], float))
    before, close = bars["date"].shift(), bars["close"].copy()  # compare with what was downloaded, not with our repairs
    for k in known:
        at = bars.index[(bars["date"] == k["date"]) & (before == k["before"])]
        if len(at) and abs(close[at[0]] / close[at[0] - 1] / k["seen"] - 1) < SAME:
            old = bars.index < at[0]
            bars.loc[old, PRICES] *= k["factor"]
            if k["reason"] == "split":
                bars.loc[old, "volume"] /= k["factor"]
    return bars


def corrections(symbol: str | None = None) -> list[dict]:
    """What was corrected, newest first."""
    return [{**r, "why": REASONS[r["reason"]]} for r in database.rows(
        "SELECT p.symbol, i.name, p.date, p.factor, p.reason FROM price_checks p JOIN instruments i USING (symbol) "
        "WHERE p.factor != 1 AND (? IS NULL OR p.symbol = ?) ORDER BY p.date DESC, p.symbol", (symbol, symbol))]


def _suspects() -> list[dict]:
    """Days not checked yet: every big gap, and the first trading day of each year, where Yahoo's faults are."""
    return database.rows(
        """WITH days AS (SELECT c.symbol, c.date, c.open, c.high, c.low, c.close, LAG(c.date) OVER w AS before,
                                LAG(c.close) OVER w AS last FROM candles c JOIN tracked i USING (symbol)
                         WHERE i.market = 'IN' AND i.symbol != 'NIFTY50'
                         WINDOW w AS (PARTITION BY symbol ORDER BY date))
           SELECT days.* FROM days LEFT JOIN price_checks p ON p.symbol = days.symbol AND p.date = days.date
           WHERE p.symbol IS NULL AND days.before IS NOT NULL AND (days.open / days.last < ?
             OR days.open / days.last > ?
             OR substr(days.before, 1, 4) != substr(days.date, 1, 4)) ORDER BY days.date""", BIG_GAP)


def _judge(row: dict, day: nse_calendar.Prices, before: nse_calendar.Prices) -> tuple[float, str]:
    """(what to multiply older prices by, why). 1 if the move was real, or NSE's file does not settle it."""
    name = row["symbol"]
    if name not in day.prices:  # the company has another symbol now; find the one with exactly these prices
        same = [s for s, p in day.prices.items()
                if all(abs(a - row[k]) < 0.011 for a, k in zip(p, PRICES, strict=True))]
        name = same[0] if len(same) == 1 else None
    if name is None or name not in before.prices:
        return 1.0, "not in NSE's file"
    opened, *_, closed = day.prices[name]
    last = before.prices[name][3]
    # How many of today's shares one share was then, according to the saved price.
    old, new = last / row["last"], closed / row["close"]
    ratio, really = day.share_ratio(name), closed / last
    if abs(new / old - 1) > SAME:
        # The saved prices change scale here. That is right on the day of a split, and wrong on any other.
        missed = not ratio and not day.broken_up(name) and BIG_GAP[0] < really < BIG_GAP[1]
        return (old / new, "split") if missed else (1.0, "real")
    if ratio and BIG_GAP[0] < really / ratio < BIG_GAP[1]:  # a split today, and older prices are still as they were
        return ratio, "split"
    if day.broken_up(name) and opened < last:
        # The usual way: the first price without the new company, against the last one with it.
        return opened / last, "breakup"
    return 1.0, "real"


def check(progress: Callable[[str, int, int], None] | None = None) -> list[str]:
    """Look up new suspicious days and correct the saved prices. Returns one line per failure."""
    if config.is_demo():
        return []
    by_day: dict[str, list[dict]] = {}
    for row in _suspects():
        by_day.setdefault(row["date"], []).append(row)
    files: dict[str, nse_calendar.Prices | None] = {}

    def file(day: str) -> nse_calendar.Prices | None:
        if day not in files:
            files[day] = nse_calendar.prices(date.fromisoformat(day))
        return files[day]
    for done, (day, rows) in enumerate(sorted(by_day.items()), start=1):
        for row in rows:
            try:
                now, before = file(day), file(row["before"])
            except SourceError as e:
                return [f"Checking price jumps: {e}"]  # carries on next time
            if now is None and (datetime.now(UTC).date() - date.fromisoformat(day)).days < 4:
                continue  # it may only be late
            factor, reason = _judge(row, now, before) if now and before else (1.0, "not in NSE's file")
            _save(row, factor, reason)
        if progress:
            progress("Price jumps", done, len(by_day))
    return []


def _save(row: dict, factor: float, reason: str) -> None:
    """Remember the answer and correct what is saved, both or neither."""
    symbol, day = row["symbol"], row["date"]
    with database.connect() as db:
        new = db.execute(
            "INSERT OR IGNORE INTO price_checks VALUES (?,?,?,?,?,?,?)",
            (symbol, day, row["before"], row["close"] / row["last"], factor, reason, database.now())).rowcount
        if new and factor != 1:
            db.execute("UPDATE candles SET open = open * :f, high = high * :f, low = low * :f, close = close * :f, "
                       "volume = volume / :v WHERE symbol = :s AND date < :d",
                       {"f": factor, "v": factor if reason == "split" else 1, "s": symbol, "d": day})
