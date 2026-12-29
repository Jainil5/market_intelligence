"""Background jobs, in a separate process: python -m worker.main

Prices and news stay fresh, and once a day the model's old forecasts are checked and new ones are made.
Jobs only run while the laptop is awake.
"""

import logging
import subprocess
import sys

from apscheduler.schedulers.blocking import BlockingScheduler

from engine import config, database, market
from sources import news

log = logging.getLogger("worker")


def _logged(name: str, work) -> None:
    try:
        with database.job(name) as notes:
            notes += work()
        log.info("%s: %s", name, "; ".join(notes) or "done")
    except database.AlreadyRunning as e:
        log.info("%s", e)
    except Exception:
        log.exception("%s failed", name)


def news_job() -> None:
    def work():
        new, failures = news.refresh()
        return [f"{new} new items", *failures]
    _logged("news", work)


def daily_job() -> None:
    """Prices first, then check, retrain if needed, and forecast."""
    _logged("prices", market.refresh_many)
    done = subprocess.run([sys.executable, "-m", "pipeline.run", "all"], cwd=config.ROOT,
                          capture_output=True, text=True)
    log.info("pipeline: %s", (done.stdout if done.returncode == 0 else done.stderr[-2000:]).strip())


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    scheduler = BlockingScheduler(
        timezone="Asia/Kolkata", job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 6 * 3600})
    scheduler.add_job(news_job, "interval", minutes=30)
    # 06:30 in India: the Indian, US and crypto (UTC) days are all finished by then.
    scheduler.add_job(daily_job, "cron", hour=6, minute=30)
    news_job()
    daily_job()  # catch up on whatever was missed while the laptop was off
    log.info("Worker is running. Press Ctrl+C to stop.")
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        pass


if __name__ == "__main__":
    main()
