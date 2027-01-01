"""What is coming up: results, board meetings, dividends, bonuses and splits.

Indian dates come from official notices. US companies have no official list of future dates, so for them we only say
when the same report came last year, and that nothing is announced.
"""

import json
import re
from datetime import UTC, date, datetime, timedelta

from engine import config, database, market, notify, portfolio
from engine.text import money
from sources import nse_calendar, sec_edgar
from sources.base import SourceError

INDIA = market.ZONES["IN"]
LOOK_BACK = 35  # days of notices to read the first time: results are often announced a month ahead
KINDS = {"results": "Results", "meeting": "Board meeting", "dividend": "Dividend", "bonus": "Bonus shares",
         "split": "Split", "other": "Other", "expected": "Results, not announced"}
# BSE writes every notice of a board meeting with these words.
_BSE = re.compile(r"meeting of the Board of Directors of the Company is scheduled on (\d\d/\d\d/\d{4})\s*,?(.*)", re.S)
_TOPICS = {"results": r"financial results?", "dividend": r"dividend", "bonus shares": r"bonus",
           "a split": r"\bsplit|sub-?\s?division", "a buyback": r"buy\s?-?\s?back",
           "raising money": r"fund rais|rais\w+ (?:of )?(?:funds|capital)"}


def today() -> date:
    return datetime.now(INDIA).date()


def day_name(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d:%a} {d.day} {d:%b %Y}"


def _meeting(purpose: str) -> tuple[str, str]:
    """(kind, what) for a board meeting."""
    topics = [name for name, words in _TOPICS.items() if re.search(words, purpose, re.I)]
    listed = " and ".join([", ".join(topics[:-1]), topics[-1]] if topics[1:] else topics)
    return "results" if "results" in topics else "meeting", "Board meeting" + (f" on {listed}" if topics else "")


def _actions(purpose: str) -> list[tuple[str, str, float | None]]:
    """(kind, what, rupees a share) for each share event in a purpose such as "INT DIV - RS 8.50 PER SH"."""
    text, found = re.sub(r"SUB-?\s?DIVISION", "SPLIT", purpose.upper()), []
    if re.search(r"SPLT|SPLIT", text):
        values = re.search(r"SPL(?:I)?T.*?R[SE]\.?\s*([\d.]+).*?TO\s*R[SE]\.?\s*([\d.]+)", text)
        change = f": face value goes from ₹{values[1]} to ₹{values[2]}" if values else ""
        found.append(("split", f"Split{change}", None))
    if "BONUS" in text:
        ratio = re.search(r"BONUS\D*(\d+)\s*:\s*(\d+)", text)
        found.append(("bonus", "Bonus" + (f": {ratio[1]} new for every {ratio[2]} you hold" if ratio else ""), None))
    if "DIV" in text:
        paid = [float(p) for p in re.findall(r"R[SE]\.?\s*(\d+(?:\.\d+)?)", text)]
        # Two dividends on one day are added up, but only when every one has its amount and nothing else is in the way.
        amount = sum(paid) if paid and len(paid) == text.count("DIV") else None
        found.append(("dividend", "Ex-dividend day" + (f", {money(amount, 'INR')} a share" if amount else ""), amount))
    if re.search(r"BUY\s?-?BACK", text):
        found.append(("other", "Buyback: only for people who held before this day", None))
    elif text.startswith("RIGHTS"):
        found.append(("other", "Rights issue: only for people who held before this day", None))
    return found or [("other", purpose.capitalize(), None)]


def _save_meeting(db, symbol: str, day: str, purpose: str, announced: str, source: str, url: str) -> None:
    kind, what = _meeting(purpose)
    moved = None
    if kind == "results":
        # A company has one results meeting ahead of it at a time, so the newest notice counts.
        for old in db.execute("SELECT * FROM events WHERE symbol = ? AND kind = 'results' AND date != ?",
                              (symbol, day)).fetchall():
            if old["announced"] > announced and day > old["announced"]:
                return
            if old["announced"] < announced and old["date"] > announced:
                db.execute("DELETE FROM events WHERE symbol = ? AND kind = 'results' AND date = ?",
                           (symbol, old["date"]))
                moved = old["date"]
    # A BSE notice links to the notice itself, NSE only to a list, so BSE's link stays.
    db.execute("""INSERT INTO events (symbol,date,kind,what,amount,announced,moved_from,source,url)
                  VALUES (?,?,?,?,NULL,?,?,?,?) ON CONFLICT (symbol, date, kind) DO UPDATE SET what = excluded.what,
                  source = excluded.source, url = excluded.url WHERE excluded.source != 'NSE' OR source = 'NSE'""",
               (symbol, day, kind, what, announced, moved, source, url))


