from datetime import date
from decimal import Decimal

import pytest

from engine import database, portfolio, taxwatch

TODAY = date(2027, 2, 20)


@pytest.fixture(autouse=True)
def price(monkeypatch):
    prices = {"TCS": 200, "INFY": 50}
    monkeypatch.setattr(taxwatch.market, "quote", lambda s: {"price": Decimal(prices[s])} if s in prices else None)
    return prices


def buy(symbol, quantity, at, on, kind="buy", **more):
    portfolio.add(symbol=symbol, type=kind, quantity=quantity, price=at, date=on, **more)


@pytest.mark.parametrize("bought, first", [("2026-03-01", "2027-03-02"), ("2024-02-29", "2025-03-01"),
                                           ("2023-02-28", "2024-02-29"), ("2023-03-01", "2024-03-02")])
def test_the_first_long_term_day(bought, first):
    assert taxwatch.long_from(bought) == first


def test_shares_that_turn_long_term():
    buy("TCS", 100, 100, "2026-03-01")
    buy("TCS", 10, 100, "2026-12-01")  # too far away
    found = taxwatch.build(TODAY)
    [t] = found["turning_long"]
    assert (t["long_from"], t["days"], t["gain"]) == ("2027-03-02", 10, 10000)
    assert (t["tax_before"], t["tax_from_then"], t["difference"]) == (2000, 1250, 750)
    assert [d["key"] for d in taxwatch.due(found)] == ["long:TCS:2027-03-02"]


def test_the_unused_limit():
    buy("TCS", 2000, 100, "2024-08-01")
    found = taxwatch.build(TODAY)
    assert (found["limit_left"], found["long_on_paper"], found["limit_worth"]) == (125000, 200000, 15625)
    buy("TCS", 1000, 200, "2026-12-20", "sell")
    found = taxwatch.build(TODAY)
    assert (found["limit_left"], found["long_on_paper"], found["limit_worth"]) == (25000, 100000, 3125)
    assert not found["tax_so_far"]


def test_a_loss_needs_the_older_shares_sold_first():
    buy("TCS", 100, 50, "2026-06-01")
    buy("TCS", 100, 200, "2026-12-20", "sell")  # a short-term gain of 15,000
    buy("INFY", 100, 100, "2026-08-01")  # a loss of 5,000 on paper
    found = taxwatch.build(TODAY)
    [x] = found["losses"]
    assert (found["tax_so_far"], x["symbol"], x["short"], x["less_tax"]) == (3000, "INFY", -5000, 1000)
    buy("INFY", 100, 10, "2026-07-01")  # older, with a gain of 4,000 that comes first
    [x] = taxwatch.build(TODAY)["losses"]
    assert (x["units"], x["short"], x["less_tax"]) == (200, -1000, 200)


@pytest.mark.parametrize("short, long, tax", [
    (1000, 0, 200), (0, 125000, 0), (0, 225000, 12500), (-25000, 225000, 9375), (1000, -500, 200), (-5, -5, 0)])
def test_tax_at_the_plain_rates(short, long, tax):
    assert taxwatch._tax(Decimal(short), Decimal(long), Decimal(125000), "2027-02-20") == tax


def test_dates_and_advance_tax():
    buy("TCS", 100, 50, "2026-06-01")
    buy("TCS", 100, 200, "2026-12-20", "sell")
    assert [d["date"] for d in taxwatch.dates(date(2026, 12, 16))[:3]] == ["2027-03-15", "2027-03-31", "2027-06-15"]
    assert taxwatch.dates(date(2026, 12, 15))[0]["date"] == "2026-12-15"
    assert [d["key"] for d in taxwatch.due(taxwatch.build(date(2027, 3, 10)))] == ["advance:2027-03-15"]
    assert taxwatch.due(taxwatch.build(date(2027, 2, 28))) == []


def test_what_cannot_be_worked_out_is_named():
    buy("SBIN", 1, 100, "2026-01-01")
    with database.connect() as db:
        portfolio.insert(db, symbol="TCS", type="buy", quantity=1, price=100, date="2026-01-01", source="zerodha")
    found = taxwatch.build(TODAY)
    assert {x["symbol"]: x["reason"][:6] for x in found["left_out"]} == {"SBIN": "No pri", "TCS": "Loaded"}
    assert found["owns_shares"] and not found["turning_long"]
    assert not taxwatch.build(date(2020, 1, 1))["losses"]
