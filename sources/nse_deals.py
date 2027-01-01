"""NSE's lists of large trades: bulk deals (over 0.5% of a company in a day) and block deals, with who traded."""

import csv
import io
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation

from sources.base import SourceError, get

NAME = "NSE large deals"
PAGE = "https://www.nseindia.com/report-detail/display-bulk-and-block-deals"
URLS = {"bulk": "https://nsearchives.nseindia.com/content/equities/bulk.csv",
        "block": "https://nsearchives.nseindia.com/content/equities/block.csv"}


@dataclass(frozen=True)
class Deal:
    symbol: str
    date: str
    who: str
    side: str  # buy or sell
    quantity: Decimal
    price: Decimal


def parse(text: str) -> list[Deal]:
    rows = csv.DictReader(io.StringIO(text))
    if not {"Date", "Symbol", "Client Name", "Buy/Sell", "Quantity Traded"} <= {(n or "").strip() for n in
                                                                              rows.fieldnames or []}:
        raise SourceError(f"{NAME} came in a new format")
    found = []
    for row in rows:
        r = {(k or "").strip(): v.strip() for k, v in row.items() if isinstance(v, str)}
        price = next((v for k, v in r.items() if k.startswith("Trade Price")), "")
        try:
            found.append(Deal(r["Symbol"], datetime.strptime(r["Date"], "%d-%b-%Y").date().isoformat(),
                              " ".join(r["Client Name"].split()), r["Buy/Sell"].lower(),
                              Decimal(r["Quantity Traded"].replace(",", "")), Decimal(price.replace(",", ""))))
        except (KeyError, ValueError, InvalidOperation):
            continue  # on a day without deals there is one row that says so
    return [d for d in found if d.side in ("buy", "sell")]


def latest() -> list[Deal]:
    """The newest trading day only: NSE replaces the files every evening."""
    return [d for url in URLS.values() for d in parse(get(url).text)]
