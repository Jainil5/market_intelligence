"""Mutual funds: AMFI's files, the statement, and what regular plans cost. All people, funds and prices are made up."""

import io
import json
import sys
from datetime import date
from decimal import Decimal as D
from types import SimpleNamespace

import openpyxl
import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from api.main import app
from brokers import cas
from engine import backup, config, database, funds, leaks, tax
from leo import leo
from sources import amfi
from sources.base import SourceError
from tests.statement_pdf import make

TODAY = date(2026, 12, 30)
HEAD = "Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Plan;Option;Net Asset Value;Date\n"
OLD_HEAD = ("Scheme Code;Scheme Name;Plan;Option;ISIN Div Payout/ISIN Growth;ISIN Div Reinvestment;Net Asset Value;"
            "Date\n")
FUND = {"house": "Test Mutual Fund", "folio": "12345678", "code": "TF1", "name": "Test Flexi Cap Fund - Regular Growth",
        "isin": "INF000X01AA1", "nav": 200.0}


def listed(code, name="Test Flexi Cap Fund", plan="Regular", nav=200, isin="", kind="Equity Schemes - Flexi Cap Fund",
           option="Growth", day="2026-12-30"):
    return amfi.Fund(code, name, f"{plan} Plan", option, (isin,) if isin else (), "Test Mutual Fund", kind, D(str(nav)),
                     day)


@pytest.fixture
def two_plans(monkeypatch):
    """A fund whose direct plan pulls ahead by exactly 1% a year since the end of 2020. Taxed like shares."""
    monkeypatch.setattr(funds, "_known", lambda isin: ("EQUITY", None))
    monkeypatch.setattr(funds, "refresh", lambda *_: [])
    years = lambda day: (date.fromisoformat(day) - date(2020, 12, 31)).days / 365.25  # noqa: E731
    save = lambda day: [(c, day, str(100 * 1.01 ** (years(day) if c == "D" else 0))) for c in "RD"]  # noqa: E731
    ahead = 200 * 1.01 ** years("2026-12-30")
    funds.save_list([listed("R", isin="INF000X01AA1"), listed("D", plan="Direct", nav=ahead, isin="INF000X01BB9")])
    with database.connect() as db:
        for y in range(2020, 2027):
            for day in (f"{y}-06-30", f"{y}-12-31"):
                if "2020-12-31" <= day < "2026-12-30":
                    db.executemany("INSERT INTO fund_navs VALUES (?,?,?)", save(day))


def own(rows, **more):
    funds.save_statement(cas.read(make([{**FUND, **more, "rows": rows}]), ""))


# --- AMFI's files ---

def test_reads_both_files():
    text = HEAD + ("\nOpen Ended Schemes(Equity Scheme - Large Cap Fund)\n\nTest Mutual Fund\n\n"
                   "1;INF1;-;Test  Large Cap;Direct Plan;Growth Option;31.17;30-Dec-2026\n"
                   "2;INF2;INF3;Test Large Cap;Regular Plan;IDCW;N.A.;30-Dec-2026\n"
                   "3;INF4;-;Gone;;;0.0000;30-Dec-2026\n")
    assert amfi.parse(text) == [amfi.Fund("1", "Test Large Cap", "Direct Plan", "Growth Option", ("INF1",),
                                          "Test Mutual Fund", "Equity Scheme - Large Cap Fund", D("31.17"),
                                          "2026-12-30")]
    old = amfi.parse(OLD_HEAD + "\nOpen Ended Schemes ( Liquid )\n\nJM\n7;JM Floater;;;INF9;;18.7;30-Jun-2013\n")
    assert old[0].code == "7" and old[0].isins == ("INF9",) and old[0].category == "Liquid"
    for bad in ("", "<html>", "Scheme Code;Scheme Name;Date\n"):
        with pytest.raises(SourceError):
            amfi.parse(bad)


def test_plans_are_matched_only_when_it_is_certain():
    pairs = funds._pairs([
        listed("R"), listed("D", "TEST FLEXI CAP FUND (Formerly Test Equity Fund)", "Direct"),
        listed("I", option="Monthly IDCW"), listed("G", "Test Gilt"), listed("G2", "Test Gilt"),
        listed("GD", "Test Gilt", "Direct"), listed("S", "Test Small"), listed("SD", "Test Small", "Direct"),
        listed("SD2", "Test Small", "Direct")])
    assert pairs["R"] == pairs["I"] == pairs["D"] == ("R", "D")
    assert pairs["G"] == ("G", "GD") and pairs["G2"] == ("G2", "GD")  # their prices decide if that is right
    assert pairs["S"] == ("S", None)


