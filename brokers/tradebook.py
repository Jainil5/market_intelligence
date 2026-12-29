"""Import the tradebook from Zerodha Console: every trade with its date, which the holdings sync does not have.

The file lists trades only. Bonus shares and splits are added from Yahoo's list, and each stock is checked against the
holdings loaded from Zerodha. A stock that does not add up is left out and explained, never half imported.
"""

import csv
import io
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import ROUND_FLOOR, Decimal
from fractions import Fraction

import pandas as pd

from brokers.csv_import import MAX_ROWS, ImportProblem, _date
from brokers.zerodha import _SERIES
from engine import config, database, portfolio
from engine.portfolio import ZERO
from sources import nse, yahoo
from sources.base import SourceError

ACCOUNT = "Zerodha"
SOURCE = "tradebook"
NEEDED = ("symbol", "isin", "trade_date", "segment", "trade_type", "quantity", "price", "trade_id")


def _rows(content: bytes, name: str) -> list[dict]:
    """The table in a CSV or Excel tradebook. Excel files have a few lines about the account above it."""
    try:
        if name.lower().endswith(".xlsx"):
            table = pd.read_excel(io.BytesIO(content), header=None, dtype=str).fillna("").values.tolist()
        else:
            table = list(csv.reader(io.StringIO(content.decode("utf-8-sig"))))
    except Exception as e:  # the readers raise many different errors for a bad file
        raise ImportProblem([f"{name}: could not read the file"]) from e
    for at, line in enumerate(table):
        heads = [re.sub(r"[\s_]+", "_", str(c).strip().lower()) for c in line]
        if set(NEEDED) <= set(heads):
            return [dict(zip(heads, map(str, row), strict=False)) for row in table[at + 1:] if any(map(str.strip, row))]
    raise ImportProblem([f"{name}: this is not a Zerodha tradebook. It needs the columns {', '.join(NEEDED)}."])


def is_tradebook(content: bytes, name: str) -> bool:
    try:
        _rows(content, name)
    except ImportProblem:
        return False
    return True


def _company(isin: str) -> str:
    """The part of an ISIN that stays the same when a share is split or renamed."""
    return isin[:9] if isin.startswith("INE") else isin


def _read(files: list[tuple[bytes, str]]) -> tuple[list[dict], int]:
    trades, errors, skipped = {}, [], 0
    for content, name in files:
        for line, row in enumerate(_rows(content, name), start=1):
            try:
                if row["segment"].strip().upper() != "EQ":  # futures, options, currency, commodities
                    skipped += 1
                    continue
                kind, day = row["trade_type"].strip().lower(), _date(row["trade_date"])
                number, isin = row["trade_id"].strip(), row["isin"].strip().upper()
                if kind not in ("buy", "sell") or not number:
                    raise ValueError("needs a trade type of buy or sell, and a trade ID")
                if day > date.today().isoformat():
                    raise ValueError(f"the date {day} is in the future")
                symbol = _SERIES.sub("", row["symbol"].strip().upper())
                key = ":".join((SOURCE, row.get("exchange", "").strip().upper(), day, number, symbol, kind))
                trades[key] = {
                    "fingerprint": key, "symbol": symbol, "isin": _company(isin), "type": kind, "date": day,
                    "quantity": portfolio._number(row["quantity"], "Quantity"),
                    "price": portfolio._number(row["price"], "Price"), "exchange": row.get("exchange", "").upper(),
                    "time": row.get("order_execution_time", "")}
            except ValueError as e:
                errors.append(f"{name}, trade {line}: {e}")
    if errors:
        raise ImportProblem(errors)
    if len(trades) > MAX_ROWS:
        raise ImportProblem([f"Too many trades ({len(trades)}). The limit is {MAX_ROWS}."])
    return list(trades.values()), skipped


