"""Backups of what the user entered. Prices, news and company numbers are left out, because they can be fetched again.

A backup is one JSON file. It never holds API keys, tokens or anything else from the password store.
"""

import json
import os
import re
import sqlite3
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from engine import config, database, portfolio, sheets

APP, VERSION = "market-intelligence", 1
FOLDER = "backup_folder"
KEEP_DAYS = 14  # after these, one a month is kept
MAX_BYTES = 50_000_000
TABLES = {
    "transactions": ["id", "symbol", "type", "quantity", "price", "date", "account", "source", "note", "fingerprint"],
    "watchlist_items": ["watchlist", "symbol"],
    "alerts": ["id", "symbol", "condition", "value", "active", "ready", "created_at", "last_triggered"],
    "settings": ["key", "value"],
    "fund_holdings": ["id", "name", "isin", "code", "folio", "units", "nav", "nav_date", "source"],
    "fund_entries": ["id", "holding", "date", "kind", "units", "amount"],
    "reasons": ["symbol", "text", "at"],
    "leo_tasks": ["id", "question", "symbol", "repeat", "tell", "active", "created_at"],
}
# Backups from before these existed can still be read.
ADDED_LATER = ("fund_holdings", "fund_entries", "reasons", "leo_tasks")
# The model's past forecasts cannot be made again. They are added to what is there, never replaced.
FORECASTS = ["symbol", "kind", "horizon", "as_of", "base_price", "predicted_price", "low", "high", "model_version",
             "created_at", "actual_date", "actual_price", "checked_at"]
INSTRUMENTS = ["symbol", "name", "market", "currency", "sector", "yahoo"]
# Only choices of the user. Everything else in this table belongs to this computer or is fetched again.
SETTINGS = re.compile(r"top|largest_share|largest_share_told|one_message|fund_statement|share_change:.+")
_NAME = re.compile(r"market-intelligence-(\d{4}-\d{2}-\d{2})\.json")


class BackupError(ValueError):
    pass


def make() -> bytes:
    """Everything the user entered, as it is at one moment."""
    with database.connect() as db:
        db.execute("BEGIN")
        read = lambda table, columns, where="": [  # noqa: E731
            dict(r) for r in db.execute(f"SELECT {','.join(columns)} FROM {table} {where}")]
        tables = {name: read(name, columns) for name, columns in TABLES.items()}
        tables["settings"] = [r for r in tables["settings"] if SETTINGS.fullmatch(r["key"])]
        tables["predictions"] = read("predictions", FORECASTS, "WHERE kind = 'live'")
        used = {r["symbol"] for t in tables.values() for r in t if "symbol" in r}
        tables["instruments"] = [r for r in read("instruments", INSTRUMENTS) if r["symbol"] in used]
    return json.dumps({"app": APP, "version": VERSION, "mode": config.mode(), "made_at": database.now(),
                       "tables": tables}, ensure_ascii=False, indent=1).encode()


def _count(tables: dict) -> dict:
    return {"trades": len(tables["transactions"]), "stocks": len({t["symbol"] for t in tables["transactions"]}),
            "alerts": len(tables["alerts"]), "watched": len(tables["watchlist_items"]),
            "funds": len(tables["fund_holdings"]), "forecasts": len(tables["predictions"])}


def now() -> dict:
    """What a backup made now would hold."""
    return _count(json.loads(make())["tables"])


def read(content: bytes) -> dict:
    """Check a backup without changing anything. Raises BackupError with a readable reason."""
    if len(content) > MAX_BYTES:
        raise BackupError("This file is too large to be a backup")
    try:
        found = json.loads(content)
        if found["app"] != APP:
            raise KeyError
        version, tables, made_at = found["version"], found["tables"], datetime.fromisoformat(found["made_at"])
    except (ValueError, KeyError, TypeError) as e:
        raise BackupError("This is not a backup made by this app, or it is damaged") from e
    if version != VERSION:
        raise BackupError("This backup was made by a newer version of the app. Update the app first")
    if found.get("mode") != config.mode():
        raise BackupError("Demo and real data cannot be mixed: this backup comes from the other one")
    columns = {**TABLES, "predictions": FORECASTS, "instruments": INSTRUMENTS}
    if isinstance(tables, dict):
        tables = {**{name: [] for name in ADDED_LATER}, **tables}
    if not isinstance(tables, dict) or tables.keys() != columns.keys():
        raise BackupError("This backup is damaged: a part is missing")
    for name, wanted in columns.items():
        for row in tables[name] if isinstance(tables[name], list) else [None]:
            if (not isinstance(row, dict) or row.keys() != set(wanted)
                    or any(isinstance(v, dict | list) for v in row.values())):
                raise BackupError(f"This backup is damaged: {name} cannot be read")
    if any(not SETTINGS.fullmatch(str(r["key"])) for r in tables["settings"]):
        raise BackupError("This backup is damaged: it has settings that do not belong in it")
    try:
        for t in tables["transactions"]:
            date.fromisoformat(t["date"])
            if not all(Decimal(t[k]).is_finite() and Decimal(t[k]) >= 0 for k in ("quantity", "price")):
                raise ValueError(t)
        for t in [*tables["fund_holdings"], *tables["fund_entries"]]:
            if not Decimal(t["units"]).is_finite():
                raise ValueError(t)
    except (InvalidOperation, ValueError, TypeError) as e:
        raise BackupError("This backup is damaged: a trade in it cannot be read") from e
    return {"made_at": made_at.isoformat(), "tables": tables, "holds": _count(tables)}


