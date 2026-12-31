"""Mutual funds next to shares in one total. All funds and prices are made up."""

from datetime import date
from decimal import Decimal as D

import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from api.main import app
from engine import config, database, funds, portfolio, wealth
from leo import briefs
from sources import amfi
from sources.base import SourceError

FRIDAY, MONDAY = "2026-12-25", "2026-12-28"


def fund(code, nav, day=MONDAY, kind="Equity Schemes - Flexi Cap Fund", name="Test Flexi"):
    return amfi.Fund(code, f"{name} {code}", "Direct Plan", "Growth", (f"INF{code}",), "Test House", kind, D(nav), day)


@pytest.fixture
def listed(monkeypatch):
    monkeypatch.setattr(funds, "latest", lambda *_: [])
    funds.save_list([fund("1", "110"), fund("2", "50"), fund("3", "20", kind="Other Scheme - Other ETFs", name="ETF")])


def before(*rows):
    with database.connect() as db:
        db.executemany("INSERT INTO fund_days VALUES (?,?,?)", rows)


def test_shares_and_funds_in_one_total(listed, give_prices):
    give_prices("RELIANCE", [100, 120])
    portfolio.add(symbol="RELIANCE", type="buy", quantity=10, price=100, date="2024-01-01")
    funds.add("1", "10", "2025-01-01", "1000")
    before(("1", FRIDAY, "100"))
    w = wealth.build()
    assert (w["shares"]["value"], w["mutual_funds"]["value"], w["total"]["value"]) == (1200, 1100, 2300)
    assert (w["total"]["cost"], w["total"]["paper_profit"], w["total"]["paper_profit_pct"]) == (2000, 300, 15)
    assert w["mutual_funds"]["change"] == 100 and w["mutual_funds"]["change_date"] == MONDAY
    assert w["total"]["today_change"] == w["shares"]["today_change"] + 100
    assert portfolio.summary()["total"]["value"] == 1200  # comparisons with the index still see shares only


def test_no_funds_changes_nothing(give_prices):
    give_prices("RELIANCE", [100, 120])
    portfolio.add(symbol="RELIANCE", type="buy", quantity=10, price=100, date="2024-01-01")
    w = wealth.build()
    assert w["mutual_funds"] is None and w["total"] == portfolio.summary()["total"]


def test_unknown_cost_is_not_a_profit(listed):
    funds.add("1", "10", "2025-01-01", "1000")
    funds.add("2", "10")
    f = wealth.mutual_funds()
    assert (f["value"], f["cost"], f["paper_profit"]) == (1600, 1000, 100)
    assert f["no_cost"] == [funds.find(code="2")["name"]] and f["funds"][1]["paper_profit"] is None


def test_an_etf_is_not_counted_twice(listed):
    funds.add("3", "10", "2025-01-01", "100")
    f = wealth.mutual_funds()
    assert f["value"] == 0 and "like a share" in f["not_in_total"][0]["reason"]


def test_change_leaves_out_new_units_and_old_prices(listed):
    funds.add("1", "10", MONDAY, "1100")
    funds.add("2", "10", "2025-01-01", "400")
    before(("1", FRIDAY, "100"), ("2", "2026-12-15", "10"))  # the second is two weeks back: not one day
    f = wealth.mutual_funds()
    assert [r["change"] for r in f["funds"]] == [0, None]


def test_the_day_before_is_fetched_over_a_holiday(monkeypatch):
    asked = []

    def on(day):
        asked.append(day.isoformat())
        return {} if day.isoformat() == FRIDAY else {"1": D("99"), **{f"x{n}": D(1) for n in range(funds.FULL_LIST)}}

    monkeypatch.setattr(config, "is_demo", lambda: False)
    monkeypatch.setattr(funds, "_last_try", {})
    monkeypatch.setattr(amfi, "latest", lambda: [fund("1", "110")])
    monkeypatch.setattr(amfi, "on", on)
    funds.save_list([fund("1", "110")])
    funds.add("1", "10")
    assert funds.latest() == [] and asked == [FRIDAY, "2026-12-24"]
    assert funds.day_before() == {"1": {"day": "2026-12-24", "nav": D("99")}}
    funds.latest()
    assert len(asked) == 2  # known now

    funds._last_try.clear()
    with database.connect() as db:
        db.execute("DELETE FROM fund_days")
    monkeypatch.setattr(amfi, "on", lambda day: (_ for _ in ()).throw(SourceError("AMFI is down")))
    assert "AMFI is down" in funds.latest()[0]


def test_amount_paid_is_checked(listed):
    for bad in ("-5", "abc", "NaN"):
        with pytest.raises(ValueError):
            funds.add("1", "10", "2025-01-01", bad)


def test_brief_and_api(listed, give_prices):
    funds.add("1", "10", "2025-01-01", "1000")
    assert "₹1,100, with ₹1,100 of it in mutual funds" in briefs.morning(date(2026, 12, 29))
    give_prices("RELIANCE", [100, 120])
    portfolio.add(symbol="RELIANCE", type="buy", quantity=10, price=100, date="2024-01-01")
    assert "₹2,300, with ₹1,100" in briefs.morning(date(2026, 12, 29))
    got = TestClient(app, base_url="http://127.0.0.1").get("/portfolio").json()
    assert D(got["total"]["value"]) == 1200 and D(got["with_mutual_funds"]["value"]) == 2300
    assert got["mutual_funds"]["funds"][0]["units"]


@pytest.mark.parametrize("page", ["portfolio", "today"])
def test_pages_with_only_funds(listed, page):
    funds.add("1", "10", "2025-01-01", "1000")
    at = AppTest.from_file(f"../app/screens/{page}.py", default_timeout=60).run()
    assert not at.exception
    text = " ".join(str(e.value) for e in [*at.markdown, *at.caption, *at.get("html")])
    assert "Mutual funds" in text
