"""Mutual funds: which ones exist, what they cost on certain days, and which ones the user owns.

A fund comes in a regular plan, which pays a distributor every year out of the fund, and a direct plan, which does
not. Both hold the same investments, so the direct plan's price grows a little faster. That difference is the cost.
"""

import json
import logging
import re
import sqlite3
import time
from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path

from engine import config, database
from sources import amfi
from sources.base import SourceError

log = logging.getLogger(__name__)
DIRECT_BEGAN = date(2013, 1, 1)  # direct plans did not exist before
FULL_LIST = 4000  # funds with a price on a normal working day; far fewer means a holiday
STATEMENT = "fund_statement"
_last_try: dict[str, float] = {}
# One name for each kind of fund. AMFI uses the names from before and after the 2026 change side by side.
_KINDS = [(r"etf|exchange traded", "ETF"), (r"overseas", "Fund of funds, overseas"),
          (r"fof|fund of funds", "Fund of funds"), (r"index", "Index"), (r"elss", "ELSS"),
          (r"income.*sectoral", "Debt, one sector"), (r"sectoral|thematic", "Sector or theme"),
          (r"balanced advantage", "Balanced advantage"), (r"retirement", "Retirement"), (r"child", "Children"),
          (r"life cycle", "Life cycle"), (r"float", "Floating rate")]


# --- Names ---

def kind_of(category: str) -> str:
    """'Equity Schemes - Large Cap Fund' and 'Equity Scheme - Large Cap Fund' are both 'Large Cap'."""
    for pattern, name in _KINDS:
        if re.search(pattern, category, re.I):
            return name
    own = category.split(" - ", 1)[-1]
    own = re.sub(r"\s+Fund$", "", own).replace("Duration", "Term").strip()
    return {"Dynamic Bond": "Dynamic Term", "Banking and PSU": "Banking and PSU Debt"}.get(own, own)


def is_direct(name: str) -> bool:
    return bool(re.search(r"\bdirect\b", name, re.I))


def _same(name: str) -> str:
    name = re.sub(r"\((?:formerly|erstwhile|earlier|previously)[^)]*\)?", " ", name, flags=re.I)
    return " ".join(re.findall(r"[a-z0-9]+", name.lower().replace("&", " and ")))


# --- The list of funds and their prices ---

def _pairs(found: list[amfi.Fund]) -> dict[str, tuple[str | None, str | None]]:
    """{code: (code of the regular growth plan, code of the direct growth plan)}, only where the match is certain."""
    groups: dict[tuple, list[amfi.Fund]] = defaultdict(list)
    for f in found:
        groups[(f.house, _same(f.name))].append(f)
    pairs = {}
    for group in groups.values():
        growth = [f for f in group if re.search(r"growth|cumulative", f.option, re.I)]
        regular, direct = ([f.code for f in growth if f.plan.lower().startswith(p)] for p in ("regular", "direct"))
        # A fund can have an old plan under the same name. When it is not clear which is meant, nothing is guessed.
        one = lambda codes: codes[0] if len(codes) == 1 else None  # noqa: E731
        for f in group:
            pairs[f.code] = (f.code if f.code in regular else one(regular), f.code if f.code in direct else one(direct))
    return pairs


def save_list(found: list[amfi.Fund]) -> None:
    pairs = _pairs(found)
    with database.connect() as db:
        db.executemany(
            "INSERT OR REPLACE INTO funds VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            [(f.code, ", ".join(filter(None, [f.name, f.plan.removesuffix(" Plan"), f.option.removesuffix(" Option")])),
              *(*f.isins, "", "")[:2], f.house, kind_of(f.category), f.plan.removesuffix(" Plan").lower(), str(f.nav),
              f.date, *pairs[f.code]) for f in found])
        db.execute("INSERT OR REPLACE INTO settings VALUES ('funds_at',?)", (database.now(),))


