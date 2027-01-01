"""One local SQLite file. Money is stored as text so no precision is lost."""

import csv
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from engine import config

TOPS = (50, 100, 500)
DEFAULT_TOP = 100
SCHEMA = """
CREATE TABLE IF NOT EXISTS instruments (
  symbol TEXT PRIMARY KEY, name TEXT NOT NULL, market TEXT NOT NULL,
  currency TEXT NOT NULL, sector TEXT NOT NULL, yahoo TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS transactions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL REFERENCES instruments(symbol),
  type TEXT NOT NULL CHECK (type IN ('buy','sell','bonus','split')),
  quantity TEXT NOT NULL, price TEXT NOT NULL, date TEXT NOT NULL,
  account TEXT NOT NULL, source TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', fingerprint TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS candles (
  symbol TEXT NOT NULL REFERENCES instruments(symbol), date TEXT NOT NULL,
  open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL, close REAL NOT NULL, volume REAL NOT NULL,
  source TEXT NOT NULL, PRIMARY KEY (symbol, date)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS quotes (
  symbol TEXT PRIMARY KEY REFERENCES instruments(symbol), price TEXT NOT NULL,
  time TEXT NOT NULL, status TEXT NOT NULL, source TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS fx_rates (
  pair TEXT NOT NULL, date TEXT NOT NULL, rate TEXT NOT NULL, source TEXT NOT NULL, PRIMARY KEY (pair, date));
CREATE TABLE IF NOT EXISTS fundamentals (
  symbol TEXT NOT NULL REFERENCES instruments(symbol), field TEXT NOT NULL, period_end TEXT NOT NULL,
  value REAL NOT NULL, source TEXT NOT NULL, fetched_at TEXT NOT NULL, PRIMARY KEY (symbol, field, period_end));
CREATE TABLE IF NOT EXISTS actions (
  symbol TEXT NOT NULL REFERENCES instruments(symbol), date TEXT NOT NULL,
  kind TEXT NOT NULL CHECK (kind IN ('dividend','split')), value REAL NOT NULL, source TEXT NOT NULL,
  PRIMARY KEY (symbol, date, kind));
CREATE TABLE IF NOT EXISTS actions_checked (
  symbol TEXT PRIMARY KEY REFERENCES instruments(symbol), since TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS price_checks (  -- suspicious jumps, looked up at NSE. A factor of 1 means it was real
  symbol TEXT NOT NULL REFERENCES instruments(symbol), date TEXT NOT NULL, before TEXT NOT NULL,
  seen REAL NOT NULL, factor REAL NOT NULL, reason TEXT NOT NULL, at TEXT NOT NULL, PRIMARY KEY (symbol, date));
CREATE TABLE IF NOT EXISTS watchlist_items (
  watchlist TEXT NOT NULL, symbol TEXT NOT NULL REFERENCES instruments(symbol), PRIMARY KEY (watchlist, symbol));
CREATE TABLE IF NOT EXISTS news_items (
  id INTEGER PRIMARY KEY, source TEXT NOT NULL, kind TEXT NOT NULL CHECK (kind IN ('filing','news')),
  title TEXT NOT NULL, url TEXT NOT NULL UNIQUE, published_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS news_links (
  news_id INTEGER NOT NULL REFERENCES news_items(id), symbol TEXT NOT NULL REFERENCES instruments(symbol),
  PRIMARY KEY (news_id, symbol));
CREATE TABLE IF NOT EXISTS events (
  symbol TEXT NOT NULL REFERENCES instruments(symbol), date TEXT NOT NULL, kind TEXT NOT NULL, what TEXT NOT NULL,
  amount REAL, announced TEXT NOT NULL, moved_from TEXT, source TEXT NOT NULL, url TEXT NOT NULL,
  PRIMARY KEY (symbol, date, kind));
CREATE TABLE IF NOT EXISTS announcements (  -- NSE gives their day but no hour, so they are kept apart from filings
  symbol TEXT NOT NULL REFERENCES instruments(symbol), date TEXT NOT NULL, title TEXT NOT NULL,
  PRIMARY KEY (symbol, date, title));
CREATE TABLE IF NOT EXISTS deals (  -- large trades with the name of who traded, from NSE
  symbol TEXT NOT NULL REFERENCES instruments(symbol), date TEXT NOT NULL, who TEXT NOT NULL, side TEXT NOT NULL,
  quantity TEXT NOT NULL, price TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS deals_day ON deals (date, symbol);
CREATE TABLE IF NOT EXISTS funds (  -- every mutual fund, with its newest price and the growth option of both its plans
  code TEXT PRIMARY KEY, name TEXT NOT NULL, isin TEXT NOT NULL, isin2 TEXT NOT NULL, house TEXT NOT NULL,
  kind TEXT NOT NULL, plan TEXT NOT NULL, nav TEXT NOT NULL, date TEXT NOT NULL, regular TEXT, direct TEXT);
CREATE INDEX IF NOT EXISTS funds_isin ON funds (isin);
CREATE INDEX IF NOT EXISTS funds_isin2 ON funds (isin2);
CREATE TABLE IF NOT EXISTS fund_navs (
  code TEXT NOT NULL, day TEXT NOT NULL, nav TEXT NOT NULL, PRIMARY KEY (code, day)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS fund_days (  -- the newest prices of the user's own funds, to see how each day went
  code TEXT NOT NULL, day TEXT NOT NULL, nav TEXT NOT NULL, PRIMARY KEY (code, day)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS fund_holdings (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, isin TEXT NOT NULL, code TEXT NOT NULL,
  folio TEXT NOT NULL, units TEXT NOT NULL, nav TEXT NOT NULL, nav_date TEXT NOT NULL, source TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS fund_entries (  -- no date means bought before the statement began
  id INTEGER PRIMARY KEY AUTOINCREMENT, holding INTEGER NOT NULL REFERENCES fund_holdings(id), date TEXT NOT NULL,
  kind TEXT NOT NULL, units TEXT NOT NULL, amount TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS outside (  -- the economy, odds and mood, asked for at most once an hour
  key TEXT PRIMARY KEY, value TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS filed_results (  -- a quarter as the company filed it; the earlier quarters of its year too
  symbol TEXT NOT NULL REFERENCES instruments(symbol), period_end TEXT NOT NULL, consolidated INTEGER NOT NULL,
  revenue REAL, profit REAL, one_time REAL, before_revenue REAL, before_profit REAL, filed_at TEXT NOT NULL,
  url TEXT NOT NULL, PRIMARY KEY (symbol, period_end, consolidated));
CREATE TABLE IF NOT EXISTS reasons (  -- why the user owns or watches something, in their words
  symbol TEXT PRIMARY KEY REFERENCES instruments(symbol), text TEXT NOT NULL, at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS research_seen (  -- the points on the Research tab, to show what is new the next time
  symbol TEXT NOT NULL REFERENCES instruments(symbol), day TEXT NOT NULL, points TEXT NOT NULL,
  PRIMARY KEY (symbol, day));
CREATE TABLE IF NOT EXISTS leo_tasks (  -- questions Leo looks into again and again; `seen` are the facts already told
  id INTEGER PRIMARY KEY AUTOINCREMENT, question TEXT NOT NULL, symbol TEXT REFERENCES instruments(symbol),
  repeat TEXT NOT NULL, tell TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL,
  last_run TEXT, seen TEXT NOT NULL DEFAULT '[]', mark TEXT);
CREATE TABLE IF NOT EXISTS leo_reports (
  id INTEGER PRIMARY KEY AUTOINCREMENT, task INTEGER, question TEXT NOT NULL, at TEXT NOT NULL,
  report TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS explanations (
  id INTEGER PRIMARY KEY, symbol TEXT NOT NULL, date TEXT NOT NULL, text TEXT NOT NULL,
  strength TEXT NOT NULL, evidence TEXT NOT NULL, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS models (
  version TEXT PRIMARY KEY, horizon INTEGER NOT NULL, algorithm TEXT NOT NULL, trained_at TEXT NOT NULL,
  trained_through TEXT NOT NULL, metrics TEXT NOT NULL, active INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS predictions (
  id INTEGER PRIMARY KEY, symbol TEXT NOT NULL REFERENCES instruments(symbol),
  kind TEXT NOT NULL CHECK (kind IN ('live','backtest')), horizon INTEGER NOT NULL, as_of TEXT NOT NULL,
  base_price REAL NOT NULL, predicted_price REAL NOT NULL, low REAL NOT NULL, high REAL NOT NULL,
  model_version TEXT NOT NULL, created_at TEXT NOT NULL,
  actual_date TEXT, actual_price REAL, checked_at TEXT, UNIQUE (symbol, kind, horizon, as_of));
CREATE TABLE IF NOT EXISTS alerts (
  id INTEGER PRIMARY KEY, symbol TEXT NOT NULL REFERENCES instruments(symbol), condition TEXT NOT NULL,
  value TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, ready INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL, last_triggered TEXT);
CREATE TABLE IF NOT EXISTS notifications (
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, title TEXT NOT NULL, text TEXT NOT NULL, key TEXT UNIQUE,
  created_at TEXT NOT NULL, laptop_at TEXT, telegram_at TEXT);
CREATE TABLE IF NOT EXISTS index_members (symbol TEXT PRIMARY KEY REFERENCES instruments(symbol), top INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS job_runs (
  id INTEGER PRIMARY KEY, job TEXT NOT NULL, status TEXT NOT NULL, started_at TEXT NOT NULL,
  finished_at TEXT, detail TEXT NOT NULL DEFAULT '');
CREATE UNIQUE INDEX IF NOT EXISTS one_running_job ON job_runs(job) WHERE status = 'running';
CREATE INDEX IF NOT EXISTS news_by_time ON news_items(published_at);
-- What prices, news and forecasts are collected for: the chosen Nifty list, everything not in a list (US stocks,
-- crypto, indices, stocks the user added), and anything the user owns, watches or has an alert on.
CREATE VIEW IF NOT EXISTS tracked AS SELECT i.* FROM instruments i LEFT JOIN index_members m USING (symbol)
  WHERE m.top IS NULL OR m.top <= COALESCE((SELECT CAST(value AS INTEGER) FROM settings WHERE key = 'top'), 100)
     OR symbol IN (SELECT symbol FROM transactions) OR symbol IN (SELECT symbol FROM watchlist_items)
     OR symbol IN (SELECT symbol FROM alerts);
"""