def restore(content: bytes) -> dict:
    """Replace what the user entered with a backup. What is there now is saved first, so this can be undone."""
    found = read(content)
    tables, before = found["tables"], None
    if any(v for k, v in now().items() if k != "forecasts"):
        before = _write(home() / f"before-restore-{datetime.now():%Y-%m-%d-%H%M%S-%f}.json", make())

    def put(name: str, columns: list[str], how: str = "INSERT") -> None:
        db.executemany(f"{how} INTO {name} ({','.join(columns)}) VALUES ({','.join('?' * len(columns))})",
                       [[r[c] for c in columns] for r in tables[name]])
    try:
        with database.connect() as db:
            put("instruments", INSTRUMENTS, "INSERT OR IGNORE")
            db.execute("DELETE FROM fund_entries")  # they point at the funds, so they go first
            for name, columns in TABLES.items():
                if name == "settings":
                    old = [r["key"] for r in db.execute("SELECT key FROM settings") if SETTINGS.fullmatch(r["key"])]
                    db.executemany("DELETE FROM settings WHERE key = ?", [(k,) for k in old])
                else:
                    db.execute(f"DELETE FROM {name}")
                put(name, columns)
            put("predictions", FORECASTS, "INSERT OR IGNORE")
            for symbol, account in {(t["symbol"], t["account"]) for t in tables["transactions"]}:
                portfolio.check(db, symbol, account)
    except (sqlite3.Error, ValueError) as e:
        raise BackupError(f"Nothing was restored, because the backup does not add up: {e}") from e
    return {**found["holds"], "made_at": found["made_at"], "saved_first": str(before) if before else None}


# --- Files on disk ---

def home() -> Path:
    folder = config.data_dir() / "backups"
    folder.mkdir(exist_ok=True)
    return folder


def folder() -> str | None:
    """A second place the user chose, such as a USB drive or a synced folder."""
    found = database.rows("SELECT value FROM settings WHERE key = ?", (FOLDER,))
    return found[0]["value"] if found else None


def set_folder(place: str | None) -> str | None:
    place = (place or "").strip()
    if place:
        chosen = Path(place).expanduser()
        if not chosen.is_absolute():
            raise BackupError("Give the whole path, such as /Users/me/Backups or D:\\Backups")
        if not chosen.is_dir():
            raise BackupError(f"There is no folder {chosen}. Create it first")
        if not os.access(chosen, os.W_OK):
            raise BackupError(f"The app may not write to {chosen}")
        place = str(chosen)
    with database.connect() as db:
        db.execute("DELETE FROM settings WHERE key = ?", (FOLDER,))
        if place:
            db.execute("INSERT INTO settings VALUES (?,?)", (FOLDER, place))
    return place or None


def _write(file: Path, content: bytes) -> Path:
    """Through a temporary file, so that a full disk never leaves half a backup under a good name."""
    part = file.with_suffix(".part")
    try:
        with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "wb") as f:
            f.write(content)
        part.replace(file)
    finally:
        part.unlink(missing_ok=True)
    return file


def saved(place: Path | None = None) -> list[Path]:
    """Daily backups in a folder, newest first."""
    return sorted((f for f in (place or home()).iterdir() if _NAME.fullmatch(f.name)), reverse=True)


def _tidy(place: Path) -> None:
    """Keep the newest ones, and the first of each month."""
    files = saved(place)
    first = {f.name[:-8]: f for f in files}  # sorted newest first, so the oldest of a month stays
    for file in files[KEEP_DAYS:]:
        if file not in first.values():
            file.unlink()


def save() -> list[str]:
    """Write today's backup. Returns one line for each place it could not be written to."""
    content = make()
    if not any(v for k, v in _count(json.loads(content)["tables"]).items() if k != "forecasts"):
        return []  # a new, empty app must not push out good backups
    problems, name = [], f"{APP}-{date.today()}.json"
    for place in filter(None, [home(), folder()]):
        try:
            _write(Path(place) / name, content)
            _tidy(Path(place))
        except OSError as e:
            problems.append(f"Could not save a backup in {place}: {e.strerror or e}")
    return problems


def trades_excel() -> bytes:
    """Every trade and holding. The first sheet can be imported again on the Portfolio tab."""
    number = lambda v: float(Decimal(v))  # noqa: E731
    trades = [[t["symbol"], t["type"], number(t["quantity"]), number(t["price"]), t["date"], t["note"], t["account"]]
              for t in portfolio.transactions()]
    held = [[h["symbol"], h["name"], h["currency"], number(h["quantity"]), number(h["average_price"]), h["cost"],
             h["value"], h["paper_profit"], h["booked_profit"]]
            for h in portfolio.summary()["holdings"] if h["quantity"]]
    return sheets.book({
        "Trades": ([["Symbol", "Type", "Quantity", "Price", "Date", "Note", "Account"], *trades],
                   [16, 10, 12, 14, 12, 40, 16]),
        "Holdings": ([["Symbol", "Name", "Currency", "Quantity", "Average price", "Cost", "Value", "Paper profit",
                       "Booked profit"], *held], [16, 34, 10, 12, 14, 14, 14, 14, 14])})
