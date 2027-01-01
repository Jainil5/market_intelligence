"""Download everything for the stocks the user chose. Stopping halfway is fine: the next run carries on."""

from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime, timedelta

from engine import config, database, events, jumps, market
from sources import yahoo
from sources.base import SourceError

Progress = Callable[[str, int, int], None]  # what is being fetched, how many are done, how many in total
WORKERS = 3  # requests still start 0.3 seconds apart, however many wait for an answer
GIVE_UP_AFTER = 10
FACTS_VERSION = "3"
FACTS_KEEP = timedelta(days=30)  # yearly reports change once a year


def _each(label: str, symbols: list[str], work: Callable[[str], object], progress: Progress | None) -> list[str]:
    """Run `work` for every symbol. Many failures in a row mean the source is down or wants us to stop, so stop."""
    failures, in_a_row = [], 0
    pool = ThreadPoolExecutor(WORKERS)
    jobs = {pool.submit(work, s): s for s in symbols}
    try:
        for done, job in enumerate(as_completed(jobs), start=1):
            try:
                job.result()
                in_a_row = 0
            except SourceError as e:
                failures.append(f"{jobs[job]}: {e}")
                in_a_row += 1
            if progress:
                progress(label, done, len(symbols))
            if in_a_row >= GIVE_UP_AFTER:
                failures.append(f"{label}: stopped early because the source kept failing. Run this again later to "
                                "carry on.")
                break
    finally:  # also when the user stops it: drop what has not started
        pool.shutdown(cancel_futures=True)
    return failures


def prices(symbols: Iterable[str] | None = None, everything: bool = False,
           progress: Progress | None = None) -> list[str]:
    """Daily prices. Skips what is already up to date unless `everything`. Returns one line per failure."""
    if config.is_demo():
        from demo import seed
        seed.load()
        return []
    failures = []
    try:
        market.refresh_usd_inr()
    except SourceError as e:
        failures.append(f"USD/INR: {e}")
    wanted = list(symbols or [r["symbol"] for r in database.rows("SELECT symbol FROM tracked ORDER BY symbol")])
    failures += _each("Prices", [s for s in wanted if everything or market.is_old(s)], market.refresh, progress)
    return failures + jumps.check(progress)


def facts(progress: Progress | None = None) -> list[str]:
    """Company fundamentals, for those not fetched in the past month."""
    if config.is_demo():
        return []
    if not database.rows("SELECT 1 FROM settings WHERE key = 'facts_version' AND value = ?", (FACTS_VERSION,)):
        with database.connect() as db:  # saved by a version that could get the number of shares wrong
            db.execute("DELETE FROM fundamentals")
            db.execute("INSERT OR REPLACE INTO settings VALUES ('facts_version', ?)", (FACTS_VERSION,))
    stocks = {r["symbol"]: r for r in database.rows(
        """SELECT * FROM tracked t WHERE market != 'CRYPTO' AND sector != 'Index' AND NOT EXISTS
             (SELECT 1 FROM fundamentals WHERE symbol = t.symbol AND fetched_at >= ?) ORDER BY symbol""",
        ((datetime.now(UTC) - FACTS_KEEP).isoformat(timespec="seconds"),))}

    def fetch(symbol: str) -> None:
        s = stocks[symbol]
        market.save_fundamentals(symbol, yahoo.fundamentals(s["yahoo"], s["currency"]), yahoo.NAME)
    return _each("Company reports", list(stocks), fetch, progress)


def run(progress: Progress | None = None) -> list[str]:
    """Prices, company reports, then what is coming up."""
    failures = prices(progress=progress) + facts(progress)
    if progress:
        progress("Calendar", 0, 1)
    return failures + events.refresh()


def minutes(top: int) -> int:
    """Roughly how long a first download takes with this many Indian stocks: about 1.1 seconds each, as measured."""
    others = database.rows("SELECT COUNT(*) AS n FROM instruments WHERE market != 'IN'")[0]["n"]
    return max(1, round((top + others) * 1.1 / 60))