# Tables whose changes are counted, so that engine/keep.py knows when a kept result is out of date. The count starts at
# a random number, because a new file in the same place must not look like the old one.
COUNTED = ("instruments", "index_members", "settings", "transactions", "watchlist_items", "alerts", "candles",
           "fundamentals", "actions", "actions_checked", "news_items", "news_links", "events", "announcements",
           "predictions")
SCHEMA += "CREATE TABLE IF NOT EXISTS changes (name TEXT PRIMARY KEY, n INTEGER NOT NULL) WITHOUT ROWID;" + "".join(
    f"INSERT OR IGNORE INTO changes VALUES ('{table}', abs(random() / 2));" + "".join(
        f"CREATE TRIGGER IF NOT EXISTS {table}_{word} AFTER {word} ON {table} "
        # The other settings change all the time and say nothing about which stocks are followed.
        + (f"WHEN {'OLD' if word == 'delete' else 'NEW'}.key = 'top' " if table == "settings" else "") +
        f"BEGIN UPDATE changes SET n = n + 1 WHERE name = '{table}'; END;" for word in ("insert", "update", "delete"))
    for table in COUNTED)

_ready: set[Path] = set()


class NotFound(LookupError):
    """The thing asked for does not exist."""


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def path() -> Path:
    return config.data_dir() / "market_intelligence.db"


