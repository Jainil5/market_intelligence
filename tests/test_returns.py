from datetime import date
from decimal import Decimal as D
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from brokers import csv_import, tradebook, zerodha
from engine import database, market, portfolio, returns
from leo import leo
from sources import yahoo
from sources.base import SourceError
from tests.conftest import day

HEAD = "symbol,isin,trade_date,exchange,segment,series,trade_type,auction,quantity,price,trade_id,order_id," \
       "order_execution_time\n"
PAGE = Path(__file__).parent.parent / "app" / "screens" / "portfolio.py"


def trade(symbol, kind, quantity, price, ago, number, isin="", segment="EQ"):
    return f"{symbol},{isin},{day(ago)},NSE,{segment},EQ,{kind},false,{quantity}.000000,{price}.000000,{number},9," \
           f"{day(ago)}T10:00:00\n"


def book(*trades) -> tuple[bytes, str]:
    return (HEAD + "".join(trades)).encode(), "tradebook-AB1234-EQ.csv"


@pytest.fixture(autouse=True)
def splits(monkeypatch):
    known = {}
    monkeypatch.setattr(yahoo, "splits", lambda address, days: known.get(address, []))
    return known


# --- The comparison ---

def test_same_money_same_days(give_prices):
    """The index doubled while TCS went up by half, and then a sale."""
    give_prices("NIFTY50", [100.0] * 400 + [150.0] * 100 + [200.0] * 300)
    give_prices("TCS", [10.0] * 799 + [15.0])
    portfolio.add(symbol="TCS", type="buy", quantity=100, price=10, date=day(730))
    portfolio.add(symbol="TCS", type="sell", quantity=40, price=12, date=day(365))
    r = returns.against_nifty()
    assert (r["put_in"], r["taken_out"], r["value"], r["gain"]) == (1000, 480, 900, 380)
    # 40 units: 400 in, sold when the index was at 150. 60 units: 600 in, now at 200.
    assert market.quote("NIFTY50")["price"] == 200 and r["nifty_gain"] == 40 * 10 * D("1.5") + 600 * 2 - 1000
    assert r["ahead_by"] == r["gain"] - r["nifty_gain"]
    total = portfolio.summary()["total"]
    assert r["gain"] == total["paper_profit"] + total["booked_profit"]


def test_yearly_rate_matches_a_known_answer():
    today = date(2026, 1, 1)
    assert returns.yearly({"2024-01-02": D(-100)}, D(121), today) == pytest.approx(10, abs=.01)
    # Microsoft's own example for XIRR: 37.34%
    flows = {"2008-01-01": D(-10000), "2008-03-01": D(2750), "2008-10-30": D(4250), "2009-02-15": D(3250),
             "2009-04-01": D(2750)}
    assert returns.yearly(flows, D(0), date(2009, 4, 1)) == pytest.approx(37.34, abs=.01)
    assert returns.yearly({"2024-01-02": D(-100)}, D(50), today) == pytest.approx(-29.29, abs=.01)
    assert returns.yearly({"2024-01-02": D(-100)}, D(100), today) == pytest.approx(0, abs=1e-6)
    assert returns.yearly({"2024-01-02": D(-100)}, D(0), today) is None
    assert returns.yearly({"2023-01-02": D(-100), "2024-01-02": D(230)}, D(-132), date(2025, 1, 1)) is None


def test_buying_the_index_itself_is_a_tie(give_prices):
    give_prices("NIFTY50", [100.0 + i / 10 for i in range(800)])
    for ago, units in ((700, 3), (500, 2), (90, 4)):
        close = next(c for c in market.candles("NIFTY50").itertuples() if c.date == day(ago)).close
        portfolio.add(symbol="NIFTY50", type="buy", quantity=units, price=close, date=day(ago))
    r = returns.against_nifty()
    assert abs(r["ahead_by"]) < D("0.0001") and r["yearly_pct"] == pytest.approx(r["nifty_yearly_pct"], abs=1e-6)


