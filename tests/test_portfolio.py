from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from brokers import csv_import
from engine import database, market, portfolio


def add(type="buy", quantity=10, price=100, date="2024-01-01", symbol="RELIANCE", **more):
    return portfolio.add(symbol=symbol, type=type, quantity=quantity, price=price, date=date, **more)


def test_example_from_the_plan(give_prices):
    add(price=3000)
    add(price=3400, date="2024-02-01")
    give_prices("RELIANCE", [3500, 3520])
    s = portfolio.summary()
    h = s["holdings"][0]
    assert (h["average_price"], h["cost"], h["value"]) == (3200, 64000, 70400)
    assert (h["paper_profit"], h["paper_profit_pct"], h["today_change"]) == (6400, 10, 400)
    assert s["total"]["value"] == 70400


def test_oldest_units_are_sold_first():
    add(price=100)
    add(price=200, date="2024-02-01")
    add("sell", 15, 300, "2024-03-01")
    p = portfolio.positions()[0]
    assert p["booked_profit"] == 10 * 200 + 5 * 100
    assert (p["quantity"], p["average_price"]) == (5, 200)


def test_bonus_and_split_keep_the_cost():
    add(price=100)
    add("bonus", 10, date="2024-02-01")
    add("split", 5, date="2024-03-01")
    p = portfolio.positions()[0]
    assert (p["quantity"], p["cost"], p["average_price"]) == (100, 1000, 10)


def test_decimals_are_exact():
    add(quantity="0.1", price="0.1", symbol="BTC")
    add(quantity="0.2", price="0.1", symbol="BTC")
    p = portfolio.positions()[0]
    assert (p["quantity"], p["cost"]) == (D("0.3"), D("0.03"))


def test_accounts_do_not_share_units():
    add(account="A")
    with pytest.raises(ValueError, match="only 0 held"):
        add("sell", 1, 100, "2024-02-01", account="B")
    assert len(portfolio.transactions()) == 1


def test_impossible_histories_are_refused():
    first = add()
    add("sell", 5, 120, "2024-02-01")
    with pytest.raises(ValueError, match="Cannot sell"):
        add("sell", 6, 120, "2024-03-01")
    with pytest.raises(ValueError, match="Cannot sell"):
        portfolio.delete(first["id"])
    assert len(portfolio.transactions()) == 2


@pytest.mark.parametrize("bad", [
    {"quantity": 0}, {"quantity": "abc"}, {"quantity": "NaN"}, {"quantity": -1}, {"price": 0}, {"symbol": "NOPE"},
    {"date": (date.today() + timedelta(days=1)).isoformat()}, {"date": "yesterday"}])
def test_bad_input_is_refused(bad):
    with pytest.raises(ValueError):
        add(**bad)
    assert portfolio.transactions() == []


def test_total_leaves_out_what_it_cannot_value(give_prices):
    add(quantity=1, price=100)
    add(quantity=1, price=50, symbol="AAPL")
    add(quantity=1, price=50, symbol="TCS")
    give_prices("RELIANCE", [100, 110])
    give_prices("AAPL", [60, 60])
    s = portfolio.summary()
    assert (s["total"]["value"], s["total"]["cost"]) == (110, 100)
    assert {m["symbol"] for m in s["not_in_total"]} == {"AAPL", "TCS"}
    market.save_usd_inr("2024-01-01", D("80"), "test")
    assert portfolio.summary()["total"]["value"] == 110 + 60 * 80


CSV = b"Symbol,Qty,Avg. Cost,Trade Date,Trade_Type\n" b"RELIANCE-EQ,10,\"3,000\",05/03/2024,buy\n" \
      b"RELIANCE,4,3100,2024-04-01,SELL\n"


def test_import_twice_does_not_double():
    assert csv_import.load(CSV, "a.csv", dry_run=True)["added"] == 2
    assert portfolio.transactions() == []
    assert csv_import.load(CSV, "a.csv")["added"] == 2
    assert csv_import.load(CSV, "a.csv") == {"added": 0, "skipped_duplicates": 2, "dry_run": False}
    assert portfolio.transactions()[0]["date"] == "2024-03-05"
    assert portfolio.positions()[0]["quantity"] == 6


def test_two_equal_trades_in_one_file_both_count():
    csv_import.load(b"symbol,quantity,price,date\nTCS,1,10,2024-01-01\nTCS,1,10,2024-01-01\n", "a.csv")
    assert portfolio.positions()[0]["quantity"] == 2


@pytest.mark.parametrize("rows,problem", [
    (b"symbol,quantity,price,date\nTCS,1,10,2024-01-01\nNOPE,1,10,2024-01-01\n", "Row 3"),
    (b"symbol,quantity,price,date\nTCS,1,,2024-01-01\n", "Price is missing"),
    (b"symbol,quantity,price,date,type\nTCS,5,10,2024-01-01,sell\n", "Cannot sell"),
    (b"symbol,quantity,price\nTCS,5,10\n", "Missing column"),
    (b"", "Could not read")])
def test_one_bad_row_imports_nothing(rows, problem):
    with pytest.raises(csv_import.ImportProblem, match=problem):
        csv_import.load(rows, "a.csv")
    assert portfolio.transactions() == []


def test_excel_import():
    import io

    import pandas as pd
    out = io.BytesIO()
    pd.DataFrame({"Symbol": ["TCS"], "Quantity": [3], "Price": [10.5], "Date": [pd.Timestamp("2024-03-05")]}
                 ).to_excel(out, index=False)
    csv_import.load(out.getvalue(), "a.xlsx")
    t = portfolio.transactions()[0]
    assert (t["date"], D(t["price"]), D(t["quantity"])) == ("2024-03-05", D("10.5"), 3)


def test_jobs_run_one_at_a_time():
    run = database.start_job("prices")
    with pytest.raises(database.AlreadyRunning):
        database.start_job("prices")
    database.finish_job(run, "done")
    database.start_job("prices")