def _use_wal(db: sqlite3.Connection) -> None:
    """Let programs read while another writes. SQLite does not wait its turn for this one step, so retry."""
    for attempt in range(100):
        try:
            db.execute("PRAGMA journal_mode = WAL")
            return
        except sqlite3.OperationalError as e:
            if "locked" not in str(e) or attempt == 99:
                raise
            time.sleep(0.1)


def _load_lists(db: sqlite3.Connection) -> None:
    """Every stock the app knows by name. Which of them it follows is the user's choice: see `tracked`."""
    def read(name: str) -> list[dict]:
        with open(config.ROOT / "sources" / name, newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))
    db.executemany("INSERT OR IGNORE INTO instruments VALUES (:symbol,:name,:market,:currency,:sector,:yahoo)",
                   read("universe.csv"))
    nifty = read("nifty500.csv")
    # A share first loaded from Zerodha has only a symbol, so its name and sector are filled in here.
    db.executemany("""INSERT INTO instruments VALUES (:symbol,:name,'IN','INR',:sector,:yahoo)
                      ON CONFLICT (symbol) DO UPDATE
                      SET name = excluded.name, sector = excluded.sector, yahoo = excluded.yahoo
                      WHERE market = 'IN'""", nifty)
    db.execute("DELETE FROM index_members")
    db.executemany("INSERT INTO index_members VALUES (:symbol,:top)", nifty)


def reload_lists() -> None:
    with connect() as db:
        _load_lists(db)