def test_dollars_use_the_rate_of_each_day(give_prices):
    give_prices("NIFTY50", [100.0] * 800)
    give_prices("AAPL", [10.0] * 800)
    portfolio.add(symbol="AAPL", type="buy", quantity=1, price=10, date=day(400))
    assert "USD to INR" in returns.against_nifty()["left_out"][0]["reason"]
    market.save_usd_inr(day(401), D(80), "test")
    market.save_usd_inr(day(1), D(90), "test")
    r = returns.against_nifty()
    assert (r["put_in"], r["value"], r["gain"], r["nifty_gain"]) == (800, 900, 100, 0)


def test_what_is_missing_is_named_not_guessed(give_prices):
    give_prices("NIFTY50", [100.0] * 100)
    give_prices("ITC", [10.0] * 100)
    give_prices("TCS", [10.0] * 100)
    portfolio.add(symbol="ITC", type="buy", quantity=1, price=10, date=day(50))
    portfolio.add(symbol="TCS", type="buy", quantity=1, price=10, date=day(300))  # before the index prices start
    portfolio.add(symbol="INFY", type="buy", quantity=1, price=10, date=day(50))  # no price
    zerodha.save({"SBIN": {"quantity": D(5), "price": D(10), "exchange": "NSE"}})
    give_prices("SBIN", [10.0] * 100)
    r = returns.against_nifty()
    assert [s["symbol"] for s in r["stocks"]] == ["ITC"] and r["too_short"] and r["yearly_pct"] is None
    assert {s["symbol"] for s in r["left_out"]} == {"TCS", "INFY", "SBIN"}


def test_older_index_prices_are_fetched_when_needed(give_prices, monkeypatch):
    give_prices("NIFTY50", [100.0] * 50)
    asked = []

    def history(address, days):
        import pandas as pd
        asked.append((address, days))
        return pd.DataFrame({"date": [day(i) for i in range(days, 1, -1)], **dict.fromkeys(
            ("open", "high", "low", "close", "volume"), 50.0)}), ()
    monkeypatch.setattr(yahoo, "history", history)
    market.history_since(day(500), True)
    market.history_since(day(500), True)
    assert [a for a, _ in asked] == ["^NSEI", "NIFTYBEES.NS", "INR=X"] and asked[0][1] >= 500
    assert database.rows("SELECT MIN(date) AS d FROM candles")[0]["d"] < day(500)
    assert market.usd_inr()["rate"] == 50


# --- Dividends ---

@pytest.fixture
def with_fund(give_prices):
    """An index that goes nowhere, and its fund, which gains 10% a year from dividends it keeps."""
    give_prices("NIFTY50", [100.0] * 800)
    give_prices("NIFTYBEES", [1.1 ** (i / 365) for i in range(800)])
    give_prices("TCS", [100.0] * 800)
    market._last_try.update(dict.fromkeys(("actions:TCS", "actions:ITC", "USDINR"), float("inf")))


def test_dividends_count_on_both_sides(with_fund):
    market.save_actions("TCS", day(1000), [(day(900), "dividend", 50.0), (day(400), "dividend", 7.0),
                                           (day(100), "dividend", 5.0)], "test")
    portfolio.add(symbol="TCS", type="buy", quantity=10, price=100, date=day(732))
    portfolio.add(symbol="TCS", type="sell", quantity=4, price=100, date=day(100))  # still gets that day's dividend
    r = returns.against_nifty()
    assert (r["with_dividends"], r["dividends"], r["gain"]) == (True, 120, 120)
    held, sold = 600 * 1.1 ** (730 / 365), 400 * 1.1 ** (632 / 365)
    assert float(r["nifty_gain"]) == pytest.approx(held + sold - 1000, rel=.01)
    assert r["nifty_yearly_pct"] == pytest.approx(10, abs=.3)
    d = returns.dividends()
    assert (d["total"], d["past_year"], len(d["payments"])) == (120, 50, 2)
    assert "₹120" in leo.ask("What dividends did I get?")["evidence"][0]["text"]