def _wanted_days(since: str | None, today: date) -> list[date]:
    """The ends of June and December, from the first purchase on, and always the last five years.

    The gap between two plans grows slowly and evenly, so two prices a year are enough to know it on any day.
    """
    first = max(min(date.fromisoformat(since) if since else today, today - timedelta(days=5 * 365 + 190)),
                DIRECT_BEGAN + timedelta(days=30))
    return [d for y in range(first.year - 1, today.year + 1) for d in (date(y, 6, 30), date(y, 12, 31))
            if first - timedelta(days=184) <= d < today - timedelta(days=5) and d >= DIRECT_BEGAN]


def refresh(tell=lambda words: None) -> list[str]:
    """Bring the fund list up to date, once a day, and fetch old prices that are missing. Returns what went wrong."""
    if config.is_demo():
        return []
    problems, today = [], date.today()
    saved = database.rows("SELECT value FROM settings WHERE key = 'funds_at'")
    old = not saved or datetime.now(UTC) - datetime.fromisoformat(saved[0]["value"]) > timedelta(hours=12)
    if old and time.monotonic() - _last_try.get("list", float("-inf")) > 600:
        _last_try["list"] = time.monotonic()
        try:
            tell("Reading today's fund prices…")
            save_list(amfi.latest())
        except SourceError as e:
            problems.append(f"Fund prices could not be updated: {e}")
    if not database.rows("SELECT 1 FROM funds LIMIT 1"):
        return problems
    have = {r["day"] for r in database.rows("SELECT DISTINCT day FROM fund_navs")}
    first = database.rows("SELECT MIN(date) AS day FROM fund_entries WHERE date != ''")[0]["day"]
    missing = [d for d in _wanted_days(first, today) if d.isoformat() not in have]
    for n, day in enumerate(reversed(missing)):
        if time.monotonic() - _last_try.get(day.isoformat(), float("-inf")) < 600:
            continue
        _last_try[day.isoformat()] = time.monotonic()
        tell(f"Reading old fund prices, {n + 1} of {len(missing)}…")
        try:
            for back in range(8):
                if (day - timedelta(days=back)).weekday() > 4:
                    continue
                navs = amfi.on(day - timedelta(days=back))
                if len(navs) >= FULL_LIST:
                    break
            else:
                raise SourceError(f"no full price list near {day}")
        except SourceError as e:
            problems.append(f"Prices from {day} could not be read: {e}")
            if "could not be reached" in str(e):
                break
            continue
        with database.connect() as db:
            db.executemany("INSERT OR REPLACE INTO fund_navs VALUES (?,?,?)",
                           [(code, day.isoformat(), str(nav)) for code, nav in navs.items()])
    return problems


def search(words: str, limit: int = 30) -> list[dict]:
    parts = [p.replace("\\", "").replace("%", "").replace("_", "") for p in words.split()][:8]
    if not parts:
        return []
    return database.rows(f"SELECT code, name, house, kind, nav, date FROM funds "
                         f"WHERE {' AND '.join('name LIKE ?' for _ in parts)} ORDER BY LENGTH(name), name LIMIT ?",
                         (*(f"%{p}%" for p in parts), limit))


# --- How a fund is taxed ---

@lru_cache(maxsize=2000)
def _known(isin: str) -> tuple[str, Decimal | None]:
    """(EQUITY or DEBT, price on 31 January 2018) from the list that comes with the statement reader. Offline."""
    import casparser_isin
    file = Path(casparser_isin.__file__).with_name("isin.db")
    db = sqlite3.connect(f"{file.as_uri()}?mode=ro", uri=True)
    try:
        kind = db.execute("SELECT type FROM scheme WHERE isin = ?", (isin,)).fetchone()
        nav = db.execute("SELECT nav FROM nav20180131 WHERE isin = ?", (isin,)).fetchone()
        return (kind or ("",))[0] or "", Decimal(nav[0]) if nav else None
    except (sqlite3.Error, InvalidOperation) as e:
        log.warning("The fund type list could not be read: %s", e)
        return "", None
    finally:
        db.close()


def taxed_like_shares(isin: str, kind: str) -> bool | None:
    """True for funds that hold mostly Indian shares. None when it is not known."""
    known = _known(isin)[0] if isin else ""
    if known in ("EQUITY", "DEBT"):
        return known == "EQUITY"
    shares = r" cap\b|elss|arbitrage|aggressive hybrid|equity savings|focused|value|contra|dividend yield"
    return True if re.search(shares, kind, re.I) else None


