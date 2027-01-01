"""What a shock might do to the holdings, and how a price behaved in the past."""

import random

import pandas as pd
import pytest

from engine import database, habits, outside, portfolio, whatif
from leo import leo
from tests.conftest import day

DAYS = 900


def walk(seed: int, size: float = .01) -> list[float]:
    pick = random.Random(seed)
    return [pick.gauss(0, size) for _ in range(DAYS)]


def prices(steps: list[float], start: float = 100) -> list[float]:
    line = [start]
    for s in steps[1:]:
        line.append(line[-1] * (1 + s))
    return line


@pytest.fixture
def world(give_prices, monkeypatch):
    """TCS moves twice as far as the Nifty and with the dollar. AAPL moves as the S&P 500 does."""
    india, us, dollar, oil = walk(1), walk(2), walk(3, .004), walk(4, .02)
    give_prices("NIFTY50", prices(india))
    give_prices("SP500", prices(us))
    give_prices("TCS", prices([2 * a + .5 * b for a, b in zip(india, dollar, strict=True)]))
    give_prices("AAPL", prices(us))
    days = [day(DAYS + 1 - i) for i in range(DAYS)]
    lines = {"usdinr": prices(dollar, 85), "oil": prices(oil, 80)}
    monkeypatch.setattr(outside, "history", lambda key: ([list(p) for p in zip(days, lines[key], strict=True)], None))
    with database.connect() as db:
        db.execute("INSERT INTO fx_rates VALUES ('USDINR', ?, '80', 'test')", (day(2),))


def own(symbol, quantity=10):
    portfolio.add(symbol=symbol, type="buy", quantity=quantity, price=100, date="2025-01-02")


def one(found, symbol):
    return next(h for h in found["holdings"] if h["symbol"] == symbol)


def test_links_are_found(world):
    own("TCS")
    h = one(whatif.build({"india": -20}), "TCS")
    assert h["links"]["india"] == pytest.approx(2, abs=.1) and h["links"]["dollar"] == pytest.approx(.5, abs=.15)
    assert h["change_pct"] == pytest.approx(-40, abs=2) and h["explained_pct"] > 95
    assert h["amount"] == pytest.approx(h["value"] * h["change_pct"] / 100)


def test_dollar_holdings_follow_their_own_market_and_the_rate(world):
    own("AAPL")
    found = whatif.build({"india": -50, "us": -10, "dollar": 10})
    h = one(found, "AAPL")
    assert h["change_pct"] == pytest.approx((.9 * 1.1 - 1) * 100, abs=.5)  # the Nifty plays no part
    assert found["no_link"] == ["Indian market (Nifty 50)"]


def test_nobody_loses_more_than_everything(world):
    own("TCS")
    assert whatif.build({"india": -60})["change_pct"] == -100


def test_one_stock_by_itself_and_one_too_new(world, give_prices):
    own("TCS")
    give_prices("INFY", [100.0] * 30)
    own("INFY")
    found = whatif.build({"india": -10}, "tcs", -30)
    assert one(found, "TCS")["change_pct"] == pytest.approx(-30)
    assert one(found, "INFY")["change_pct"] == pytest.approx(-10)
    assert found["assumed"] == ["Infosys Ltd."] and "Tata Consultancy" in whatif.words(found)


def test_what_is_refused(world):
    own("TCS")
    for moves, stock in (({}, None), ({"gold": 5}, None), ({"india": -90}, None), ({"india": -5}, "AAPL")):
        with pytest.raises(ValueError):
            whatif.build(moves, stock)


def test_without_outside_prices_it_says_so(world, monkeypatch):
    monkeypatch.setattr(outside, "history", lambda key: ([], "offline"))
    own("TCS")
    found = whatif.build({"oil": 30})
    assert found["missing"] == ["Oil price (Brent)"] and found["amount"] == 0
    assert "no price history" in leo.what_if("What if oil rises 30%?")["text"]


@pytest.mark.parametrize("question,moves", [
    ("What if the market falls 20%?", {"india": -20}), ("What happens if the rupee weakens 10%?", {"dollar": 10}),
    ("What if oil jumps 40%?", {"oil": 40}), ("What if the US market crashes?", {"us": -20}),
    ("What would happen to us if the dollar drops 5%", {"dollar": -5})])
def test_leo_reads_the_shock(world, monkeypatch, question, moves):
    own("TCS")
    asked, real = [], whatif.build
    monkeypatch.setattr(whatif, "build", lambda m: asked.append(m) or real(m))
    answer = leo.ask(question)
    assert asked == [moves] and "two years" in answer["text"]


# --- Price habits ---

def line(values):
    return pd.Series(values, index=[day(len(values) - i) for i in range(len(values))], dtype=float)


def test_falls_end_at_the_old_high():
    close = line([100, 90, 70, 85, 100, 110, 104, 80, 90])
    deep, second = habits.falls(close)
    assert (deep["from"], deep["low"], deep["back"]) == (day(9), day(7), day(5)) and deep["pct"] == pytest.approx(-30)
    assert deep["days_down"] == 2 and deep["days_back"] == 2
    assert second["back"] is None and second["pct"] == pytest.approx((80 / 110 - 1) * 100)
    assert habits.falls(line([100, 95, 101])) == []


def test_keeping_it_for_a_while():
    up = habits.held(line([100 + i for i in range(600)]))
    assert [h["name"] for h in up] == ["3 months", "1 year"]  # too short for two and three years
    assert all(h["lost_pct"] == 0 and h["worst_pct"] > 0 for h in up)
    assert habits.held(line([700 - i for i in range(600)]))[0]["lost_pct"] == 100
    assert [habits.often(p) for p in (0, .4, 37, 99.8, 100)] == [
        "never", "less than 1% of the time", "37% of the time", "more than 99% of the time", "always"]


def test_good_and_bad_weeks(world):
    m = habits.build("TCS")["market"]
    assert m["own_down_pct"] == pytest.approx(2 * m["market_down_pct"], rel=.15) and m["own_up_pct"] > 0
    assert habits.build("NIFTY50")["market"] is None  # an index is not compared with itself
    assert "Dividends are not counted" in leo.ask("What were the worst falls of TCS?")["text"]


def test_too_few_prices(give_prices):
    give_prices("TCS", [100.0] * 20)
    assert habits.build("TCS")["since"] is None and habits.lines(habits.build("TCS")) == []