def test_buying_on_the_ex_dividend_day_is_too_late(with_fund):
    market.save_actions("TCS", day(1000), [(day(400), "dividend", 7.0)], "test")
    portfolio.add(symbol="TCS", type="buy", quantity=10, price=100, date=day(400))
    assert returns.dividends()["total"] == 0


def test_without_the_fund_dividends_are_left_out_on_both_sides(give_prices):
    give_prices("NIFTY50", [100.0] * 800)
    give_prices("TCS", [100.0] * 800)
    market.save_actions("TCS", day(1000), [(day(400), "dividend", 7.0)], "test")
    portfolio.add(symbol="TCS", type="buy", quantity=10, price=100, date=day(732))
    r = returns.against_nifty()
    assert (r["with_dividends"], r["gain"], r["nifty_gain"]) == (False, 0, 0)
    assert returns.WITHOUT_DIVIDENDS in r["notes"]


def test_unknown_dividends_are_said(with_fund):
    portfolio.add(symbol="TCS", type="buy", quantity=1, price=100, date=day(732))
    assert returns.against_nifty()["unknown_dividends"] == ["TCS"]


def test_a_dividend_before_a_split(with_fund, give_prices):
    """10 shares got 20 each. Then one share became two, and Yahoo halved both the old prices and the old dividend."""
    chart = {"events": {"dividends": {"a": {"date": 1700000000, "amount": 10.0}},
                        "splits": {"b": {"date": 1710000000, "numerator": 2.0, "denominator": 1.0}}}}
    assert yahoo._actions("X", chart) == [("2023-11-14", "dividend", 20.0), ("2024-03-09", "split", 2.0)]
    give_prices("ITC", [50.0] * 800)
    market.save_actions("ITC", day(1000), [(day(400), "dividend", 20.0), (day(200), "split", 2.0)], "test")
    portfolio.add(symbol="ITC", type="buy", quantity=10, price=100, date=day(700))
    portfolio.add(symbol="ITC", type="split", quantity=2, date=day(200))
    r = returns.against_nifty()
    assert (r["dividends"], r["value"], r["gain"]) == (200, 1000, 200)
    assert {d["yours"] for d in returns.history()["days"]} == {1000.0, 1200.0}  # no jump on the day of the split


def test_the_chart_ends_at_the_totals(with_fund, give_prices):
    give_prices("ITC", [100.0 + i / 10 for i in range(800)])
    market.save_actions("ITC", day(1000), [(day(300), "dividend", 3.0)], "test")
    market.save_actions("TCS", day(1000), [], "test")
    portfolio.add(symbol="ITC", type="buy", quantity=10, price=110, date=day(700))
    portfolio.add(symbol="ITC", type="sell", quantity=4, price=150, date=day(250))
    portfolio.add(symbol="TCS", type="buy", quantity=3, price=90, date=day(500))
    r, last = returns.against_nifty(), returns.history()["days"][-1]
    assert last["put_in"] == float(r["put_in"])
    assert last["yours"] - last["put_in"] == pytest.approx(float(r["gain"]), abs=.05)
    assert last["nifty"] - last["put_in"] == pytest.approx(float(r["nifty_gain"]), abs=.05)


# --- The tradebook ---

def test_every_year_together_in_any_order():
    old, new = book(trade("TCS", "buy", 10, 100, 700, 1)), book(trade("TCS", "sell", 4, 150, 100, 2))
    found = tradebook.plan([new, old])
    assert portfolio.transactions() == [] and found["left_out"] == []
    assert tradebook.save(found) == {"stocks": 1, "new": 2}
    assert tradebook.save(tradebook.plan([old, new])) == {"stocks": 1, "new": 0}
    more = book(trade("TCS", "buy", 1, 160, 50, 3))
    assert tradebook.save(tradebook.plan([more]))["new"] == 1  # earlier files are not needed again
    [p] = portfolio.positions()
    assert (p["quantity"], p["booked_profit"], p["accounts"]) == (7, 200, ["Zerodha"])
    assert "earlier years" in tradebook.plan([book(trade("ITC", "sell", 1, 9, 9, 7))])["left_out"][0]["reason"]


