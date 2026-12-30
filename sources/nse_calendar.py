"""Upcoming board meetings and dividends, bonuses and splits, from the bundle NSE publishes after each trading day.

The bundle lists the board meetings companies gave notice of that day, and every share event that is coming up.
"""

import csv
import io
import re
import zipfile
from dataclasses import dataclass
from datetime import date, datetime

import httpx

from sources.base import SourceError, get

NAME = "NSE"
URL = "https://nsearchives.nseindia.com/archives/equities/bhavcopy/pr/PR{:%d%m%y}.zip"
MEETINGS_PAGE = "https://www.nseindia.com/companies-listing/corporate-filings-board-meetings"
ACTIONS_PAGE = "https://www.nseindia.com/companies-listing/corporate-filings-actions"
MAX_BYTES = 20_000_000
SHARES = {"EQ", "BE", "BZ"}  # other series are bonds and tiny companies
# "JSW Steel Limited JSWSTEEL : 29-JAN-2027 : Financial Results To consider ..." A purpose can run over several lines.
_MEETING = re.compile(r"^.+? (\S+) : (\d\d-[A-Z]{3}-\d{4}) : (.*)$")


@dataclass(frozen=True)
class Bundle:
    meetings: list[tuple[str, str, str]]  # symbol, date, purpose
    actions: list[tuple[str, str, str]]  # symbol, ex-date, purpose


def bundle(day: date) -> Bundle | None:
    """What NSE published for one day. None if there is no file: a holiday, or it is not out yet."""
    try:
        content = get(URL.format(day), timeout=40).content
    except SourceError as e:
        if isinstance(e.__cause__, httpx.HTTPStatusError) and e.__cause__.response.status_code == 404:
            return None
        raise
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as pack:
            return Bundle(_meetings(_read(pack, "bm")), _actions(_read(pack, "bc")))
    except (zipfile.BadZipFile, LookupError, ValueError) as e:
        raise SourceError(f"{NAME} sent its daily bundle in a new format") from e


def _read(pack: zipfile.ZipFile, start: str) -> str:
    file = next((i for i in pack.infolist() if re.fullmatch(rf"{start}\d+\.(?:txt|csv)", i.filename.lower())), None)
    if file is None:
        raise LookupError(start)
    if file.file_size > MAX_BYTES:
        raise SourceError(f"{NAME} sent too much data")
    return pack.read(file).decode("latin-1")


def _meetings(text: str) -> list[tuple[str, str, str]]:
    head, *lines = text.splitlines()
    if "BM DATE" not in head:
        raise ValueError(head)
    return [(m[1], datetime.strptime(m[2], "%d-%b-%Y").date().isoformat(), " ".join(m[3].split()))
            for m in map(_MEETING.match, lines) if m]


def _actions(text: str) -> list[tuple[str, str, str]]:
    found = {}
    for row in csv.DictReader(io.StringIO(text)):
        if row["SERIES"].strip() in SHARES and row["EX_DT"].strip():
            key = row["SYMBOL"].strip(), date.fromisoformat(row["EX_DT"].strip()).isoformat(), row["PURPOSE"].strip()
            found[key] = None  # the same event is listed once for each series
    return list(found)
