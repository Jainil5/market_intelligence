"""Highest prices on 31 January 2018, from the price file BSE publishes for each trading day.

Tax rules need the real price of that day. Yahoo restates old prices when a company is broken up: for Reliance it was
9% lower than BSE when checked.
"""

import csv
import io
import zipfile

from sources.base import SourceError, get

URL = "https://www.bseindia.com/download/BhavCopy/Equity/EQ_ISINCODE_310118.zip"
MAX_BYTES = 20_000_000


def highs_2018() -> dict[str, str]:
    """First nine letters of the ISIN, which stay the same after a split: highest price in rupees."""
    content = get(URL, timeout=30).content
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as pack:
            file = pack.infolist()[0]
            if file.file_size > MAX_BYTES:
                raise SourceError("BSE sent too much data")
            rows = list(csv.DictReader(io.StringIO(pack.read(file).decode("latin-1"))))
        # Codes from 600000 are special trading windows for large deals, not the normal market.
        found = {r["ISIN_CODE"].strip()[:9]: r["HIGH"].strip() for r in rows
                 if r["SC_TYPE"].strip() == "Q" and int(r["SC_CODE"]) < 600000 and float(r["HIGH"]) > 0}
    except (zipfile.BadZipFile, LookupError, ValueError) as e:
        raise SourceError("BSE sent its 2018 prices in a new format") from e
    if len(found) < 1000:
        raise SourceError("BSE sent too few prices for 2018")
    return found
