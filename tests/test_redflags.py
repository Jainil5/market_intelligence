from datetime import date

import pytest

from engine import database, market, notify, portfolio, redflags
from sources import news, nse_deals
from sources.base import Item, SourceError
from tests.conftest import day

GENERIC = ("Change in Directors/ Key Managerial Personnel/ Auditor/ Compliance Officer/ Share Transfer Agent: "
           "Change in Directors/KMP/SMP/Auditor/RTA")


@pytest.mark.parametrize("title, kind", [
    ("Resignation of Statutory Auditors: M/s ABC & Co have resigned", "auditor"),
    ("Resignation of M/s XYZ as Statutory Auditor of the company", "auditor"),
    ("Apple Inc.: Company update (8-K): change of auditor", "auditor"),
    ("Final forensic audit report: the Company has received the forensic audit report", "fraud"),
    ("Creation of pledge on shares held by the promoter", "pledge"),
    ("Default in payment of interest on debentures", "default"),
    ("Credit Rating- Revision: ICRA has downgraded the rating to BB", "downgrade"),
    ("Delay in submission of financial results", "late_results"),
    ("Resignation: Resignation of Mr X as Chief Financial Officer of the company", "top_left"),
    ("Resignation of Independent director: Resignation of Director/KMP/SMP", "director_left"),
    ("Updates: 'Update on fine levied by the Exchanges'.", "regulator"),
    ("Credit Rating- Revision", "rating_changed"),
    ("Disruption of Operations: Fire incident at a plant", "accident"),
    # What only looks like one. All of these are real titles, or close to them.
    (GENERIC, None), ("Cessation: Resignation of M/s ABC as Secretarial Auditor", None),
    ("Credit Rating- Revision: Crisil Ratings has upgraded its rating", None),
    ("General Updates: Revision in ESG Rating by SES ESG Research Private Limited", None),
    ("review of default opt-in facility in Vande Bharat trains", None),
    ("Voluntary strike off of a subsidiary", None), ("Release of pledge of shares by the promoter", None),
    ("There was no default in the repayment of any loan", None),
    ("Trading Window: closure pursuant to SEBI (Prohibition of Insider Trading) Regulations, 2015", None),
    ("Bombay High Court stays proceedings relating to proposed penalty", None),
    ("Update https://example.com/bank-fraud-arrested", None),
    ('The Exchange has sought Clarification with reference to the media report titled "cyber fraud"', "asked"),
])
def test_titles(title, kind):
    rule = redflags.classify(title)
    assert (rule and rule.key) == kind


def told(symbol: str, on: str, title: str) -> None:
    with database.connect() as db:
        db.execute("INSERT INTO announcements VALUES (?,?,?)", (symbol, on, title))


def test_one_story_from_two_exchanges_keeps_the_better_link():
    told("TCS", day(3), "Resignation of Statutory Auditor")
    news.save([Item("BSE announcements", "filing", "Tata Consultancy Services Ltd: Resignation of Statutory Auditor",
                    "https://www.bseindia.com/x.pdf", f"{day(2)}T06:00:00+00:00", "Tata Consultancy Services Ltd")])
    [flag] = redflags.find(["TCS"])
    assert flag["notices"] == 2 and flag["url"].endswith("x.pdf") and flag["date"] == day(3)
    assert redflags.find(["INFY"]) == [] == redflags.find([])
    assert redflags.checked(["TCS"]) == 2
    assert redflags.find(["TCS"], 30, date.fromisoformat(day(5))) == []  # it had not happened yet


CSV = ("Date,Symbol,Security Name,Client Name,Buy/Sell,Quantity Traded,Trade Price / Wght. Avg. Price,Remarks\n"
       "{0},TCS,Tata,A FUND,SELL,100000,3000.50,-\n{0},TCS,Tata,A TRADER,BUY,50000,3000,-\n"
       "{0},TCS,Tata,A TRADER,SELL,50000,3001,-\n{0},TCS,Tata,SMALL,SELL,100,3000,-\nNO RECORDS\n")


def test_large_deals(monkeypatch):
    monkeypatch.setattr(nse_deals, "get", lambda url: type("R", (), {
        "text": CSV.format("30-DEC-2026") if "bulk" in url else CSV.splitlines()[0]}))
    assert redflags.refresh() == [] == redflags.refresh()
    assert database.rows("SELECT COUNT(*) AS n FROM deals")[0]["n"] == 4  # read twice, saved once
    [flag] = redflags.find(["TCS"], 30, date(2026, 12, 31))
    assert flag["title"].startswith("A FUND sold 100,000 shares") and "₹30.0 crore" in flag["title"]
    monkeypatch.setattr(nse_deals, "get", lambda _: type("R", (), {"text": "<html>"}))
    assert "new format" in redflags.refresh()[0]


def test_a_failed_download_is_said(monkeypatch):
    def fail(_):
        raise SourceError("no answer")
    monkeypatch.setattr(nse_deals, "get", fail)
    assert "no answer" in redflags.refresh()[0]


def test_a_serious_flag_is_told_once_and_only_for_what_is_owned():
    told("TCS", day(1), "Resignation of Statutory Auditor")
    told("INFY", day(1), "Resignation of Statutory Auditor")
    portfolio.add(symbol="TCS", type="buy", quantity=1, price=100, date=day(9))
    assert redflags.warn() == 1
    told("TCS", day(0), "Update on the resignation of the Statutory Auditors")
    assert redflags.warn() == 0
    [message] = notify.latest()
    assert "the auditor left" in message["title"] and "https://" in message["text"]
    assert market.ZONES["IN"]
