"""Tries every part of the setup for real and says what to do about each one that does not work.

It changes nothing. It shows one test pop-up, asks the local AI one question, and asks each source for one thing.
"""

import asyncio
import json
import os
import platform
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx
import keyring
from keyring.errors import KeyringError

from engine import autostart, backup, config, database, market, notify
from engine.evidence import Evidence
from sources import (
    amfi,
    base,
    crypto,
    news,
    nse,
    nse_calendar,
    nse_deals,
    nse_results,
    polymarket,
    sec_edgar,
    stocktwits,
    yahoo,
)

OK = "ok"
OFF = "off"  # not set up, and the rest works without it
DOWN = "down"  # a site that does not answer now; the user cannot do anything about it
FIX = "fix"  # needs something from the user
MIN_FREE_GB = 2
WORKER_SILENT = timedelta(minutes=3)  # it reports every minute
PRICES_OLD = timedelta(days=5)  # a long weekend is not a fault
SLOW_SECONDS = 60
JAVA = (17, 21)  # the versions Spark says it runs on
JOBS = {"prices": "prices and company reports", "news": "news", "pipeline": "forecasts", "backup": "backup",
        "results": "results", "large deals": "large deals",
        "leo tasks": "Leo's tasks"}


@dataclass(frozen=True)
class Check:
    group: str
    name: str
    state: str
    text: str
    fix: str = ""


# --- This computer ---

def _computer() -> list[Check]:
    group = "This computer"
    folder = config.data_dir()
    found = []
    try:
        with tempfile.TemporaryFile(dir=folder):
            pass
        free = shutil.disk_usage(folder).free / 1e9
        found.append(Check(group, "Disk", OK if free >= MIN_FREE_GB else FIX, f"{free:.0f} GB free.",
                           "" if free >= MIN_FREE_GB else "Free some space. Prices and backups can stop being saved."))
    except OSError as e:
        found.append(Check(group, "Disk", FIX, f"The app cannot write to {folder} ({e.strerror}).",
                           "Allow it, or set MI_DATA_DIR to another folder."))
    whole = database.rows("PRAGMA quick_check(1)")[0]["quick_check"] == "ok"
    found.append(Check(group, "Your data", OK if whole else FIX, f"Saved in {folder}." if whole else
                       "The database file is damaged.", "" if whole else
                       f"Stop the app, move {database.path().name} out of {folder}, then run: "
                       "mi restore <backup file>"))
    return found


def _prices() -> list[Check]:
    found = []
    for r in database.rows("""SELECT t.market, COUNT(*) AS n, COUNT(c.newest) AS priced, MAX(c.newest) AS newest
                              FROM tracked t LEFT JOIN
                              (SELECT symbol, MAX(date) AS newest FROM candles GROUP BY symbol) c
                              USING (symbol) GROUP BY t.market ORDER BY t.market DESC"""):
        name = f"Prices, {config.MARKETS[r['market']]}"
        if not r["priced"]:
            found.append(Check("This computer", name, FIX, "None are saved yet.", "Run: mi download"))
            continue
        old = market.last_complete_day(r["market"]) - date.fromisoformat(r["newest"]) > PRICES_OLD
        few = r["priced"] < .9 * r["n"]
        found.append(Check("This computer", name, FIX if (old or few) and not config.is_demo() else OK,
                           f"{r['priced']} of {r['n']} followed have prices, up to {r['newest']}.",
                           "Run: mi download" if (old or few) and not config.is_demo() else ""))
    return found


def _backups() -> list[Check]:
    group, found = "This computer", []
    if config.is_demo():
        return []
    holds, files, place = backup.now(), backup.saved(), backup.folder()
    entered = any(v for k, v in holds.items() if k != "forecasts")
    if not entered:
        found.append(Check(group, "Backup", OFF, "You have not entered anything yet, so there is nothing to back up."))
    elif not files or (date.today() - date.fromisoformat(files[0].stem[-10:])).days > 3:
        found.append(Check(group, "Backup", FIX, f"The last one is from {files[0].stem[-10:]}." if files else
                           "There is none.", "Run: mi backup. The daily worker makes one every day."))
    else:
        found.append(Check(group, "Backup", OK, f"The last one is from {files[0].stem[-10:]}."))
    if not place:
        if entered:
            found.append(Check(group, "Second backup folder", OFF, "Backups are only on this computer, and are lost "
                               "with it.", "You can add a folder on the Data page, under Backup."))
    elif Path(place).is_dir() and os.access(place, os.W_OK):
        found.append(Check(group, "Second backup folder", OK, f"{place} can be used."))
    else:
        found.append(Check(group, "Second backup folder", FIX, f"{place} cannot be used.",
                           "Plug the drive in, or choose another folder on the Data page, under Backup."))
    return found


