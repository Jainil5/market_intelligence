"""Import trades from a CSV or Excel file. Nothing is saved unless every row is good."""

import hashlib
import io
import re
from collections import Counter
from datetime import datetime
from decimal import Decimal

import pandas as pd

from engine import database, portfolio

COLUMNS = {
    "symbol": ["symbol", "ticker", "instrument", "tradingsymbol", "stock"],
    "type": ["type", "trade type", "side", "action", "transaction type"],
    "quantity": ["quantity", "qty", "units", "shares"],
    "price": ["price", "buy price", "average price", "avg cost", "avg price", "average cost"],
    "date": ["date", "trade date", "buy date", "purchase date"],
    "note": ["note", "notes", "why i bought this"],
    "trade_id": ["trade id", "tradeid"],
}
MAX_ROWS = 20_000


class ImportProblem(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors[:5]))
        self.errors = errors


def _read(content: bytes, filename: str) -> pd.DataFrame:
    try:
        if filename.lower().endswith((".xlsx", ".xlsm")):
            table = pd.read_excel(io.BytesIO(content), dtype=str)
        else:
            table = pd.read_csv(io.BytesIO(content), dtype=str, encoding="utf-8-sig", skipinitialspace=True)
    except Exception as e:  # the readers raise many different errors for a bad file
        raise ImportProblem([f"Could not read the file: {e}"]) from e
    if {"isin", "trade_id"} <= set(table.columns):
        raise ImportProblem(["This is a Zerodha tradebook. Import it as a tradebook, so that splits and shares "
                             "already loaded from Zerodha are handled."])
    heads = {re.sub(r"[\s_.]+", " ", str(c)).strip().lower(): c for c in table.columns}
    picked = {ours: heads[name] for ours, names in COLUMNS.items() for name in names[::-1] if name in heads}
    if lacking := [c for c in ("symbol", "quantity", "price", "date") if c not in picked]:
        raise ImportProblem([f"Missing column(s): {', '.join(lacking)}. Found: {', '.join(map(str, table.columns))}"])
    table = pd.DataFrame({ours: table[theirs] for ours, theirs in picked.items()}).dropna(how="all").fillna("")
    if len(table) > MAX_ROWS:
        raise ImportProblem([f"Too many rows ({len(table)}). The limit is {MAX_ROWS}."])
    return table


def _date(value: str) -> str:
    """2024-03-05, 05-03-2024 or 05/03/2024. Slashes and dashes are read the Indian way: day first."""
    value = value.strip().split("T")[0].split(" 00:00:00")[0]
    for layout in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d-%b-%Y", "%d %b %Y"):
        try:
            return datetime.strptime(value, layout).date().isoformat()
        except ValueError:
            continue
    raise ValueError(f"Cannot read the date {value!r}. Use YYYY-MM-DD.")


def _symbol(value: str) -> str:
    return re.sub(r"(-EQ|\.NS|\.BO)$", "", value.strip().upper())


def load(content: bytes, filename: str, account: str = "Main", dry_run: bool = False) -> dict:
    """Import a file. Rows from an earlier import of the same trades are skipped, not doubled."""
    account = account.strip() or "Main"
    errors, added, skipped = [], 0, 0
    seen: Counter = Counter()
    touched = set()
    table = _read(content, filename)

    class _Undo(Exception):
        pass

    try:
        with database.connect() as db:
            for line, row in enumerate(table.to_dict("records"), start=2):
                try:
                    kind = row.get("type", "").strip().lower() or "buy"
                    kind = {"b": "buy", "s": "sell"}.get(kind, kind)
                    symbol, day = _symbol(row["symbol"]), _date(row["date"])
                    amounts = [portfolio._number(row[k] or 0, k.title(), False) for k in ("quantity", "price")]
                    if kind == "buy" and not amounts[1]:
                        raise ValueError("Price is missing")
                    # The same trade twice in one file is real; the same file twice is not.
                    same = (account, symbol, kind, day, *(f"{Decimal(a).normalize():f}" for a in amounts),
                            row.get("trade_id", ""))
                    seen[same] += 1
                    fingerprint = hashlib.sha256(repr((same, seen[same])).encode()).hexdigest()
                    if db.execute("SELECT 1 FROM transactions WHERE fingerprint = ?", (fingerprint,)).fetchone():
                        skipped += 1
                        continue
                    portfolio.insert(db, symbol=symbol, type=kind, quantity=amounts[0], price=amounts[1], date=day,
                                     account=account, source="import", note=row.get("note", ""),
                                     fingerprint=fingerprint)
                    touched.add(symbol)
                    added += 1
                except ValueError as e:
                    errors.append(f"Row {line}: {e}")
            if not errors:
                for symbol in sorted(touched):
                    try:
                        portfolio.check(db, symbol, account)
                    except ValueError as e:
                        errors.append(str(e))
            if errors or dry_run:
                raise _Undo  # rolls back every insert
    except _Undo:
        pass
    if errors:
        raise ImportProblem(errors)
    return {"added": added, "skipped_duplicates": skipped, "dry_run": dry_run}