def test_old_and_new_names_of_a_kind():
    same = {funds.kind_of(c) for c in ("Equity Scheme - Large Cap Fund", "Equity Schemes - Large Cap Fund")}
    assert same == {"Large Cap"} and funds.kind_of("Debt Scheme - Short Duration Fund") == "Short Term"
    assert funds.kind_of("Equity Schemes - ELSS- Tax Saver Fund") == funds.kind_of("ELSS") == "ELSS"
    assert funds.kind_of("Index Funds - Equity Funds") == "Index" != funds.kind_of("Other Scheme - Other  ETFs")


def test_prices_are_fetched_once_and_holidays_are_stepped_over(monkeypatch):
    asked = []
    monkeypatch.setattr(funds, "_last_try", {})
    monkeypatch.setattr(funds, "FULL_LIST", 2)
    monkeypatch.setattr(amfi, "latest", lambda: [listed("R"), listed("D", plan="Direct")])

    def on(day):
        asked.append(day)
        return {} if (day.month, day.day) == (6, 30) else {"R": D(1), "D": D(1)}
    monkeypatch.setattr(amfi, "on", on)
    assert funds.refresh() == [] and all(d.weekday() < 5 for d in asked)
    days = {r["day"] for r in database.rows("SELECT day FROM fund_navs")}
    assert 10 <= len(days) <= 13 and all(d.endswith(("-06-30", "-12-31")) for d in days)
    count = len(asked)
    assert funds.refresh() == [] and len(asked) == count


def test_no_internet_is_said_not_raised(monkeypatch):
    monkeypatch.setattr(funds, "_last_try", {})
    assert "could not be updated" in funds.refresh()[0]


# --- The statement ---

def test_statement_keeps_no_personal_details():
    content = make([{**FUND, "rows": [("10-Jan-2022", "SIP Purchase - Instalment 1/60", 4999.75, 50.0, 99.995),
                                      ("10-Jan-2022", "*** Stamp Duty ***", 0.25, None, None),
                                      ("10-Mar-2024", "Redemption", -3000.0, -20.0, 150.0)]}])
    funds.save_statement(cas.read(content, ""))
    h = funds.holdings()[0]
    assert h["units"] == 30 and h["folio"] == "…5678" and h["isin"] == FUND["isin"]
    assert [(e["kind"], e["units"]) for e in h["entries"]] == [
        ("purchase_sip", 50), ("stamp_duty_tax", 0), ("redemption", -20)]
    with database.connect() as db:
        saved = "\n".join(db.iterdump())
    assert not any(w in saved for w in ("Asha", "Sample Street", "ABCDE1234F", "someone@example", "12345678"))
    assert funds.statement() == {"from": "2015-01-01", "to": "2026-12-30", "kind": "detailed"}


def test_statement_from_a_depository(monkeypatch):
    fund = SimpleNamespace(name="Test Fund", isin="INF000X01AA1", amfi=None, folio="99887766", balance=D(10),
                           nav=D(200))
    data = SimpleNamespace(accounts=[SimpleNamespace(mutual_funds=[fund])], parse_warnings=[],
                           statement_period=SimpleNamespace(from_="01-Nov-2026", to="30-Nov-2026"))
    monkeypatch.setitem(sys.modules, "casparser", SimpleNamespace(read_cas_pdf=lambda *_: data))
    monkeypatch.setitem(sys.modules, "casparser.exceptions", SimpleNamespace(IncorrectPasswordError=KeyError))
    found = cas.read(b"%PDF-", "x")
    assert found["kind"] == "summary" and found["holdings"][0]["entries"][0]["kind"] == "opening"


def test_bad_statements_are_refused():
    for content, words in ((b"hello", "not a PDF"), (b"%PDF-1.4 broken", "could not be read"),
                           (make([]), "No mutual funds"), (b"%PDF" + b"0" * cas.MAX_BYTES, "too large")):
        with pytest.raises(cas.StatementError, match=words):
            cas.read(content, "")


def test_a_new_statement_replaces_the_old_one_only(two_plans):
    funds.add("D", "5")
    own([("10-Jan-2022", "Purchase", 5000.0, 50.0, 100.0)])
    own([("10-Jan-2023", "Purchase", 5000.0, 40.0, 125.0)])
    assert sorted((h["source"], h["units"]) for h in funds.holdings()) == [("hand", 5), ("statement", 40)]


# --- What it costs ---

