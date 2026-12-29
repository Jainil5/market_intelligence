"""The Nifty 50, 100 and 500 lists, from NSE Indices' own files. No key needed.

The result is kept in the repo (nifty500.csv), so the app does not need this site to start. NSE changes the lists
about twice a year. Update the file with: mi lists
"""

import csv
import io
import re

from engine import config, database
from sources.base import SourceError, get

ADDRESS = "https://www.niftyindices.com/IndexConstituent/ind_nifty{}list.csv"
YAHOO = {"BAGMANE": "BAGMANE.BO"}  # where Yahoo does not use the NSE symbol
FILE = config.ROOT / "sources" / "nifty500.csv"


def parse(body: str, size: int) -> dict[str, dict]:
    """{symbol: row}. A list that is not complete is refused, so a bad download never replaces a good list."""
    rows = {}
    try:
        for r in csv.DictReader(io.StringIO(body)):
            symbol = r["Symbol"].strip().upper()
            name, sector = r["Company Name"].strip(), r["Industry"].strip()
            if symbol.startswith("DUMMY"):  # a stand-in while a company is being split
                continue
            isin = r["ISIN Code"].strip().upper()  # finds a share again after its symbol changes
            if not re.fullmatch(r"[A-Z0-9&-]{1,20}", symbol) or not name or not sector:
                raise ValueError(symbol)
            rows[symbol] = {"symbol": symbol, "name": name, "sector": sector, "isin": isin}
    except (KeyError, AttributeError, ValueError, csv.Error) as e:
        raise SourceError("NSE sent its stock list in a new format") from e
    if abs(len(rows) - size) > 5:
        raise SourceError(f"NSE's list of {size} has {len(rows)} stocks")
    return rows


def update() -> dict[str, list[str]]:
    """Download the lists and rewrite the file. Returns the symbols that joined and left."""
    lists = {n: parse(get(ADDRESS.format(n)).content.decode("utf-8-sig", "replace"), n) for n in database.TOPS}
    if not lists[50].keys() <= lists[100].keys() <= lists[500].keys():
        raise SourceError("NSE's lists do not agree with each other. Try again later.")
    before = {r["symbol"] for r in csv.DictReader(FILE.open(encoding="utf-8"))} if FILE.exists() else set()
    with FILE.open("w", encoding="utf-8", newline="") as f:
        out = csv.DictWriter(f, ["symbol", "name", "sector", "top", "yahoo", "isin"], lineterminator="\n")
        out.writeheader()
        for symbol, row in sorted(lists[500].items()):
            out.writerow({**row, "top": min(n for n in database.TOPS if symbol in lists[n]),
                          "yahoo": YAHOO.get(symbol, f"{symbol}.NS")})
    database.reload_lists()
    return {"joined": sorted(lists[500].keys() - before), "left": sorted(before - lists[500].keys())}