def nav_2018(isin: str) -> Decimal | None:
    return _known(isin)[1] if isin else None


# --- What the user owns ---

def find(isin: str = "", code: str = "") -> dict | None:
    found = (database.rows("SELECT * FROM funds WHERE isin = ? OR isin2 = ?", (isin, isin)) if isin else []) or (
        database.rows("SELECT * FROM funds WHERE code = ?", (code,)) if code else [])
    return found[0] if found else None


def holdings() -> list[dict]:
    """Every fund the user told the app about, with its entries, oldest first. Sold ones have 0 units."""
    entries: dict[int, list[dict]] = defaultdict(list)
    for e in database.rows("SELECT * FROM fund_entries ORDER BY date, id"):
        entries[e["holding"]].append(
            {**e, "units": Decimal(e["units"]), "amount": Decimal(e["amount"]) if e["amount"] else None})
    return [{**h, "units": Decimal(h["units"]), "nav": Decimal(h["nav"]) if h["nav"] else None,
             "entries": entries[h["id"]]} for h in database.rows("SELECT * FROM fund_holdings ORDER BY name, id")]


def _put(db, h: dict) -> None:
    row = db.execute("INSERT INTO fund_holdings (name,isin,code,folio,units,nav,nav_date,source) "
                     "VALUES (?,?,?,?,?,?,?,?)", (h["name"], h["isin"], h["code"], h["folio"], str(h["units"]),
                      str(h["nav"]) if h["nav"] else "", h["nav_date"], h["source"])).lastrowid
    db.executemany("INSERT INTO fund_entries (holding,date,kind,units,amount) VALUES (?,?,?,?,?)",
                   [(row, e["date"], e["kind"], str(e["units"]), str(e["amount"]) if e["amount"] is not None else "")
                    for e in h["entries"]])


def save_statement(found: dict) -> None:
    """The newest statement takes the place of everything from an older one. Funds added by hand stay."""
    with database.connect() as db:
        db.execute("DELETE FROM fund_entries WHERE holding IN (SELECT id FROM fund_holdings WHERE source != 'hand')")
        db.execute("DELETE FROM fund_holdings WHERE source != 'hand'")
        for h in found["holdings"]:
            _put(db, h)
        db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)",
                   (STATEMENT, json.dumps({k: found[k] for k in ("from", "to", "kind")})))


def statement() -> dict | None:
    found = database.rows("SELECT value FROM settings WHERE key = ?", (STATEMENT,))
    return json.loads(found[0]["value"]) if found else None


def add(code: str, units, bought: str = "") -> None:
    """One fund by hand. Without a buy date only the yearly cost can be worked out."""
    fund = find(code=code)
    if not fund:
        raise database.NotFound(f"No fund with the code {code}")
    try:
        units = Decimal(str(units))
        day = date.fromisoformat(bought).isoformat() if bought else ""
    except (InvalidOperation, ValueError) as e:
        raise ValueError("Give the units as a number and the date as 2024-03-05") from e
    if not units.is_finite() or units <= 0:
        raise ValueError("Units must be more than 0")
    if day > date.today().isoformat():
        raise ValueError("The buy date is in the future")
    with database.connect() as db:
        _put(db, {"name": fund["name"], "isin": fund["isin"], "code": code, "folio": "", "units": units, "nav": "",
                  "nav_date": "", "source": "hand",
                  "entries": [{"date": day, "kind": "purchase" if day else "opening", "units": units, "amount": None}]})


def remove(number: int | None = None) -> None:
    """One fund, or all of them and the statement they came from."""
    where, args = ("WHERE id = ?", (number,)) if number is not None else ("", ())
    with database.connect() as db:
        db.execute(f"DELETE FROM fund_entries WHERE holding IN (SELECT id FROM fund_holdings {where})", args)
        if not db.execute(f"DELETE FROM fund_holdings {where}", args).rowcount and number is not None:
            raise database.NotFound(f"No fund with the number {number}")
        if number is None:
            db.execute("DELETE FROM settings WHERE key = ?", (STATEMENT,))