# --- What runs ---

def _worker() -> list[Check]:
    group = "What is running"
    if config.is_demo():
        return [Check(group, "Daily worker", OFF, "Demo mode does not need it.")]
    seen = database.rows("SELECT value FROM settings WHERE key = 'worker_seen'")
    ago = datetime.now(UTC) - datetime.fromisoformat(seen[0]["value"]) if seen else None
    if ago is not None and ago < WORKER_SILENT:
        found = [Check(group, "Daily worker", OK, "It is running.")]
    else:
        when = "It has never run." if ago is None else f"It last ran at {seen[0]['value'][:16].replace('T', ' ')} UTC."
        found = [Check(group, "Daily worker", FIX, f"{when} Without it there are no alerts, results or briefs.",
                       "Run: mi autostart on. Or run mi start and leave it open.")]
    for job in database.rows("""SELECT job, status, detail, started_at FROM job_runs WHERE id IN
                                (SELECT MAX(id) FROM job_runs WHERE status != 'running' GROUP BY job)"""):
        if job["status"] == "failed":
            lines = job["detail"].strip().splitlines()
            found.append(Check(group, f"Last job: {JOBS.get(job['job'], job['job'])}", FIX, f"It failed on "
                               f"{job['started_at'][:10]}: {lines[-1][:200] if lines else 'no reason was saved'}",
                               "Run: mi pipeline" if job["job"] == "pipeline" else
                               "Run: mi backup" if job["job"] == "backup" else "Run: mi download"))
    return found


def _autostart() -> list[Check]:
    group, name = "What is running", "Automatic start"
    if config.is_demo():
        return []
    state, words = autostart.status()
    if state == "off":
        return [Check(group, name, OFF, words, "To start it whenever you sign in, run: mi autostart on")]
    return [Check(group, name, OK if state == "on" else FIX, words, "" if state == "on" else "Run: mi autostart on")]


def _api() -> list[Check]:
    group, name = "What is running", "API"
    try:
        answer = httpx.get("http://127.0.0.1:8000/health", timeout=2)
    except httpx.HTTPError:
        return [Check(group, name, OFF, "It is not running. Only your own programs need it.",
                      "Start it with: mi start")]
    if answer.status_code in (200, 401) and "json" in answer.headers.get("content-type", ""):
        return [Check(group, name, OK, "It answers at http://127.0.0.1:8000")]
    return [Check(group, name, FIX, "Another program uses port 8000, so the API cannot start.",
                  "Stop that program, or run: mi api --port 8001")]


# --- Messages ---

def _popup() -> list[Check]:
    group, name = "Messages", "Pop-ups"
    if config.is_demo():
        return []
    problem = notify.popup("Market Intelligence", "This is a test. Pop-ups work.")
    if problem:
        return [Check(group, name, FIX, problem, "Install it with: sudo apt install libnotify-bin" if
                      platform.system() == "Linux" and "notify-send" in problem else "Look for messages on the Alerts "
                      "page, or use Telegram: mi telegram on")]
    where = {"Darwin": "System Settings > Notifications > Script Editor",
             "Windows": "Settings > System > Notifications"}.get(platform.system(), "your notification settings")
    return [Check(group, name, OK, f"A test was sent. If you did not see it, allow it in {where}.")]


def _telegram() -> list[Check]:
    group, name = "Messages", "Telegram"
    if not (chat := notify.telegram_chat()):
        return [Check(group, name, OFF, "It is not set up.", "To get messages on your phone, run: mi telegram on")]
    try:
        notify.telegram_works(chat)
    except notify.TelegramError as e:
        return [Check(group, name, FIX, f"{e}.", "Check your internet. If that is fine, run: mi telegram on")]
    return [Check(group, name, OK, "Your bot can reach your chat. For a test message, run: mi telegram test")]


# --- AI ---

def _ai() -> list[Check]:
    from leo import client, leo
    group, name, status = "AI", "Local AI", client.status()
    if not status["running"]:
        return [Check(group, name, OFF, "Ollama is not running. Everything works without it, but Leo shows facts and "
                      "writes no sentences.", "Install it from https://ollama.com, then run: ollama pull "
                      + status["model"])]
    if not status["ready"]:
        return [Check(group, name, FIX, f"Ollama is running without the model {status['model']}.", status["hint"])]
    facts = [Evidence("price", "Example Ltd. closed at ₹105, up 5.0% on the day.", "Test"),
             Evidence("filing", "Example Ltd. won an order worth ₹20 crore that morning.", "Test")]
    start = time.monotonic()
    answer = leo.try_ai("Why did Example Ltd. move?", facts)
    took = time.monotonic() - start
    if answer["problem"]:
        return [Check(group, name, FIX, f"{status['model']} did not give a usable answer in {took:.0f} seconds. "
                      f"{answer['problem']}", "Try again, as the first answer is the slowest. If it keeps failing, "
                      "pick another model from https://ollama.com/library and set MI_MODEL to its name.")]
    slow = " That is slow, so expect to wait for each answer." if took > SLOW_SECONDS else ""
    return [Check(group, name, OK, f"{status['model']} wrote an answer in {took:.0f} seconds, and it passed the "
                  f"checks.{slow}")]


