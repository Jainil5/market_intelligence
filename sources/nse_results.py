"""Quarterly results as companies file them with NSE: a feed of the newest 20, and a data file (XBRL) for each.

The files are exact, but hold no figures of a year before. The feed is short, so on a busy evening some are missed.
"""

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from sources.base import SourceError, get

NAME = "NSE filing"
FEED = "https://nsearchives.nseindia.com/content/RSS/Integrated_Filing_Financials.xml"
FILES = "https://nsearchives.nseindia.com/corporate/xbrl/"
INDIA = ZoneInfo("Asia/Kolkata")
_X = "{http://www.xbrl.org/2003/instance}"
# The profit that belongs to the shareholders. The first of these that a file has is the right one.
_PROFIT = ("ProfitLossAfterTaxesMinorityInterestAndShareOfProfitLossOfAssociates", "ProfitLossForPeriod",
           "ProfitLossForThePeriod")


@dataclass(frozen=True)
class Filed:
    company: str
    url: str
    at: str  # UTC


@dataclass(frozen=True)
class Result:
    symbol: str  # NSE's
    end: str
    consolidated: bool
    revenue: float | None  # rupees, for the quarter
    profit: float | None
    one_time: float | None  # gains less losses that will not come again, before tax
    before_revenue: float | None  # the earlier quarters of the same business year together
    before_profit: float | None


def feed() -> list[Filed]:
    """The newest filings, newest first."""
    try:
        items = ET.fromstring(get(FEED).content).findall("./channel/item")
        found = []
        for i in items:
            url = i.findtext("link", "").strip()
            at = datetime.strptime(i.findtext("pubDate", "").strip(), "%d-%b-%Y %H:%M:%S").replace(tzinfo=INDIA)
            if url.startswith(FILES):
                found.append(Filed(i.findtext("title", "").strip(), url,
                                   at.astimezone(UTC).isoformat(timespec="seconds")))
    except (ET.ParseError, ValueError) as e:
        raise SourceError("NSE sent its list of results in a new format") from e
    return found


def read(url: str) -> Result | None:
    """One filing. None if it is not about a quarter: small companies report half years."""
    try:
        return parse(get(url).content)
    except (ET.ParseError, KeyError, ValueError) as e:
        raise SourceError(f"NSE sent results in a new format ({url.rsplit('/', 1)[-1]})") from e


def parse(body: bytes) -> Result | None:
    root = ET.fromstring(body)
    spans = {}
    for c in root.iter(f"{_X}context"):
        start, end = c.findtext(f".//{_X}startDate"), c.findtext(f".//{_X}endDate")
        if start and end and c.find(f".//{_X}scenario") is None and c.find(f".//{_X}segment") is None:
            spans[c.get("id")] = (date.fromisoformat(start.strip()), date.fromisoformat(end.strip()))
    facts: dict[tuple[str, str], str] = {}
    for e in root:
        if e.get("contextRef") in spans and e.text and e.text.strip():
            facts.setdefault((e.tag.rpartition("}")[2], e.get("contextRef")), e.text.strip())
    quarter = next((k for k, (a, b) in spans.items() if 85 <= (b - a).days <= 95 and ("Symbol", k) in facts), None)
    if quarter is None:
        return None
    if facts["DescriptionOfPresentationCurrency", quarter] != "INR":
        return None
    start, end = spans[quarter]
    year = next((k for k, (a, b) in spans.items() if b == end and a < start
                 and ("DateOfEndOfReportingPeriod", k) in facts), None)
    together = facts["NatureOfReportStandaloneConsolidated", quarter].lower() == "consolidated"

    def number(name: str, span: str) -> float | None:
        return float(facts[name, span]) if (name, span) in facts else None

    def revenue(span: str) -> float | None:
        if (number("InterestEarned", span)) is not None:  # a bank: what it earned less the interest it paid
            all_of_it, paid = number("Income", span), number("InterestExpended", span)
            return None if all_of_it is None or paid is None else all_of_it - paid
        return number("RevenueFromOperations", span)

    def profit(span: str) -> float | None:
        owners = number("ProfitOrLossAttributableToOwnersOfParent", span)
        if together and owners:
            return owners
        return next((v for n in _PROFIT if (v := number(n, span)) is not None), None)

    def before(what) -> float | None:
        whole, part = (what(year), what(quarter)) if year else (None, None)
        return None if whole is None or part is None else whole - part
    odd = number("ExceptionalItemsBeforeTax", quarter)
    return Result(facts["Symbol", quarter].upper(), end.isoformat(), together, revenue(quarter), profit(quarter),
                  number("ExceptionalItems", quarter) if odd is None else odd, before(revenue), before(profit))