def _use_current_names(trades: list[dict]) -> None:
    """A company that changed its symbol, such as Zomato to Eternal, is one company."""
    with nse.FILE.open(encoding="utf-8") as f:
        names = {_company(r["isin"]): r["symbol"] for r in csv.DictReader(f) if r.get("isin")}
    newest = {t["isin"]: t["symbol"] for t in sorted(trades, key=lambda t: (t["date"], t["time"]))}
    for t in trades:
        if t["isin"]:
            t["symbol"] = names.get(t["isin"], newest[t["isin"]])


def _splits(symbols: dict[str, tuple[str, str]]) -> dict[str, list | None]:
    """Splits and bonus issues since the first trade of each stock. None where Yahoo could not say."""
    if config.is_demo():
        return dict.fromkeys(symbols, [])

    def ask(entry) -> tuple[str, list | None]:
        symbol, (address, first) = entry
        try:
            found = yahoo.splits(address, (date.today() - date.fromisoformat(first)).days + 5)
        except SourceError:
            return symbol, None
        clean = []
        for day, ratio in found:
            exact = Fraction(ratio).limit_denominator(10)
            # Yahoo also lists odd ratios such as 1.0493 when a company is broken up. Those do not add shares.
            if ratio > 0 and abs(float(exact) - ratio) < 1e-4 and exact != 1 and day >= first:
                clean.append((day, exact))
        return symbol, sorted(clean)
    with ThreadPoolExecutor(3) as pool:
        return dict(pool.map(ask, symbols.items()))


def _with_splits(trades: list[dict], splits: list[tuple[str, Fraction]]) -> tuple[list[dict], list[str]]:
    """Trades in order, with a split or bonus entry for the shares held on each of those days."""
    done, words, waiting = [], [], list(splits)
    symbol = trades[0]["symbol"]

    def held() -> Decimal:
        return sum((lot.quantity for lot in portfolio.replay(done)[0]), ZERO)

    def apply(until: str) -> None:
        while waiting and waiting[0][0] <= until:
            day, ratio = waiting.pop(0)
            if not (have := held()):
                continue
            entry = {"symbol": symbol, "date": day, "price": ZERO, "fingerprint": f"{SOURCE}:split:{symbol}:{day}"}
            if ratio.denominator == 1:
                entry |= {"type": "split", "quantity": Decimal(ratio.numerator)}
            elif ratio > 1:  # a bonus such as 1 for 2. Part shares are paid in cash.
                extra = have * (ratio.numerator - ratio.denominator) / ratio.denominator
                extra = extra.to_integral_value(ROUND_FLOOR)
                if not extra:
                    continue
                entry |= {"type": "bonus", "quantity": extra}
            else:
                entry |= {"type": "split", "quantity": Decimal(ratio.numerator) / ratio.denominator}
            done.append({**entry, "id": len(done)})
            words.append(f"{day}: {ratio.numerator} for {ratio.denominator}")
    for t in sorted(trades, key=lambda t: (t["date"], t["type"] != "buy", t.get("time", ""))):
        apply(t["date"])
        done.append({**t, "id": len(done)})
    apply(date.today().isoformat())
    return done, words