def top() -> int:
    """How many of the largest Indian stocks the user follows: 50, 100 or 500."""
    found = rows("SELECT value FROM settings WHERE key = 'top'")
    return int(found[0]["value"]) if found else DEFAULT_TOP


def set_top(number: int) -> None:
    if number not in TOPS:
        raise ValueError(f"Choose {', '.join(map(str, TOPS))}")
    with connect() as db:
        db.execute("INSERT OR REPLACE INTO settings VALUES ('top', ?)", (str(number),))


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    """Commits if the block succeeds, rolls back if it fails."""
    file = path()
    db = sqlite3.connect(file, timeout=30)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        if file not in _ready:
            _use_wal(db)
            db.executescript(SCHEMA)
            _load_lists(db)
            db.commit()
            _ready.add(file)
        with db:
            yield db
    finally:
        db.close()


def rows(sql: str, args: tuple | dict = ()) -> list[dict]:
    with connect() as db:
        return [dict(r) for r in db.execute(sql, args)]


def instrument(symbol: str) -> dict:
    found = rows("SELECT * FROM instruments WHERE symbol = ?", (symbol.strip().upper(),))
    if not found:
        raise NotFound(f"Unknown symbol {symbol.strip().upper()!r}. Search first, or add it as an instrument.")
    return found[0]


def search(query: str = "", market: str | None = None, limit: int = 50) -> list[dict]:
    q = query.strip().replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_")
    return rows(
        r"""SELECT * FROM instruments
            WHERE (symbol LIKE :like ESCAPE '\' OR name LIKE :like ESCAPE '\')
              AND (:market IS NULL OR market = :market)
            ORDER BY symbol = :exact DESC, symbol LIKE :start ESCAPE '\' DESC, symbol LIMIT :limit""",
        {"like": f"%{q}%", "start": f"{q}%", "exact": query.strip().upper(), "market": market, "limit": limit},
    )


def add_instrument(symbol: str, name: str, market: str, sector: str = "Unknown", yahoo: str = "") -> dict:
    symbol = symbol.strip().upper()
    if market not in ("IN", "US"):
        raise ValueError("New instruments must be in market IN or US")
    if not symbol or not name.strip():
        raise ValueError("Symbol and name are required")
    row = (symbol, name.strip(), market, "INR" if market == "IN" else "USD", sector,
           yahoo.strip() or (f"{symbol}.NS" if market == "IN" else symbol))
    with connect() as db:
        if db.execute("INSERT OR IGNORE INTO instruments VALUES (?,?,?,?,?,?)", row).rowcount == 0:
            raise ValueError(f"{symbol} already exists")
    return instrument(symbol)


def watch(watchlist: str, symbol: str, on: bool = True) -> None:
    symbol = instrument(symbol)["symbol"]
    sql = ("INSERT OR IGNORE INTO watchlist_items VALUES (?,?)" if on
           else "DELETE FROM watchlist_items WHERE watchlist = ? AND symbol = ?")
    with connect() as db:
        db.execute(sql, (watchlist, symbol))


# --- Job log: one run of each job at a time, across the API, the worker and the command line ---

class AlreadyRunning(RuntimeError):
    pass


def start_job(job: str) -> int:
    # Jobs take a few minutes. A run this old was killed before it could report back.
    cutoff = (datetime.now(UTC) - timedelta(minutes=30)).isoformat(timespec="seconds")
    with connect() as db:
        db.execute("UPDATE job_runs SET status='failed', finished_at=?, detail='Stopped before finishing' "
                   "WHERE status='running' AND started_at < ?", (now(), cutoff))
        try:
            return db.execute("INSERT INTO job_runs (job, status, started_at) VALUES (?, 'running', ?)",
                              (job, now())).lastrowid
        except sqlite3.IntegrityError as e:
            raise AlreadyRunning(f"{job} is already running") from e


def finish_job(run_id: int, status: str, detail: str = "") -> None:
    with connect() as db:
        db.execute("UPDATE job_runs SET status=?, finished_at=?, detail=? WHERE id=?",
                   (status, now(), detail[-2000:], run_id))


@contextmanager
def job(name: str, run_id: int | None = None) -> Iterator[list[str]]:
    """Log a job. Lines appended to the yielded list become the run's detail."""
    run_id = run_id or start_job(name)
    notes: list[str] = []
    try:
        yield notes
    except BaseException as e:
        finish_job(run_id, "failed", "\n".join([*notes, f"{type(e).__name__}: {e}"]))
        raise
    finish_job(run_id, "done", "\n".join(notes))