def test_trades_replace_the_undated_holding_only_when_they_agree():
    price = {"price": D(100), "exchange": "NSE"}
    zerodha.save({"TCS": {"quantity": D(10), **price}, "ITC": {"quantity": D(10), **price}})
    found = tradebook.plan([book(trade("TCS", "buy", 10, 90, 700, 1), trade("ITC", "buy", 7, 90, 700, 2),
                                 trade("SBIN", "buy", 5, 90, 700, 3), trade("INFY", "buy", 5, 90, 700, 4),
                                 trade("INFY", "sell", 5, 95, 600, 5))])
    assert [s["symbol"] for s in found["stocks"]] == ["INFY", "TCS"]
    assert {s["symbol"]: s["reason"][:22] for s in found["left_out"]} == {
        "ITC": "Your trades add up to ", "SBIN": "Your trades say you ho"}
    tradebook.save(found)
    held = {p["symbol"]: p["quantity"] for p in portfolio.positions()}
    assert held == {"TCS": 10, "ITC": 10, "INFY": 0}
    # The next sync points out what changed since, and leaves out what the trades already cover.
    [itc, tcs] = zerodha.compare({s: {"quantity": D(12), **price} for s in ("TCS", "ITC")})
    assert (tcs["elsewhere"], tcs["imported"], itc["elsewhere"], itc["imported"]) == (["Zerodha"], 10, [], 0)


def test_splits_and_bonuses_are_added(splits):
    splits["TCS.NS"] = [(day(900), 10.0), (day(500), 2.0), (day(300), 1.5), (day(200), 1.0493)]
    found = tradebook.plan([book(trade("TCS", "buy", 5, 100, 700, 1), trade("TCS", "sell", 15, 90, 100, 2))])
    [s] = found["stocks"]
    assert s["held"] == 0 and len(s["splits"]) == 2  # 5, then 10, then 15
    tradebook.save(found)
    assert portfolio.positions()[0]["booked_profit"] == 15 * 90 - 500
    # Half shares are paid in cash: 3 held, 1 for 2, gives 1.
    splits["ITC.NS"] = [(day(300), 1.5)]
    assert tradebook.plan([book(trade("ITC", "buy", 3, 100, 700, 1))])["stocks"][0]["held"] == 4


def test_no_answer_about_splits(monkeypatch):
    def down(*_):
        raise SourceError("down")
    monkeypatch.setattr(yahoo, "splits", down)
    file = book(trade("TCS", "buy", 5, 100, 700, 1), trade("ITC", "buy", 5, 100, 700, 2),
                trade("ITC", "sell", 5, 100, 600, 3))
    found = tradebook.plan([file])
    assert [s["symbol"] for s in found["stocks"]] == ["ITC"]
    assert "could not be looked up" in found["left_out"][0]["reason"]
    zerodha.save({"TCS": {"quantity": D(5), "price": D(100), "exchange": "NSE"}})
    assert len(tradebook.plan([file])["stocks"]) == 2  # Zerodha confirms the count


def test_a_shares_new_name_and_new_isin():
    found = tradebook.plan([book(
        trade("ZOMATO", "buy", 5, 100, 700, 1, "INE758T01015"), trade("OLDCO", "buy", 5, 10, 700, 2, "INE999Z01011"),
        trade("NEWCO", "sell", 5, 10, 600, 3, "INE999Z01029"))])
    assert {s["symbol"]: s["held"] for s in found["stocks"]} == {"ETERNAL": 5, "NEWCO": 0}
    tradebook.save(found)
    assert database.instrument("NEWCO")["yahoo"] == "NEWCO.NS"


def test_a_missing_ipo_can_be_typed_in(splits):
    file = book(trade("TCS", "sell", 5, 100, 100, 1))
    assert tradebook.plan([file])["stocks"] == []
    portfolio.add(symbol="TCS", type="buy", quantity=8, price=50, date=day(300), account="Zerodha")
    tradebook.save(tradebook.plan([file]))
    tradebook.save(tradebook.plan([file]))
    assert portfolio.positions()[0]["quantity"] == 3 and len(portfolio.transactions()) == 2