def plan(files: list[tuple[bytes, str]]) -> dict:
    """What importing these files would do. Saves nothing."""
    fresh, skipped = _read(files)
    if not fresh:
        raise ImportProblem(["There are no share trades in this file."])
    _use_current_names(fresh)
    saved = database.rows("SELECT * FROM transactions WHERE account = ? ORDER BY date, id", (ACCOUNT,))
    known = {r["symbol"]: r for r in database.rows("SELECT * FROM instruments")}
    synced = {r["symbol"]: Decimal(r["quantity"]) for r in saved if r["source"] == "zerodha"}
    before = {r["fingerprint"] for r in saved if r["source"] == SOURCE}
    imported = {r["symbol"] for r in saved if r["source"] == SOURCE}
    groups: dict[str, dict[str, dict]] = {}
    for r in saved:  # earlier imports, and anything the user typed into this account
        if r["source"] != "zerodha" and not (r["fingerprint"] or "").startswith(f"{SOURCE}:split:"):
            groups.setdefault(r["symbol"], {})[r["fingerprint"] or f"typed:{r['id']}"] = {
                **r, "quantity": Decimal(r["quantity"]), "price": Decimal(r["price"])}
    for t in fresh:
        groups.setdefault(t["symbol"], {})[t["fingerprint"]] = t
    wanted = {t["symbol"]: t for t in fresh}
    address = {s: known[s]["yahoo"] if s in known else f"{s}.{'BO' if t['exchange'] == 'BSE' else 'NS'}"
               for s, t in wanted.items()}
    splits = _splits({s: (address[s], min(t["date"] for t in groups[s].values())) for s in wanted})

    stocks, left_out = [], []
    for symbol in sorted(wanted):
        trades = list(groups[symbol].values())
        if symbol in known and known[symbol]["market"] != "IN":
            left_out.append({"symbol": symbol, "reason": "That symbol is already used for something else here."})
            continue
        found, problem = None, ""
        typed = [date.fromisoformat(t["date"]) for t in trades if t["type"] in ("split", "bonus")]
        if splits[symbol] and typed:  # the user already entered it
            splits[symbol] = [s for s in splits[symbol]
                              if all(abs((date.fromisoformat(s[0]) - day).days) > 7 for day in typed)]
        for tried in ([splits[symbol]] if splits[symbol] else []) + [[]]:
            try:
                history, words = _with_splits(trades, tried)
                held = sum((lot.quantity for lot in portfolio.replay(history)[0]), ZERO)
            except ValueError:
                problem = problem or "It shows more sold than bought. Add the files for earlier years."
                continue
            if symbol in synced:
                good = held == synced[symbol]
                problem = problem or (f"Your trades add up to {held.normalize():f} shares, but Zerodha says "
                                      f"{synced[symbol].normalize():f}.")
            elif synced and held and symbol not in imported:
                good, problem = False, problem or ("Your trades say you hold it, but the holdings loaded from Zerodha "
                                                   "do not list it. Load from Zerodha again first.")
            else:
                # With nothing to check against, only trust the count if we know about splits.
                good = tried == splits[symbol] or not held
                problem = problem or "Splits and bonus shares could not be looked up. Try again later."
            if good:
                found = {"symbol": symbol, "yahoo": address[symbol], "history": history, "held": held,
                         "splits": words, "trades": len(trades), "replaces": symbol in synced,
                         "new": sum(t["symbol"] == symbol and t["fingerprint"] not in before for t in fresh)}
                break
        if found:
            stocks.append(found)
        else:
            left_out.append({"symbol": symbol, "reason": problem})
    return {"stocks": stocks, "left_out": left_out, "skipped": skipped}


def save(found: dict) -> dict[str, int]:
    """Save a plan. Trades take the place of the undated holding that came from the Zerodha sync."""
    listed = {r["symbol"] for r in database.rows("SELECT symbol FROM instruments")}
    for s in found["stocks"]:
        if s["symbol"] not in listed:
            database.add_instrument(s["symbol"], s["symbol"], "IN", yahoo=s["yahoo"])
    with database.connect() as db:
        for s in found["stocks"]:
            db.execute("DELETE FROM transactions WHERE symbol = ? AND account = ? AND source IN ('zerodha', ?)",
                       (s["symbol"], ACCOUNT, SOURCE))
            for t in s["history"]:
                if t.get("source", SOURCE) == SOURCE:
                    portfolio.insert(db, symbol=s["symbol"], type=t["type"], quantity=t["quantity"], price=t["price"],
                                     date=t["date"], account=ACCOUNT, source=SOURCE, fingerprint=t["fingerprint"])
            portfolio.check(db, s["symbol"], ACCOUNT)
    return {"stocks": len(found["stocks"]), "new": sum(s["new"] for s in found["stocks"])}
