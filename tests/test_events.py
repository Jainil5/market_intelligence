import io
import zipfile
from datetime import date, datetime, timedelta
from decimal import Decimal

import httpx
import pytest
from streamlit.testing.v1 import AppTest

from engine import config, database, events, portfolio
from leo import briefs, leo
from sources import nse_calendar, sec_edgar
from sources.base import SourceError
from sources.nse_calendar import Bundle

RESULTS_DAYS = sec_edgar.results_days  # the real one; the fixture puts an empty one in its place
NOW = datetime(2026, 12, 30, 20, 0, tzinfo=events.INDIA)
BM = ("COMPANY NAME    SYMBOL     : BM DATE    : BM PURPOSE\n"
      "JSW Steel Limited JSWSTEEL : 29-JAN-2027 : Financial Results To consider results and dividend.\n"
      "1.\tAny other item : with a colon\n"
      "Sab Limited SABAR : 30-DEC-2026 : Other business matters SABAR : 31-Dec-2026 :  A meeting\n")
BC = ("SERIES,SYMBOL,SECURITY,RECORD_DT,BC_STRT_DT,BC_END_DT,EX_DT,ND_STRT_DT,ND_END_DT,PURPOSE\n"
      "N0,12VEL29,VEL 12% 2029,2026-12-31,,,2026-12-31,,,INTEREST PAYMENT\n"
      "BE,IOC,Indian Oil,2026-12-30,,,2026-12-31,,,INT DIV - RS 3 PER SH\n"
      "EQ,IOC,Indian Oil,2026-12-30,,,2026-12-31,,,INT DIV - RS 3 PER SH\n")

AN = """COMPANY NAME    SYMBOL    : ANNOUNCEMENTS
Inox Wind Limited INOXWIND : Bagging/Receiving of orders/contracts  (Sub-para 4-Para B) INOX WIND LIMITED has informed \
the Exchange about Bagging/Receiving of orders/contracts  (Sub-para 4-Para B)
Jubilant Ingrevia Limited JUBLINGREA : Press Release JUBLINGREA : Jubilant Ingrevia Limited has informed the Exchange \
regarding a press release dated December 28, 2026,
titled "A New Plant"
ACC Limited ACC : Credit Rating ACC : ACC Limited has informed the Exchange about Credit Rating
ACC Limited ACC : Credit Rating-XBRL ACC LIMITED has informed the Exchange about Credit Rating
"""


@pytest.fixture
def nse(monkeypatch):
    """Set what NSE published on a day. Every other day has nothing, and SEC knows no company."""
    days = {}
    monkeypatch.setattr(nse_calendar, "bundle", lambda d: days.get(d.isoformat()))
    monkeypatch.setattr(sec_edgar, "results_days", lambda _: [])
    monkeypatch.setattr(events, "today", lambda: NOW.date())
    return days


def bse_notice(name: str, symbol: str, day: str, published: str) -> None:
    title = (f"{name}has informed BSE that the meeting of the Board of Directors of the Company is scheduled on {day} "
             ",inter alia, to consider Financial Results")
    with database.connect() as db:
        db.execute("INSERT INTO news_items VALUES (1,'BSE announcements','filing',?,'https://bse/1',?)",
                   (title, published))
        db.execute("INSERT INTO news_links VALUES (1,?)", (symbol,))


def coming(symbol: str) -> list[tuple]:
    return [(e["date"], e["kind"], e["what"]) for e in events.upcoming([symbol], 90)]


