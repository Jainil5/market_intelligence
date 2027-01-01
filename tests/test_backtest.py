import json
import math

import pytest
from streamlit.testing.v1 import AppTest

from engine import backtest, database, market
from engine.config import ROOT


def prices(give_prices, symbol="TCS", days=700):
    """A price that swings up and down, so every rule trades."""
    closes = [100 + 30 * math.sin(i / 40) + i / 50 for i in range(days)]
    give_prices(symbol, closes)
    return closes


@pytest.fixture(autouse=True)
def known_dividends(monkeypatch):
    monkeypatch.setattr(market, "actions_since", lambda _: None)


def by_hand(symbol: str, own: list[bool], cost: float) -> float:
    """The same result worked out another way: one growth factor for each day."""
    bars = market.candles(symbol)
    o, c, total = list(bars["open"]), list(bars["close"]), 100_000.0
    for i in range(1, len(c)):
        had, has = i > 1 and own[i - 2], own[i - 1]
        total *= (o[i] / c[i - 1] * (1 - cost if not has else 1)) if had else 1
        total *= (c[i] / o[i] / (1 if had else 1 + cost)) if has else 1
    return total


@pytest.mark.parametrize("rule", list(backtest.RULES))
def test_the_result_agrees_with_another_way_of_working_it_out(give_prices, rule):
    prices(give_prices)
    with database.connect() as db:  # the open differs from the close
        db.execute("UPDATE candles SET open = open * (1 + (CAST(substr(date, 9) AS INTEGER) % 5 - 2) / 100.0)")
    r = backtest.run("TCS", rule)
    own = backtest._wanted(market.candles("TCS")["close"], rule, r["settings"])[0].tolist()
    first = [b for b in market.candles("TCS")["date"]].index(r["since"])
    own = [False] * first + own[first:]
    assert r["results"]["rule"]["became"] == pytest.approx(by_hand("TCS", own, 0.002), abs=1)
    assert r["trades_finished"] >= 1
    json.dumps(r)


def test_a_decision_is_carried_out_the_next_morning(give_prices):
    give_prices("TCS", [100.0] * 260 + [120.0] + [150.0] * 30)
    r = backtest.run("TCS", "breakout", {"high": 20, "low": 20}, 0)
    [trade] = r["trades"]
    assert trade["bought_at"] == 150 and trade["sold"] is None  # not 120, the close that gave the signal
    assert r["results"]["rule"]["became"] == 100_000 and r["results"]["hold"]["became"] == 150_000


def test_the_future_changes_nothing_before_it(give_prices):
    closes = prices(give_prices)
    before = backtest.run("TCS", "trend")["lines"]["rule"]
    with database.connect() as db:
        last = [r["date"] for r in db.execute("SELECT date FROM candles ORDER BY date DESC LIMIT 100")]
        db.execute("UPDATE candles SET open = open * 1.4, close = close * 1.4 WHERE date >= ?", (last[-1],))
    after = backtest.run("TCS", "trend")["lines"]["rule"]
    assert len(closes) == 700 and before[:-100] == after[:-100] and before != after


def test_costs_and_dividends(give_prices):
    give_prices("TCS", [100.0] * 600)
    days = list(market.candles("TCS")["date"])
    with database.connect() as db:
        db.execute("INSERT INTO actions_checked VALUES ('TCS', ?, ?)", (days[0], database.now()))
        db.execute("INSERT INTO actions VALUES ('TCS', ?, 'dividend', 10, 'test')", (days[-50],))
        db.execute("INSERT INTO actions VALUES ('TCS', ?, 'split', 2, 'test')", (days[-20],))
    r = backtest.run("TCS", "breakout", cost_pct=1)
    # 10 on an old share is 5 on one of today's: 5% on 100. Bought once, for 1% extra.
    assert r["results"]["hold"]["became"] == round(100_000 / 1.01 * 1.05)
    assert r["results"]["rule"]["became"] == 100_000 and not r["trades"]


def test_a_missed_split_is_not_a_loss(give_prices):
    give_prices("TCS", [400.0] * 300 + [100.0] * 400)
    r = backtest.run("TCS", "breakout")
    assert r["since"] > market.candles("TCS")["date"][300] and "-75%" in r["notes"][0]
    assert r["results"]["hold"]["biggest_fall_pct"] > -1


@pytest.mark.parametrize("rule, given, words", [
    ("magic", {}, "Rule must be"), ("trend", {"short": 100, "long": 50}, "shorter"), ("trend", {"days": 5}, "Unknown"),
    ("dip", {"buy": 90}, "choose 5 to 50"), ("dip", {"buy": 50, "sell": 45}, "lower")])
def test_wrong_settings_are_explained(rule, given, words):
    with pytest.raises(ValueError, match=words):
        backtest.run("TCS", rule, given)


def test_too_few_prices(give_prices):
    give_prices("TCS", [100.0] * 300)
    with pytest.raises(ValueError, match="Not enough saved prices"):
        backtest.run("TCS", "trend")


def test_every_stock(give_prices):
    for symbol in ("TCS", "INFY"):
        prices(give_prices, symbol)
    give_prices("ITC", [100.0] * 50)
    w = backtest.everywhere("IN", "trend")
    assert (w["stocks"], w["skipped"]) == (2, 1)
    alone = backtest.run("TCS", "trend")
    assert w["rows"][0]["rule_pct"] == alone["results"]["rule"]["change_pct"]
    json.dumps(w)


def test_screen(give_prices):
    prices(give_prices)
    app = AppTest.from_file(str(ROOT / "app/screens/backtest_page.py"), default_timeout=30)
    app.session_state["symbol"] = "TCS"
    app.run()
    assert not app.exception and any("With the rule" in h.proto.body for h in app.get("html"))
    app.session_state["symbol"] = "INFY"
    assert not app.run().exception