def _claude() -> list[Check]:
    """Start the connector the way Claude does, from a folder that is not the app's."""
    from mcp import Client, StdioServerParameters

    from connector.setup import server
    group, found, details = "AI", [], server()

    async def ask() -> int:
        with open(os.devnull, "w") as quiet:
            from mcp.client.stdio import stdio_client
            start = StdioServerParameters(**details, cwd=tempfile.gettempdir())
            async with asyncio.timeout(40), Client(stdio_client(start, errlog=quiet)) as client:
                return len((await client.list_tools()).tools)
    try:
        found.append(Check(group, "Connector for Claude", OK, f"It starts and offers {asyncio.run(ask())} tools."))
    except Exception:  # the library wraps every fault in its own way, and the cure is the same
        return [Check(group, "Connector for Claude", FIX, "It does not start.",
                      f"In {config.ROOT}, run: pip install -e .")]
    entries = _claude_entries()
    if not entries:
        return [*found, Check(group, "Claude", OFF, "It is not connected on this computer.",
                              "To connect it, run: mi connect")]
    for app, entry in entries.items():
        command = str(entry.get("command", ""))
        found.append(Check(group, app, OK, "It is connected to this app.") if shutil.which(command) else
                     Check(group, app, FIX, f"It is set to start {command or 'nothing'}, which does not exist.",
                           "Run: mi connect, and replace the old entry."))
    return found