def _read_nse(now: datetime) -> list[str]:
    """Read the daily bundles we have not read yet, oldest first."""
    known = {r["symbol"] for r in database.rows("SELECT symbol FROM instruments WHERE market = 'IN'")}
    saved = database.rows("SELECT value FROM settings WHERE key = 'nse_bundles'")
    done = set(json.loads(saved[0]["value"])) if saved else set()
    first = now.date() - timedelta(days=LOOK_BACK)
    done = {d for d in done if d >= first.isoformat()}
    for n in range(LOOK_BACK + 1):
        day = first + timedelta(days=n)
        # NSE publishes in the evening of trading days.
        if day.isoformat() in done or day.weekday() > 4 or (day == now.date() and now.hour < 18):
            continue
        try:
            found = nse_calendar.bundle(day)
        except SourceError as e:
            return [f"NSE calendar: {e}"]  # the rest is read next time
        if found is None and (now.date() - day).days < 4:
            continue  # it may only be late
        with database.connect() as db:
            if found:
                for symbol, date_, purpose in found.meetings:
                    if symbol in known and date_ >= day.isoformat():
                        _save_meeting(db, symbol, date_, purpose, day.isoformat(), "NSE", nse_calendar.MEETINGS_PAGE)
                db.executemany("INSERT OR IGNORE INTO announcements VALUES (?,?,?)",
                               [(symbol, day.isoformat(), title) for symbol, title in found.announcements
                                if symbol in known])
                if not done or day.isoformat() > max(done):  # each bundle lists every share event still ahead
                    db.execute("DELETE FROM events WHERE source = 'NSE' AND date >= ? AND kind NOT IN "
                               "('results','meeting')", (day.isoformat(),))
                    together = {}  # an interim and a special dividend can be two rows for one day
                    for symbol, date_, purpose in found.actions:
                        if symbol in known:
                            together.setdefault((symbol, date_), []).append(purpose)
                    for (symbol, date_), purposes in together.items():
                        for kind, what, amount in _actions(" / ".join(purposes)):
                            db.execute("INSERT OR REPLACE INTO events "
                                       "(symbol,date,kind,what,amount,announced,source,url) "
                                       "VALUES (?,?,?,?,?,?,'NSE',?)",
                                       (symbol, date_, kind, what, amount, day.isoformat(), nse_calendar.ACTIONS_PAGE))
            done.add(day.isoformat())
            db.execute("INSERT OR REPLACE INTO settings VALUES ('nse_bundles', ?)", (json.dumps(sorted(done)),))
    return []


def _read_bse() -> None:
    """Notices already saved as filings. They arrive during the day, before NSE's bundle."""
    since = (datetime.now(UTC) - timedelta(days=LOOK_BACK)).isoformat()
    with database.connect() as db:
        for f in db.execute("""SELECT n.title, n.url, n.published_at, l.symbol FROM news_items n
                               JOIN news_links l ON l.news_id = n.id WHERE n.source = 'BSE announcements'
                               AND n.published_at >= ? AND n.title LIKE '%Board of Directors%scheduled on%'
                               ORDER BY n.published_at""", (since,)).fetchall():
            if notice := _BSE.search(f["title"]):
                day = datetime.strptime(notice[1], "%d/%m/%Y").date().isoformat()
                announced = datetime.fromisoformat(f["published_at"]).astimezone(INDIA).date().isoformat()
                if day >= announced:
                    _save_meeting(db, f["symbol"], day, notice[2], announced, "BSE", f["url"])


