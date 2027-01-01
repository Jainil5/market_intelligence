"""Background jobs, in a separate process: python -m worker.main

Alerts are checked every minute. Prices and news stay fresh, and once a day the model's old forecasts are
checked and new ones are made. The morning brief comes at 08:00 and the weekly report on Saturday at 09:00.
Unusual moves in the user's stocks are reported after 19:10, and those in the US in the morning.
New quarterly results are told the day they come out.
A reminder of tomorrow's results and dividends comes at 20:00. If the user asked for one message a day, the last two
become one evening message about what needs a look. A serious red flag is always told at once.
Leo's own tasks run at 19:45, on Saturday at 09:30, or after a company's results.
The review of last month comes on the 1st. What the user entered is backed up at 21:10.
Jobs only run while the laptop is awake.
"""

import logging
import subprocess
import sys
from datetime import date, datetime

from apscheduler.schedulers.blocking import BlockingScheduler

from engine import (
    alerts,
    backup,
    checkup,
    config,
    database,
    download,
    events,
    funds,
    lock,
    market,
    notify,
    portfolio,
    redflags,
    results_day,
)
from leo import briefs, detective, tasks, worry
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
        failures += events.refresh()
        redflags.warn()
        failures += results_day.refresh()
        _tell_results()
        return [f"{new} new items", *failures]
    _logged("news", work)
    notify.deliver()


def _tell_results() -> None:
    if not worry.one_message():  # then they are in the evening message
        results_day.tell()


def results_job() -> None:
    """NSE's list of results is short, so on a day that matters it is read every five minutes."""
    if results_day.due():
        _logged("results", results_day.refresh)
        _tell_results()
        notify.deliver()


def daily_job() -> None:
    """Prices and company reports first, then check, retrain if needed, and forecast."""
    _logged("prices", download.run)
    if funds.holdings():
        _logged("fund prices", funds.refresh)
    done = subprocess.run([sys.executable, "-m", "pipeline.run", "all"], cwd=config.ROOT,
                          capture_output=True, text=True)
    log.info("pipeline: %s", (done.stdout if done.returncode == 0 else done.stderr[-2000:]).strip())
    moves_job()


def evening_job() -> None:
    """After India's session: its closing prices, the newest filings, then what moved in an unusual way."""
    _logged("prices", download.prices)
    _logged("large deals", redflags.refresh)
    news_job()
    moves_job()


def moves_job() -> None:
    """One message for each market, unless the user has asked for one message a day."""
    if worry.one_message():
        return
    for code in detective.MARKETS:
        try:
            detective.report(code)
        except Exception:
            log.exception("detective failed for %s", code)
    notify.deliver()


def tasks_job() -> None:
    """Questions the user gave Leo to look into again and again."""
    if tasks.due():
        _logged("leo tasks", tasks.run_due)
        notify.deliver()


def backup_job() -> None:
    def work():
        problems = backup.save()
        with database.connect() as db:
            for line in problems:  # said once a day, not at every start
                notify.queue(db, "backup", "A backup could not be saved", line, key=f"backup:{date.today()}:{line}")
        return problems
    _logged("backup", work)


def catch_up() -> None:
    """Whatever was missed while the laptop was off."""
    backup_job()
    news_job()
    daily_job()
    brief_job()
    tasks_job()


def alerts_job() -> None:
    alerts.check()
    notify.deliver()
    with database.connect() as db:
        db.execute("INSERT OR REPLACE INTO settings VALUES ('worker_seen', ?)", (database.now(),))


def brief_job(now: datetime | None = None) -> None:
    """Make whichever briefs are due today. Safe to run often: each is only made once."""
    now = now or datetime.now(briefs.INDIA)
    if now.hour >= 8:
        market.freshen(portfolio.owned_symbols())
        if not worry.one_message():
            checkup.watch()
        briefs.make("morning", now.date())
        briefs.make("monthly", now.date())
    if now.weekday() == 5 and now.hour >= 9:
        briefs.make("weekly", now.date())
    if now.hour >= 20:  # NSE's notices of the day are out by then
        if worry.one_message():
            worry.tell(now)
        else:
            events.remind(now)
    notify.deliver()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("apscheduler").setLevel(logging.WARNING)
    if (mine := lock.take(config.data_dir() / "worker.lock")) is None:  # two would send every message twice
        log.info("The worker is already running, so this one is not needed.")
        return
    scheduler = BlockingScheduler(
        timezone="Asia/Kolkata", job_defaults={"coalesce": True, "max_instances": 1, "misfire_grace_time": 6 * 3600})
    scheduler.add_job(news_job, "interval", minutes=30)
    scheduler.add_job(results_job, "interval", minutes=5)
    scheduler.add_job(tasks_job, "interval", minutes=10)
    # 06:30 in India: the Indian, US and crypto (UTC) days are all finished by then.
    scheduler.add_job(daily_job, "cron", hour=6, minute=30)
    scheduler.add_job(evening_job, "cron", hour=19, minute=10)
    scheduler.add_job(backup_job, "cron", hour=21, minute=10)
    scheduler.add_job(alerts_job, "interval", minutes=1, next_run_time=datetime.now(briefs.INDIA))
    scheduler.add_job(brief_job, "cron", hour="8-23", minute=0)  # hourly, so a sleeping laptop still catches up
    scheduler.add_job(catch_up)
    log.info("Worker is running. Press Ctrl+C to stop.")
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        mine.close()


if __name__ == "__main__":
    main()
