"""US company filings from SEC EDGAR. Official, free, no key needed.

Only filings that can matter to a price are kept. Insider trades (forms 4 and 144), fund paperwork and
bank note prospectuses arrive by the hundred and are left out.
"""

import os
import time
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sources.base import HEADERS, Item, SourceError, get_json

NAME = "SEC EDGAR"
TICKERS = "https://www.sec.gov/files/company_tickers.json"
FORMS = {
    "8-K": "Company update", "6-K": "Company update", "10-Q": "Quarterly report", "10-K": "Yearly report",
    "20-F": "Yearly report", "NT 10-Q": "Late quarterly report", "NT 10-K": "Late yearly report",
    "S-4": "Merger registration", "SC TO-T": "Takeover offer", "SC 14D9": "Response to a takeover offer",
    "SC 13D": "New stake above 5%", "SCHEDULE 13D": "New stake above 5%",
}
# What each numbered section of an 8-K means.
ITEMS = {
    "1.01": "major agreement", "1.02": "end of a major agreement", "1.03": "bankruptcy", "1.05": "cyber incident",
    "2.01": "purchase or sale of a business", "2.02": "financial results", "2.03": "new debt",
    "2.04": "debt due early", "2.05": "restructuring costs", "2.06": "write-down", "3.01": "delisting notice",
    "3.02": "sale of new shares", "4.01": "change of auditor", "4.02": "past accounts cannot be relied on",
    "5.01": "change of control", "5.02": "change of directors or top managers", "5.03": "change of company rules",
    "5.07": "shareholder vote results", "7.01": "statement to investors", "8.01": "other news",
}
KEEP_DAYS = 90
_tickers: tuple[float, dict[str, int]] = (float("-inf"), {})


def _headers() -> dict:
    """SEC asks automated programs to say who runs them. That is the user's choice, so it is a setting."""
    contact = os.environ.get("MI_SEC_CONTACT", "").strip()
    return {"User-Agent": f"market-intelligence/0.1 {contact}"} if contact else HEADERS


def _cik(ticker: str) -> int | None:
    """SEC's number for a company. The list is read once a day."""
    global _tickers
    if time.monotonic() - _tickers[0] > 86_400:
        try:
            listed = {row["ticker"]: int(row["cik_str"]) for row in get_json(TICKERS, headers=_headers()).values()}
        except (AttributeError, KeyError, TypeError, ValueError) as e:
            raise SourceError(f"{NAME} sent its company list in a new format") from e
        _tickers = (time.monotonic(), listed)
    return _tickers[1].get(ticker)


def _subject(form: str, items: str) -> str:
    base = form.removesuffix("/A")
    parts = [ITEMS[i] for i in items.split(",") if i in ITEMS]
    text = f"{FORMS[base]} ({form})"
    return (f"{text}: {', '.join(parts)}" if parts else text) + (", corrected" if form.endswith("/A") else "")


def filings(symbol: str, name: str, ticker: str) -> list[Item]:
    """Recent filings of one company. An unknown ticker has none."""
    cik = _cik(ticker)
    if cik is None:
        return []
    data = get_json(f"https://data.sec.gov/submissions/CIK{cik:010}.json", headers=_headers())
    oldest = datetime.now(UTC) - timedelta(days=KEEP_DAYS)
    found = []
    try:
        recent = data["filings"]["recent"]
        for form, accepted, items, number, document in zip(
                recent["form"], recent["acceptanceDateTime"], recent["items"], recent["accessionNumber"],
                recent["primaryDocument"], strict=True):
            at = datetime.fromisoformat(accepted).astimezone(UTC)
            if at < oldest or form.removesuffix("/A") not in FORMS:
                continue
            url = f"https://www.sec.gov/Archives/edgar/data/{cik}/{number.replace('-', '')}/{document}"
            found.append(Item(NAME, "filing", f"{name}: {_subject(form, items)}", url,
                              at.isoformat(timespec="seconds"), symbols=(symbol,)))
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise SourceError(f"{NAME} sent filings for {symbol} in a new format") from e
    return found


def company_page(ticker: str) -> str:
    return f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={ticker}&type=8-K"


def results_days(ticker: str) -> list[date]:
    """The days a company gave its quarterly results: its last results statement before each full report.

    Some companies file other numbers under the same heading, such as Tesla's deliveries, so the full report decides.
    """
    cik = _cik(ticker)
    if cik is None:
        return []
    data = get_json(f"https://data.sec.gov/submissions/CIK{cik:010}.json", headers=_headers())
    try:
        recent = data["filings"]["recent"]
        filed = [(form, datetime.fromisoformat(at).astimezone(ZoneInfo("America/New_York")).date(), items)
                 for form, at, items in zip(recent["form"], recent["acceptanceDateTime"], recent["items"], strict=True)]
    except (KeyError, TypeError, ValueError, AttributeError) as e:
        raise SourceError(f"{NAME} sent filings for {ticker} in a new format") from e
    said = [day for form, day, items in filed if form == "8-K" and "2.02" in items.split(",")]
    reports = [day for form, day, _ in filed if form in ("10-Q", "10-K")]
    found = {max((d for d in said if 0 <= (r - d).days <= 45), default=None) for r in reports} - {None}
    # The newest results can be out before their full report.
    newest = [d for d in said if found and (d - max(found)).days > 60]
    return sorted(found | set(newest))
