"""The bundle NSE publishes after each trading day.

It lists the board meetings companies gave notice of that day, every share event that is coming up, and what companies
announced since the bundle before. Announcements have a day but no hour. It also has the day's real prices.
"""

import csv
import io
import re
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from typing import TypeVar

import httpx

from sources.base import SourceError, get

T = TypeVar("T")
NAME = "NSE"
URL = "https://nsearchives.nseindia.com/archives/equities/bhavcopy/pr/PR{:%d%m%y}.zip"
MEETINGS_PAGE = "https://www.nseindia.com/companies-listing/corporate-filings-board-meetings"
ACTIONS_PAGE = "https://www.nseindia.com/companies-listing/corporate-filings-actions"
NEWS_PAGE = "https://www.nseindia.com/companies-listing/corporate-filings-announcements"
MAX_BYTES = 20_000_000
SHARES = {"EQ", "BE", "BZ"}  # other series are bonds and tiny companies
# "JSW Steel Limited JSWSTEEL : 29-JAN-2027 : Financial Results To consider ..." A purpose can run over several lines.
_MEETING = re.compile(r"^.+? (\S+) : (\d\d-[A-Z]{3}-\d{4}) : (.*)$")

# "Emami Limited EMAMILTD : Press Release EMAMILTD : Emami Limited has informed the Exchange about ..."
_ANNOUNCEMENT = re.compile(r"^([^:]+?) ([A-Z0-9&-]+) : (.*)$", re.S)
_INFORMED = re.compile(r"\s*has (?:informed|submitted to) the Exchange,?\s*(?:about|regarding|that)?\s*", re.I)


@dataclass(frozen=True)
class Bundle:
    meetings: list[tuple[str, str, str]]  # symbol, date, purpose
    actions: list[tuple[str, str, str]]  # symbol, ex-date, purpose
    announcements: list[tuple[str, str]] = ()  # symbol, what it is about


@dataclass(frozen=True)
class Prices:
    prices: dict[str, tuple[float, float, float, float]]  # symbol: open, high, low, close, as traded that day
    actions: list[tuple[str, str, str]]
    day: str

    def _purpose(self, symbol: str) -> str:
        return " / ".join(p.upper() for s, d, p in self.actions if s == symbol and d == self.day)

    def broken_up(self, symbol: str) -> bool:
        return bool(re.search(r"DE-?\s?MERG|ARRANGEMENT|SPIN", self._purpose(symbol)))

    def share_ratio(self, symbol: str) -> float | None:
        """What a split or bonus on this day does to the price: 0.5 for a 1:1 bonus. None if there was none."""
        text, ratio = self._purpose(symbol), 1.0
        for old, new in re.findall(r"SPL(?:I)?T.*?R[SE]\.?\s*([\d.]+).*?TO\s*R[SE]\.?\s*([\d.]+)", text):
            ratio *= float(new) / float(old)
        for free, held in re.findall(r"BONUS\D*(\d+)\s*:\s*(\d+)", text):
            ratio *= int(held) / (int(held) + int(free))
        return ratio if ratio != 1 else None


def bundle(day: date) -> Bundle | None:
    """What NSE published for one day. None if there is no file: a holiday, or it is not out yet."""
    return _open(day, lambda pack: Bundle(_meetings(_read(pack, "bm")), _actions(_read(pack, "bc")),
                                          _announcements(_read(pack, "an"))))


def prices(day: date) -> Prices | None:
    """What every share really traded at, and the share events of that day."""
    return _open(day, lambda pack: Prices(_prices(_read(pack, "pd")), _actions(_read(pack, "bc")), day.isoformat()))


def _open(day: date, read: Callable[[zipfile.ZipFile], T]) -> T | None:
    try:
        content = get(URL.format(day), timeout=40).content
    except SourceError as e:
        if isinstance(e.__cause__, httpx.HTTPStatusError) and e.__cause__.response.status_code == 404:
            return None
        raise
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as pack:
            return read(pack)
    except (zipfile.BadZipFile, LookupError, ValueError) as e:
        raise SourceError(f"{NAME} sent its daily bundle in a new format") from e


def _read(pack: zipfile.ZipFile, start: str) -> str:
    file = next((i for i in pack.infolist() if re.fullmatch(rf"{start}\d+\.(?:txt|csv)", i.filename.lower())), None)
    if file is None:
        raise LookupError(start)
    if file.file_size > MAX_BYTES:
        raise SourceError(f"{NAME} sent too much data")
    content = pack.read(file)
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        return content.decode("latin-1")


def _meetings(text: str) -> list[tuple[str, str, str]]:
    head, *lines = text.splitlines()
    if "BM DATE" not in head:
        raise ValueError(head)
    return [(m[1], datetime.strptime(m[2], "%d-%b-%Y").date().isoformat(), " ".join(m[3].split()))
            for m in map(_MEETING.match, lines) if m]


def _announcements(text: str) -> list[tuple[str, str]]:
    head, *lines = text.splitlines()
    if "ANNOUNCEMENTS" not in head:
        raise ValueError(head)
    whole = []  # long ones run over several lines
    for line in lines:
        if _ANNOUNCEMENT.match(line):
            whole.append(line)
        elif whole:
            whole[-1] += " " + line
    found = {}
    for m in map(_ANNOUNCEMENT.match, whole):
        company, symbol, text = m.groups()
        subject, repeated, rest = text.partition(f" {symbol} : ")
        if not repeated:  # the other format: the company's name follows the subject at once
            at = text.lower().find(company.lower())
            subject, rest = (text[:at], text[at:]) if at > 0 else (text, "")
        subject, rest = (" ".join(re.sub(r"-XBRL\b|\(Sub-para[^)]*\)", " ", t).split()).strip(" :-")
                         for t in (subject, _INFORMED.sub("", rest[len(company):], count=1)
                                   if rest.lower().startswith(company.lower()) else rest))
        if rest.lower().startswith(subject.lower()):  # "General Updates: General Updates on ..."
            subject, rest = rest, ""
        about = subject if rest.lower().strip(".") in ("", subject.lower()) else f"{subject}: {rest}"
        found.setdefault((symbol, about.lower()), about[:300])  # many are filed twice, in two formats
    return [(symbol, about) for (symbol, _), about in found.items()]


def _iso(day: str) -> str:
    """Files from before 2023 or so write 20/12/2017."""
    return (datetime.strptime(day, "%d/%m/%Y") if "/" in day else datetime.fromisoformat(day)).date().isoformat()


def _prices(text: str) -> dict[str, tuple[float, float, float, float]]:
    found = {}
    for row in csv.DictReader(io.StringIO(text), skipinitialspace=True):
        series, symbol = row["SERIES"].strip(), row["SYMBOL"].strip()
        if series in SHARES and symbol and (series == "EQ" or symbol not in found):
            four = tuple(float(row[f"{k}_PRICE"]) for k in ("OPEN", "HIGH", "LOW", "CLOSE"))
            if min(four) > 0:
                found[symbol] = four
    if not found:
        raise ValueError("no prices")
    return found


def _actions(text: str) -> list[tuple[str, str, str]]:
    found = {}
    for row in csv.DictReader(io.StringIO(text)):
        if row["SERIES"].strip() in SHARES and row["EX_DT"].strip():
            key = row["SYMBOL"].strip(), _iso(row["EX_DT"].strip()), row["PURPOSE"].strip()
            found[key] = None  # the same event is listed once for each series
    return list(found)