def test_read_the_bundle(monkeypatch):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as pack:
        pack.writestr("bm29122026.txt", BM)
        pack.writestr("bc29122026.csv", BC)
        pack.writestr("an29122026.txt", AN)
    monkeypatch.setattr(nse_calendar, "get", lambda *_, **__: httpx.Response(200, content=out.getvalue()))
    got = nse_calendar.bundle(date(2026, 12, 29))
    assert [(s, d) for s, d, _ in got.meetings] == [("JSWSTEEL", "2027-01-29"), ("SABAR", "2026-12-30")]
    assert got.announcements == [
        ("INOXWIND", "Bagging/Receiving of orders/contracts"),
        ("JUBLINGREA", 'Press Release: a press release dated December 28, 2026, titled "A New Plant"'),
        ("ACC", "Credit Rating")]
    assert got.actions == [("IOC", "2026-12-31", "INT DIV - RS 3 PER SH")]

    def answer(code):
        def fail(*_, **__):
            request = httpx.Request("GET", "https://x")
            raise SourceError("x") from httpx.HTTPStatusError("", request=request, response=httpx.Response(code))
        return fail
    monkeypatch.setattr(nse_calendar, "get", answer(404))
    assert nse_calendar.bundle(date(2026, 12, 25)) is None
    monkeypatch.setattr(nse_calendar, "get", answer(503))
    with pytest.raises(SourceError):
        nse_calendar.bundle(date(2026, 12, 29))


@pytest.mark.parametrize("purpose,expected", [
    ("INT DIV - RS 8.50 PER SH", [("dividend", "Ex-dividend day, ₹8.50 a share", 8.5)]),
    ("INTDIV - RS 5 PER SH", [("dividend", "Ex-dividend day, ₹5.00 a share", 5)]),
    ("INT DIV - RS 3 PER SH / SPL DIV - RE 1 PER SH", [("dividend", "Ex-dividend day, ₹4.00 a share", 4)]),
    ("FIN DIV - RS 3 PER SH / SPL DIV", [("dividend", "Ex-dividend day", None)]),  # one amount is missing
    ("FVSPLT FRM RS 5 TO RE 1", [("split", "Split: face value goes from ₹5 to ₹1", None)]),
    ("FACE VALUE SPLIT (SUB-DIVISION) - FROM RS 5/- PER SHARE TO RE 1/- PER SHARE",
     [("split", "Split: face value goes from ₹5 to ₹1", None)]),
    ("BONUS 1:2/FVSPLT FRM RS 10 TO RS 2", [("split", "Split: face value goes from ₹10 to ₹2", None),
                                            ("bonus", "Bonus: 1 new for every 2 you hold", None)]),
    ("ANNUAL GENERAL MEETING", [("other", "Annual general meeting", None)]),
])
def test_share_events(purpose, expected):
    assert events._actions(purpose) == expected


def test_the_newest_notice_counts(nse):
    nse["2026-12-28"] = Bundle([("TCS", "2027-01-12", "Financial Results"), ("TCS", "2027-01-05", "Fund Raising")],
                               [("ITC", "2027-01-04", "INT DIV - RS 3 PER SH")])
    nse["2026-12-29"] = Bundle([("TCS", "2027-01-14", "Financial Results/Dividend"), ("UNKNOWN", "2027-01-14", "x")],
                               [("ITC", "2027-01-06", "INT DIV - RS 3 PER SH")])
    assert events.refresh(NOW) == [] and events.read_up_to() == "2026-12-29"
    assert coming("TCS") == [("2027-01-05", "meeting", "Board meeting on raising money"),
                             ("2027-01-14", "results", "Board meeting on results and dividend")]
    assert "moved from Tue 12 Jan 2027" in events.line(events.upcoming(["TCS"], 90)[1])
    assert coming("ITC") == [("2027-01-06", "dividend", "Ex-dividend day, ₹3.00 a share")]
    # An older BSE notice, read again later, must not bring the old date back.
    bse_notice("TCS Ltd", "TCS", "12/01/2027", "2026-12-28T06:00:00+00:00")
    events.refresh(NOW)
    assert [d for d, *_ in coming("TCS")] == ["2027-01-05", "2027-01-14"]


def test_bse_notice_of_today_with_its_own_link(nse):
    bse_notice("Infosys Ltd", "INFY", "13/01/2027", "2026-12-30T06:00:00+00:00")
    events.refresh(NOW)
    nse["2026-12-30"] = Bundle([("INFY", "2027-01-13", "Financial Results")], [])
    events.refresh(NOW)
    [e] = events.upcoming(["INFY"], 90)
    assert (e["date"], e["source"], e["url"]) == ("2027-01-13", "BSE", "https://bse/1")