def test_yearly_and_past_cost(two_plans):
    own([("31-Dec-2022", "Purchase", 10000.0, 100.0, 100.0), ("31-Dec-2023", "Purchase", 10000.0, 100.0, 100.0),
         ("31-Dec-2024", "Redemption", -15000.0, -100.0, 150.0)])
    found = leaks.build(TODAY)
    h = found["holdings"][0]
    assert h["plan"] == "regular" and h["yearly_pct"] == pytest.approx(1, abs=.001)
    assert float(found["yearly"]) == pytest.approx(200, abs=.2)  # 1% of 100 units at 200
    # The first 100 units were sold two years later for 15000. The others have been held for three years.
    assert float(found["on_sold"]) == pytest.approx(15000 * (1.01 ** 2 - 1), rel=.002)
    assert float(h["so_far"]) == pytest.approx(20000 * (1.01 ** 3 - 1), rel=.002)
    assert found["so_far"] == h["so_far"] + found["on_sold"]


def test_a_bounced_payment_takes_back_the_newest_units(two_plans):
    own([("31-Dec-2022", "SIP Purchase", 1000.0, 10.0, 100.0), ("10-Dec-2026", "SIP Purchase", 2000.0, 10.0, 200.0),
         ("12-Dec-2026", "SIP Purchase - Reversed", -2000.0, -10.0, 200.0)])
    found = leaks.build(TODAY)
    assert found["on_sold"] == 0 and found["moving"]["long"] == 1000 and found["sips"] == []


def test_units_from_before_the_statement_have_no_past_cost(two_plans):
    own([], open=100)
    found = leaks.build(TODAY)
    assert found["older_units"] and found["so_far"] == 0 and found["yearly"] > 0
    assert found["moving"] == {"funds": 0, "left_out": ["Test Flexi Cap Fund, Regular, Growth"]}


def test_a_wrong_match_is_not_compared(two_plans):
    with database.connect() as db:  # the direct plan's old prices belong to something else
        db.execute("UPDATE fund_navs SET nav = '60' WHERE code = 'D' AND day < '2024-01-01'")
    funds.add("R", 100, "2022-01-10")
    found = leaks.build(TODAY)
    assert found["holdings"][0]["plan"] == "unknown" and found["yearly"] == 0


def test_direct_plans_cost_nothing_extra(two_plans):
    funds.add("D", 100, "2022-01-10")
    found = leaks.build(TODAY)
    assert found["yearly"] == found["so_far"] == 0 and found["moving"] is None
    assert "no extra plan cost" in leo.money_leaks()["text"]


def test_tax_on_moving(two_plans):
    own([("31-Dec-2022", "Purchase", 100000.0, 2000.0, 50.0), ("10-Dec-2026", "Purchase", 19000.0, 100.0, 190.0)])
    m = leaks.build(TODAY)["moving"]
    assert (m["long"], m["short"]) == (300000, 1000)
    assert m["tax"] == (300000 - tax.tax_free_limit("2026-27")) * D("12.5") / 100 + 200
    assert m["months"] == 64  # 22075 of tax against 4200 a year, rounded up


def test_price_of_2018_and_locked_units(two_plans, monkeypatch):
    monkeypatch.setattr(funds, "_known", lambda isin: ("EQUITY", D(150)))
    lots = [["2016-01-05", D(10), D(500)], ["2025-01-05", D(10), D(1500)]]
    got = leaks._gains(lots, D(200), "INF", True, TODAY)
    assert got == {"short": 0, "long": 500, "locked_units": 10, "unknown": False}
    assert leaks._gains([["2016-01-05", D(10), None]], D(200), "INF", False, TODAY)["unknown"]


def test_what_a_gap_adds_up_to():
    assert float(leaks.later(1, D(1000), 10, 0)) == pytest.approx(1000 * (1.01 ** 10 - 1))
    assert leaks.later(0, D(1000), 10, 8) == 0


def test_same_job_and_behind(two_plans):
    old = {d: {} for d in ("2021-12-31", "2023-12-31")}
    more = []
    for n in range(9):
        more.append(listed(f"P{n}", f"Peer {n}", nav=200))
        for years, day in ((5, "2021-12-31"), (3, "2023-12-31")):
            old[day][f"P{n}"] = 200 / 1.12 ** years
    funds.save_list([*more, listed("L", "Slow Flexi Cap", nav=200)])
    with database.connect() as db:
        db.executemany("INSERT INTO fund_navs VALUES (?,?,?)", [
            *((c, day, str(v)) for day, navs in old.items() for c, v in navs.items()),
            ("L", "2021-12-31", str(200 / 1.05 ** 5)), ("L", "2023-12-31", str(200 / 1.05 ** 3))])
    for code in ("L", "P1", "R"):
        funds.add(code, 10)
    found = leaks.build(TODAY)
    assert [b["name"] for b in found["behind"]] == ["Slow Flexi Cap, Regular, Growth"]
    assert [round(p["own"]) for p in found["behind"][0]["periods"]] == [5, 5]
    assert found["same_kind"][0]["kind"] == "Flexi Cap" and len(found["same_kind"][0]["funds"]) == 3


