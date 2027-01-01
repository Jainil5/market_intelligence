from datetime import date, timedelta

import pytest
from streamlit.testing.v1 import AppTest

from engine import database, market
from engine.config import ROOT
from leo import detective, leo
from worker import main as worker

STOCKS = ["INFY", "RELIANCE", "ITC", "HDFCBANK", "SBIN", "LT", "TCS"]  # the first one always sits at the middle of them


@pytest.fixture
def calm(give_prices):
    """Quiet stocks for 70 days; `last` is the final day's change in percent for some of them."""
    def give(last: dict[str, float], everyone: float = 0.0, volume: float = 5000.0) -> str:
        for i, symbol in enumerate(STOCKS):
            closes, swing = [100.0], 0.003 + i / 1000
            for n in range(68):
                closes.append(closes[-1] * (1 + (swing if (n + i) % 2 else -swing)))
            closes.append(closes[-1] * (1 + last.get(symbol, everyone) / 100))
            give_prices(symbol, closes, [1000.0] * 69 + [volume if symbol in last else 1000.0])
        return database.rows("SELECT MAX(date) AS d FROM candles")[0]["d"]
    return give


def notice(symbol: str, day: str, title: str) -> None:
    with database.connect() as db:
        db.execute("INSERT INTO announcements VALUES (?,?,?)", (symbol, day, title))


def test_an_unusual_move_with_its_filing(calm):
    day = calm({"TCS": 6.0})
    notice("TCS", day, "Bagging of orders")
    notice("TCS", day, "Trading Window")
    [case] = detective.cases("IN")["cases"]
    assert (case["symbol"], case["change_pct"], case["volume_ratio"]) == ("TCS", 6.0, 5.0)
    assert [e["text"] for e in case["evidence"]] == ["Company filing: Bagging of orders"]
    assert case["strength"] == "Likely"  # never strong: the hour of the filing is not known


def test_no_reason_and_no_news_saved_are_different_things(calm):
    day = calm({"TCS": 6.0})
    assert detective.cases("IN")["cases"][0]["reason"] == detective.NOT_SAVED
    notice("ITC", day, "Credit Rating")
    assert detective.cases("IN")["cases"][0]["reason"] == detective.NO_REASON


def test_a_move_of_the_whole_market_is_not_unusual(calm):
    calm({"TCS": -6.0}, everyone=-6.0)
    assert detective.cases("IN")["cases"] == []


def test_missing_days_are_not_one_move(calm):
    calm({"TCS": 6.0})
    with database.connect() as db:
        last = date.fromisoformat(database.rows("SELECT MAX(date) AS d FROM candles")[0]["d"])
        db.execute("DELETE FROM candles WHERE symbol = 'TCS' AND date BETWEEN ? AND ?",
                   ((last - timedelta(days=14)).isoformat(), (last - timedelta(days=1)).isoformat()))
    assert detective.cases("IN")["cases"] == []


@pytest.mark.parametrize("amount, explained", [(6.0, True), (0.5, False)])
def test_only_a_large_dividend_explains_a_fall(calm, amount, explained):
    day = calm({"TCS": -6.0})
    notice("ITC", day, "Credit Rating")
    with database.connect() as db:
        db.execute("INSERT INTO events (symbol,date,kind,what,amount,announced,source,url) "
                   "VALUES ('TCS',?,'dividend','Ex-dividend day',?,?,'NSE','https://nse/')", (day, amount, day))
    [case] = detective.cases("IN")["cases"]
    assert bool(case["evidence"]) is explained


def test_one_message_a_day_and_only_about_your_stocks(calm):
    calm({"TCS": 6.0, "ITC": -5.0})
    assert not detective.report("IN")  # neither is owned or watched
    with database.connect() as db:
        db.execute("INSERT INTO watchlist_items VALUES ('main','TCS')")
    worker.moves_job()
    worker.moves_job()
    [sent] = database.rows("SELECT * FROM notifications")
    assert "Tata Consultancy" in sent["text"] and "ITC Ltd" not in sent["text"] and "1 more in India" in sent["text"]


def test_leo_and_screen(calm):
    day = calm({"TCS": 6.0})
    notice("TCS", day, "Bagging of orders")
    said = [e["text"] for e in leo.ask("Any unusual moves in India?")["evidence"]]
    assert "6.0%" in said[0] and "Bagging of orders" in said[1]
    assert market.overview("IN")["date"] == day
    app = AppTest.from_file(str(ROOT / "app/screens/detective_page.py"), default_timeout=30).run()
    assert not app.exception and any("Bagging of orders" in m.value for m in app.markdown)