def test_a_late_or_broken_day_is_read_again(nse, monkeypatch):
    events.refresh(NOW)
    assert "2026-12-29" not in database.rows("SELECT value FROM settings WHERE key = 'nse_bundles'")[0]["value"]
    nse["2026-12-29"] = Bundle([("TCS", "2027-01-12", "Financial Results")], [])
    events.refresh(NOW)
    assert coming("TCS")

    def broken(_):
        raise SourceError("down")
    monkeypatch.setattr(nse_calendar, "bundle", broken)
    assert events.refresh(NOW) == ["NSE calendar: down"] and coming("TCS")


def test_us_results_are_never_shown_as_announced(nse, monkeypatch):
    filed = {"form": ["8-K", "8-K", "10-K", "8-K", "10-Q"], "items": ["2.02", "2.02,9.01", "", "2.02", ""],
             "acceptanceDateTime": ["2026-01-02T14:00:00Z", "2026-01-28T21:30:00Z", "2026-01-29T12:00:00Z",
                                    "2026-10-21T20:30:00Z", "2026-10-22T12:00:00Z"]}
    monkeypatch.setattr(sec_edgar, "results_days", RESULTS_DAYS)
    monkeypatch.setattr(sec_edgar, "_cik", lambda t: 1 if t == "TSLA" else None)
    monkeypatch.setattr(sec_edgar, "get_json", lambda *_, **__: {"filings": {"recent": filed}})
    assert sec_edgar.results_days("TSLA") == [date(2026, 1, 28), date(2026, 10, 21)]  # not the deliveries on 2 January
    events.refresh(NOW)
    [e] = events.upcoming(["TSLA"], 90)
    assert (e["date"], e["kind"]) == ("2027-01-27", "expected") and "not announced" in e["what"]
    # Out already, so nothing is expected.
    filed["acceptanceDateTime"][3:] = ["2026-12-20T20:30:00Z", "2026-12-21T12:00:00Z"]
    events.refresh(NOW + timedelta(days=8))
    assert not events.upcoming(["TSLA"], 90)


def test_reminder_brief_and_leo(nse):
    portfolio.add(symbol="ITC", type="buy", quantity=10, price=100, date="2024-01-01")
    nse["2026-12-29"] = Bundle([("TCS", "2026-12-31", "Financial Results")],
                               [("ITC", "2026-12-31", "INT DIV - RS 3 PER SH")])
    events.refresh(NOW)
    assert events.remind(NOW) and not events.remind(NOW)  # once
    [sent] = database.rows("SELECT * FROM notifications")
    assert sent["title"] == "Tomorrow, Thu 31 Dec 2026"
    assert sent["text"] == "• ITC Ltd.: Ex-dividend day, ₹3.00 a share. You hold 10, so ₹30 before tax"
    assert not events.remind(NOW + timedelta(days=1))
    assert "Coming up in the next 7 days:" in briefs.morning(NOW.date())
    for question, found in [("When are TCS results?", ["TCS"]), ("What is coming up for my stocks?", ["ITC"]),
                            ("Which results are due next week?", ["TCS"]), ("What is coming up?", ["ITC", "TCS"]),
                            ("When is the next Infosys dividend?", [])]:
        assert [e["symbol"] for e in leo.ask(question)["evidence"]] == found, question
    assert not leo._COMING.search("Why did Reliance fall this week?")


def test_calendar_screen(nse):
    nse["2026-12-29"] = Bundle([("TCS", "2027-01-12", "Financial Results")], [])
    page = config.ROOT / "app" / "screens" / "calendar_page.py"
    empty = AppTest.from_file(str(page), default_timeout=60).run()
    assert not empty.exception and any("No notices saved yet" in m.value for m in empty.markdown)
    events.refresh(NOW)
    screen = AppTest.from_file(str(page), default_timeout=60).run()
    assert not screen.exception and list(screen.dataframe[0].value["Day"]) == ["Tue 12 Jan"]
    assert events.line({"name": "A", "what": "Dividend", "moved_from": None, "amount": 2.0, "symbol": "A"},
                       {"A": Decimal("1.5")}).endswith("₹3 before tax")