def test_index_funds_are_grouped_by_index():
    hold = lambda name: {"name": name, "kind": "Index", "pair": (name, None), "value": D(1)}  # noqa: E731
    got = leaks._same_kind([hold("A Nifty 50 Index Fund"), hold("B NIFTY 50 Index"), hold("C Nifty Next 50 Index"),
                            hold("D Nifty 50 Equal Weight Index")])
    assert [(g["kind"], len(g["funds"])) for g in got] == [("Index funds on the Nifty 50", 2)]


def test_sips_charges_and_small_funds(two_plans):
    own([("10-Nov-2026", "SIP Purchase", 2000.0, 10.0, 200.0), ("10-Dec-2026", "SIP Purchase", 2500.0, 12.0, 200.0),
         ("10-Dec-2026", "*** Stamp Duty ***", 0.12, None, None)])
    found = leaks.build(TODAY)
    assert found["sips"][0]["running"] and found["sips"][0]["amount"] == 2500
    assert found["charges"]["stamp_duty_tax"] == D("0.12") and found["small"] == []
    own([("10-Nov-2022", "Purchase", 2000.0, 10.0, 200.0)])
    assert [h["last"] for h in leaks.build(TODAY)["small"]] == ["2022-11-10"]


# --- Around it ---

def test_backup_holds_funds_and_reads_older_backups(two_plans):
    own([("31-Dec-2022", "Purchase", 10000.0, 100.0, 100.0)])
    made = backup.make()
    funds.remove()
    assert not funds.holdings() and not funds.statement()
    assert backup.restore(made)["funds"] == 1 and funds.holdings()[0]["entries"][0]["units"] == 100
    assert funds.statement()["kind"] == "detailed" and backup.restore(made)["funds"] == 1
    older = json.loads(made)
    del older["tables"]["fund_holdings"], older["tables"]["fund_entries"]
    assert backup.read(json.dumps(older).encode())["holds"]["funds"] == 0


def test_api_and_excel(two_plans):
    api = TestClient(app, base_url="http://127.0.0.1")
    assert api.get("/funds/leaks").status_code == 404
    file = {"file": ("s.pdf", make([{**FUND, "rows": [("31-Dec-2022", "Purchase", 10000.0, 100.0, 100.0)]}]))}
    assert api.post("/funds/statement", files=file).json()["saved"] is False and not funds.holdings()
    assert api.post("/funds/statement", files=file, data={"dry_run": "false"}).json()["funds"][0]["entries"] == 1
    assert api.post("/funds", json={"code": "D", "units": "5"}).status_code == 201
    assert api.post("/funds", json={"code": "D", "units": "-5"}).status_code in (400, 422)
    assert api.get("/funds/search", params={"q": "flexi direct"}).json()[0]["code"] == "D"
    found = api.get("/funds/leaks").json()
    assert round(float(found["yearly"])) == 200 and len(found["holdings"]) == 2
    book = openpyxl.load_workbook(io.BytesIO(api.get("/funds/leaks.xlsx").content))
    assert book.sheetnames == ["Summary", "Funds"] and book["Funds"].max_row == 3
    assert api.delete(f"/funds/{found['holdings'][0]['id']}").status_code == 204
    assert api.delete("/funds/999").status_code == 404


def test_leo_answers(two_plans):
    assert "Import a statement" in leo.ask("How much do my mutual funds cost me?")["text"]
    funds.add("R", 100, "2022-12-31")
    answer = leo.ask("Are my regular plans leaking money?")
    assert "₹200 a year more" in answer["evidence"][0]["text"]


def test_page_from_empty_to_report(two_plans):
    page = str(config.ROOT / "app" / "screens" / "leaks_page.py")
    screen = AppTest.from_file(page, default_timeout=60).run()
    assert not screen.exception
    screen.text_input[1].set_value("flexi regular").run()
    next(t for t in screen.text_input if t.label == "Units").set_value("1,000")
    next(b for b in screen.button if b.label == "Add fund").click().run()
    assert not screen.exception and funds.holdings()[0]["units"] == 1000
    assert any("a year" in h.proto.body for h in screen.get("html"))
    screen = AppTest.from_file(page, default_timeout=60)
    screen.session_state["statement"] = cas.read(
        make([{**FUND, "rows": [("31-Dec-2022", "Purchase", 10000.0, 100.0, 100.0)]}]), "")
    screen.run()
    next(b for b in screen.button if b.label == "Save").click().run()
    assert not screen.exception and len(funds.holdings()) == 2