def _read_us(now: datetime) -> list[str]:
    """Once a week, when each US company gave the same results last year."""
    last = database.rows("SELECT value FROM settings WHERE key = 'us_results_at'")
    if last and last[0]["value"] > (now.date() - timedelta(days=7)).isoformat():
        return []
    failures = []
    for s in database.rows("SELECT * FROM tracked WHERE market = 'US' AND sector != 'Index' ORDER BY symbol"):
        try:
            days = sec_edgar.results_days(s["yahoo"])
        except SourceError as e:
            failures.append(f"US results dates, {s['symbol']}: {e}")
            if len(failures) == 3:
                break
            continue
        # 364 days later is the same day of the week.
        ahead = [(d, d + timedelta(days=364)) for d in days if d + timedelta(days=364) >= now.date()]
        ahead = [(d, next_) for d, next_ in ahead if (next_ - max(days)).days > 45]  # not if it is out already
        with database.connect() as db:
            db.execute("DELETE FROM events WHERE symbol = ? AND kind = 'expected'", (s["symbol"],))
            if ahead:
                d, next_ = min(ahead)
                db.execute("INSERT INTO events (symbol,date,kind,what,announced,source,url) VALUES (?,?,?,?,?,?,?)",
                           (s["symbol"], next_.isoformat(), "expected",
                            f"Results, date not announced. Last year: {day_name(d.isoformat())}",
                            now.date().isoformat(), sec_edgar.NAME, sec_edgar.company_page(s["yahoo"])))
    if not failures:
        with database.connect() as db:
            db.execute("INSERT OR REPLACE INTO settings VALUES ('us_results_at', ?)", (now.date().isoformat(),))
    return failures


def refresh(now: datetime | None = None) -> list[str]:
    """Read new notices. Returns one line for each source that failed. Safe to run often."""
    if config.is_demo():
        return []
    now = now or datetime.now(INDIA)
    failures = _read_nse(now)
    _read_bse()
    return failures + _read_us(now)


def upcoming(symbols: list[str] | None = None, days: int = 14, start: date | None = None) -> list[dict]:
    """Events from today on, soonest first. `symbols=None` means every stock that is followed."""
    start = start or today()
    marks = ",".join("?" * len(symbols or []))
    wanted = "symbol IN (SELECT symbol FROM tracked)" if symbols is None else f"symbol IN ({marks})"
    return database.rows(
        f"""SELECT e.*, i.name, i.market FROM events e JOIN instruments i USING (symbol)
            WHERE date BETWEEN ? AND ? AND {wanted} ORDER BY date, i.name, kind""",
        (start.isoformat(), (start + timedelta(days=days)).isoformat(), *(symbols or [])))


def mine() -> list[str]:
    """What the user owns or watches."""
    watched = [r["symbol"] for r in database.rows("SELECT DISTINCT symbol FROM watchlist_items")]
    return sorted({*portfolio.owned_symbols(), *watched})


def read_up_to() -> str | None:
    """The newest day whose NSE notices are in."""
    saved = database.rows("SELECT value FROM settings WHERE key = 'nse_bundles'")
    return max(json.loads(saved[0]["value"]), default=None) if saved else None


def line(event: dict, held: dict | None = None) -> str:
    """One event as a sentence part. `held` is {symbol: quantity} to say what a dividend comes to."""
    text = f"{event['name']}: {event['what']}"
    if event["moved_from"]:
        text += f" (moved from {day_name(event['moved_from'])})"
    if event["amount"] and (units := (held or {}).get(event["symbol"])):
        text += f". You hold {units.normalize():f}, so {money(float(units) * event['amount'], 'INR', 0)} before tax"
    return text


def holdings() -> dict:
    return {p["symbol"]: p["quantity"] for p in portfolio.positions() if p["quantity"]}


def remind(now: datetime) -> bool:
    """The evening before, one message about tomorrow's events in what the user owns or watches."""
    tomorrow = now.date() + timedelta(days=1)
    found = [e for e in upcoming(mine(), 0, tomorrow) if e["kind"] != "expected"]
    if not found:
        return False
    held = holdings()
    with database.connect() as db:
        return notify.queue(db, "event", f"Tomorrow, {day_name(tomorrow.isoformat())}",
                            "\n".join(f"• {line(e, held)}" for e in found), key=f"events:{tomorrow}")