def test_other_files():
    futures = trade("NIFTY26JANFUT", "buy", 75, 100, 9, 1, segment="FO")
    assert tradebook.plan([book(futures, trade("TCS", "buy", 1, 1, 9, 2))])["skipped"] == 1
    for bad in (book(futures), (b"a,b\n1,2\n", "a.csv"), (b"\xff\xfe", "a.csv"), (b"", "a.xlsx"),
                book(trade("TCS", "gift", 1, 1, 9, 1)), book(trade("TCS", "buy", -1, 1, 9, 1))):
        with pytest.raises(csv_import.ImportProblem):
            tradebook.plan([bad])
    with pytest.raises(csv_import.ImportProblem, match="tradebook"):
        csv_import.load(*book(trade("TCS", "buy", 1, 1, 9, 1)))


def test_the_excel_file_with_lines_above_the_table():
    import io

    import pandas as pd
    rows = [["", "Client ID", "AB1234"], [""], ["", "Tradebook for Equity"], [""],
            ["", "Symbol", "ISIN", "Trade Date", "Exchange", "Segment", "Series", "Trade Type", "Auction", "Quantity",
             "Price", "Trade ID", "Order ID", "Order Execution Time"],
            ["", "TCS", "INE467B01029", day(9), "NSE", "EQ", "EQ", "buy", "false", 3, 10.5, "77", "8", ""]]
    out = io.BytesIO()
    pd.DataFrame(rows).to_excel(out, index=False, header=False)
    assert tradebook.plan([(out.getvalue(), "tradebook.xlsx")])["stocks"][0]["held"] == 3


# --- Where it is shown ---

def test_screen_and_leo(give_prices):
    give_prices("NIFTY50", [100.0] * 500 + [110.0] * 300)
    give_prices("TCS", [100.0] * 500 + [150.0] * 300)
    portfolio.add(symbol="TCS", type="buy", quantity=10, price=100, date=day(730))
    market._last_try["USDINR"] = float("inf")
    screen = AppTest.from_file(str(PAGE), default_timeout=60)
    screen.session_state["portfolio-tab"] = "Against the Nifty 50"
    screen.run()
    assert not screen.exception
    shown = {m.label: m.value for m in screen.metric}
    assert shown["Your return a year"] == "+22.5%" and shown["Nifty 50 a year, same money"] == "+4.9%"
    assert shown["Your profit"] == "+₹500" and shown["Nifty 50 profit, same money"] == "+₹100"
    answer = leo.ask("How do my returns compare with the Nifty?")
    assert leo.ask("Am I beating the Nifty?")["evidence"] == answer["evidence"]
    assert any("₹500" in e["text"] and "₹100" in e["text"] for e in answer["evidence"])


def test_review_screen(give_prices):
    screen = AppTest.from_file(str(PAGE), default_timeout=60)
    screen.session_state["trades"] = tradebook.plan([book(trade("TCS", "buy", 1, 1, 9, 1),
                                                          trade("ITC", "sell", 1, 1, 9, 2))])
    screen.run()
    assert not screen.exception and "do not add up: 1" in screen.warning[0].value
    screen.button(key="trades-save").click().run()
    assert not screen.exception and "Saved 1 new trades" in screen.success[0].value


def test_no_trades():
    assert returns.against_nifty()["stocks"] == []


def test_two_screens_at_once_both_get_the_dividends(with_fund, monkeypatch):
    import time
    from concurrent.futures import ThreadPoolExecutor
    del market._last_try["actions:TCS"]

    def slow(*_):
        time.sleep(.2)
        return [(day(400), "dividend", 7.0)]
    monkeypatch.setattr(yahoo, "actions", slow)
    portfolio.add(symbol="TCS", type="buy", quantity=10, price=100, date=day(732))
    with ThreadPoolExecutor(2) as pool:
        got = list(pool.map(lambda _: returns.dividends(), range(2)))
    assert [(g["total"], g["unknown"]) for g in got] == [(70, []), (70, [])]