def _claude_entries() -> dict[str, dict]:
    """This app's entry in each Claude app's settings on this computer. Nothing else in those files is used."""
    home = Path.home()
    desktop = {"Darwin": home / "Library" / "Application Support" / "Claude",
               "Windows": Path(os.environ.get("APPDATA", home)) / "Claude"}.get(platform.system(),
                                                                                home / ".config" / "Claude")
    found = {}
    for app, file in (("Claude Desktop", desktop / "claude_desktop_config.json"),
                      ("Claude Code", home / ".claude.json")):
        try:
            entry = json.loads(file.read_text(encoding="utf-8"))["mcpServers"]["market-intelligence"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if isinstance(entry, dict):
            found[app] = entry
    return found


# --- Forecasts and accounts ---

def _java() -> list[Check]:
    group, name = "Forecasts", "Java for Spark"
    if platform.system() == "Windows":
        return [Check(group, name, OFF, "Forecasts do not run on plain Windows. Run mi pipeline inside WSL.")]
    home = os.environ.get("JAVA_HOME")
    command = str(Path(home) / "bin" / "java") if home else "java"
    install = "Install Java 21 from https://adoptium.net, then open a new terminal."
    try:
        said = subprocess.run([command, "-version"], capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        said = None
    version = said and re.search(r'version "(?:1\.)?(\d+)', said.stderr + said.stdout)
    if not version or said.returncode:  # a Mac without Java has a `java` that only says so
        wrong = f"JAVA_HOME points to {home}, where Java does not run. " if home else "Java was not found. "
        return [Check(group, name, FIX if home else OFF, f"{wrong}Only the forecasts need it.",
                      f"Correct or remove JAVA_HOME. {install}" if home else install)]
    number = int(version[1])
    if number < JAVA[0]:
        return [Check(group, name, FIX, f"Java {number} is too old for the forecasts.", install)]
    newer = f" Spark names only 17 and {JAVA[1]}, so use {JAVA[1]} if forecasts fail." if number > JAVA[1] else ""
    return [Check(group, name, OK, f"Java {number} was found.{newer}")]


def _accounts() -> list[Check]:
    from brokers import zerodha
    group = "Accounts"
    if config.is_demo():
        return []
    try:
        keyring.get_password(notify.SERVICE, "telegram")
        store = Check(group, "Password store", OK, "It can be read.")
    except KeyringError:
        used = bool(notify.telegram_chat())
        return [Check(group, "Password store", FIX if used else OFF, "This computer's password store cannot be used, "
                      "so Zerodha and Telegram cannot be set up.", "Unlock it, or sign in to your desktop, and "
                      "try again.")]
    try:
        on = zerodha.is_on()
    except zerodha.ZerodhaError as e:
        return [store, Check(group, "Zerodha", FIX, f"{e}.", "Run: mi zerodha on")]
    return [store, Check(group, "Zerodha", OK, "Your keys are saved. You sign in on the Portfolio page each time.")
            if on else Check(group, "Zerodha", OFF, "Not set up. You can import a tradebook without it.")]


# --- Sources ---

def _feed(source: str, kind: str, url: str) -> Callable[[], object]:
    return lambda: news.parse(source, kind, base.get(url).content)


def _day_file() -> object:
    """NSE's file of the newest trading day. Not every day has one, so look back over a long weekend."""
    day = datetime.now(market.ZONES["IN"]).date()
    return next((p for n in range(1, 8) if (d := day - timedelta(days=n)).weekday() < 5
                 and (p := nse_calendar.prices(d))), None)


def sources() -> list[tuple[str, str, Callable[[], object]]]:
    """Name, what stops without it, and one small request. An empty answer counts as a failure."""
    return [
        ("Yahoo Finance", "stock prices and company numbers", lambda: yahoo.quote("^NSEI")),
        ("Binance or Coinbase", "crypto prices", lambda: crypto.quote("BTC")),
        ("NSE daily file", "the calendar and red flags", _day_file),
        ("NSE large deals", "large deals", nse_deals.latest),
        ("NSE results", "new Indian results", nse_results.feed),
        ("NSE lists", "updates to the Nifty lists",
         lambda: nse.parse(base.get(nse.ADDRESS.format(50)).content.decode("utf-8-sig", "replace"), 50)),
        ("AMFI", "mutual fund values", amfi.latest),
        *((name, "its headlines or filings", _feed(name, kind, url)) for name, kind, url in news.FEEDS),
        ("SEC EDGAR", "US filings", lambda: sec_edgar.filings("AAPL", "Apple Inc.", "AAPL")),
        ("StockTwits", "the mood about a stock", lambda: stocktwits.marks("AAPL", "US")),
        ("Polymarket", "the odds on the Economy page", lambda: polymarket.search("Fed rate")),
    ]


def _source(name: str, use: str, ask: Callable[[], object]) -> list[Check]:
    try:
        if ask():
            return [Check("Sources", name, OK, "It answers.")]
        problem = "It answered with nothing in it"
    except base.SourceError as e:
        problem = str(e)
    text = f"{problem}. This stops {use}; the rest goes on."
    if name == sec_edgar.NAME and "403" in problem and not os.environ.get("MI_SEC_CONTACT"):
        return [Check("Sources", name, FIX, text, 'SEC wants to know who asks. Set MI_SEC_CONTACT to '
                      '"your name your@email", which is sent only to SEC.')]
    return [Check("Sources", name, DOWN, f"{text} The app keeps trying.")]


# --- All of it ---

def _safe(name: str, work: Callable[[], list[Check]]) -> list[Check]:
    try:
        return work()
    except Exception as e:  # one broken check must not hide the others
        return [Check("This check itself", name, FIX, f"It stopped with {type(e).__name__}: {str(e)[:200]}",
                      "Please report this. The other lines are still right.")]


def run() -> Iterator[Check]:
    """Every check, in the same order each time. The local AI comes last, because it can take minutes."""
    parts = [("Computer", _computer), ("Prices", _prices), ("Backups", _backups), ("Worker", _worker),
             ("Automatic start", _autostart), ("API", _api),
             ("Pop-ups", _popup), ("Telegram", _telegram), ("Accounts", _accounts), ("Java", _java)]
    if not config.is_demo():  # demo mode never touches the network
        parts += [(name, lambda s=(name, use, ask): _source(*s)) for name, use, ask in sources()]
    parts += [("Claude", _claude), ("Local AI", _ai)]
    database.rows("SELECT 1")  # makes the database, so that the checks do not all try to at once
    with ThreadPoolExecutor(12) as pool:
        for part in [pool.submit(_safe, *p) for p in parts]:
            yield from part.result()


def offline(checks: list[Check]) -> bool:
    asked = [c for c in checks if c.group == "Sources"]
    return bool(asked) and all(c.state == DOWN for c in asked)


def summary(checks: list[Check]) -> str:
    wrong, down = ([c for c in checks if c.state == s] for s in (FIX, DOWN))
    off = sum(c.state == OFF for c in checks)
    left = f" {off} optional part{' is' if off == 1 else 's are'} not set up." if off else ""
    if offline(checks):
        return f"No source can be reached, so check this computer's internet first.{left}"
    left = (f" {len(down)} source{' does' if len(down) == 1 else 's do'} not answer right now." if down else "") + left
    if not wrong:
        return f"Everything that is set up works.{left}"
    return f"{len(wrong)} thing{' needs' if len(wrong) == 1 else 's need'} fixing.{left}"
