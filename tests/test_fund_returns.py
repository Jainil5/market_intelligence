"""Mutual funds against the same money in the Nifty 50. All funds and prices are made up."""

from datetime import date, timedelta
from decimal import Decimal as D

import pytest
from streamlit.testing.v1 import AppTest

from engine import config, database, fund_returns, funds, market, portfolio
from leo import leo
from sources import amfi

END = date.today() - timedelta(days=2)  # where give_prices ends


def ago(days):
    return (END - timedelta(days=days)).isoformat()


@pytest.fixture
def world(monkeypatch, give_prices):
    """An index that rose from 100 to 200 in a straight line over 1000 days, and two funds at 30 today."""
    monkeypatch.setattr(funds, "latest", lambda *_: [])
    monkeypatch.setattr(market, "_history_since", lambda *_: None)
    line = [100 + n / 10 for n in range(1001)]
    give_prices("NIFTY50", line)
    give_prices("NIFTYBEES", [x / 10 for x in line])
    funds.save_list([amfi.Fund(code, f"Test {code}", "Direct Plan", "Growth", (f"INF{code}",), "Test House",
                               "Equity Schemes - Flexi Cap Fund", D(30), ago(0)) for code in "12"])


def own(*entries, code="1", units=None, start=1000, kind="detailed"):
    rows = [{"date": ago(d) if d is not None else "", "kind": k, "units": D(str(u)),
             "amount": None if a is None else D(str(a))} for d, k, u, a in entries]
    held = sum(r["units"] for r in rows) if units is None else D(str(units))
    funds.save_statement({"from": ago(start), "to": ago(0), "kind": kind, "holdings": [
        {"name": f"Test {code}", "isin": f"INF{code}", "code": code, "folio": "…1", "units": held, "nav": D(30),
         "nav_date": ago(0), "source": "statement", "entries": rows}]})


def test_the_same_money_on_the_same_days(world):
    own((1000, "purchase", 100, 1000), (500, "purchase_sip", 100, 1500), (0, "redemption", -150, -4500))
    r = fund_returns.against_nifty()
    assert (r["put_in"], r["gain"]) == (2500, 200 * 30 - 2500)
    assert r["nifty_gain"] == pytest.approx(D(1000) + D(1500) * 200 / 150 - 1500)  # doubled, and up a third
    assert r["with_dividends"] and r["until"] == ago(0) and r["yearly_pct"] > r["nifty_yearly_pct"] > 0


def test_selling_takes_the_oldest_units_out_of_the_index(world):
    own((1000, "purchase", 100, 1000), (500, "purchase", 100, 1500), (250, "redemption", -100, -2000))
    r = fund_returns.against_nifty()
    assert r["taken_out"] == 2000 and r["gain"] == 2000 + 3000 - 2500
    assert r["nifty_gain"] == pytest.approx(D(1750) + 2000 - 2500)


def test_reinvested_payouts_are_profit_and_cash_payouts_count(world):
    own((1000, "purchase", 100, 1000), (400, "dividend_reinvest", 10, 150), (300, "dividend_payout", 0, 200),
        (200, "stamp_duty_tax", 0, 5))
    r = fund_returns.against_nifty()
    assert (r["put_in"], r["dividends"], r["gain"]) == (1000, 200, 110 * 30 + 200 - 1000)


def test_a_bounced_instalment_never_happened(world):
    own((1000, "purchase", 100, 1000), (500, "purchase_sip", 50, 750), (498, "reversal", -50, -750))
    assert fund_returns.against_nifty()["put_in"] == 1000


def test_older_units_count_from_the_start_of_the_statement(world, monkeypatch):
    asked = []
    monkeypatch.setattr(config, "is_demo", lambda: False)
    monkeypatch.setattr(funds, "_last_try", {})
    monkeypatch.setattr(funds, "FULL_LIST", 1)
    monkeypatch.setattr(amfi, "on", lambda day: asked.append(day) or {"1": D(20)})
    own((None, "opening", 100, None), (100, "purchase", 10, 290), start=500)
    r = fund_returns.against_nifty()
    assert r["put_in"] == 2000 + 290 and r["since"] == ago(500) and fund_returns.FROM_START in r["notes"]
    fund_returns.against_nifty()
    assert len(asked) == 1


@pytest.mark.parametrize("entries, more, reason", [
    ([(None, "opening", 10, None)], {"kind": "summary"}, "buy date"),
    ([(900, "gift_in", 10, None)], {}, "paid"),
    ([(900, "purchase", 10, 100), (800, "gift_out", -10, None)], {}, "sold for"),
    ([(900, "purchase", 10, 100), (800, "redemption", -20, -300)], {"units": 0}, "More units"),
    ([(900, "purchase", 10, 100)], {"units": 15}, "add up")])
def test_a_gap_leaves_the_fund_out_with_the_reason(world, entries, more, reason):
    own(*entries, **more)
    r = fund_returns.against_nifty()
    assert r["funds"] == [] and reason in r["left_out"][0]["reason"]


def test_by_hand_and_two_folios_are_one_row(world):
    funds.add("1", "10", ago(1000), "100")
    funds.add("1", "10", ago(500), "150")
    funds.add("2", "10", ago(500))
    r = fund_returns.against_nifty()
    assert len(r["funds"]) == 1 and r["funds"][0]["put_in"] == 250
    assert "Test 2" in r["left_out"][0]["name"]


def test_page_and_leo(world, give_prices):
    own((1000, "purchase", 100, 1000))
    at = AppTest.from_file("../app/screens/portfolio.py", default_timeout=60)
    at.session_state["portfolio-tab-funds"] = "Against the Nifty 50"
    at.run()
    assert not at.exception and at.metric[2].value == "+₹2,000"
    text = leo.ask("Are my mutual funds beating the Nifty?")["text"]
    assert "₹2,000" in text and "₹1,000" in text
    give_prices("TCS", [100.0] * 900)
    portfolio.add(symbol="TCS", type="buy", quantity=1, price=100, date=ago(800))
    at = AppTest.from_file("../app/screens/portfolio.py", default_timeout=60)
    at.session_state["portfolio-tab"] = "Against the Nifty 50"
    at.session_state["nifty-what"] = "Mutual funds"
    at.run()
    assert not at.exception and at.metric[2].value == "+₹2,000"
    assert "mutual funds made" in leo.ask("How have I done against the Nifty?")["text"]


def test_nothing_yet():
    assert fund_returns.against_nifty()["funds"] == []
    assert database.rows("SELECT 1 FROM fund_days") == []
