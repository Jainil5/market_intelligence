import math

import pytest

from engine import checkup, database, market, notify, portfolio
from leo import leo
from tests.conftest import day

DAYS = 900


def wave(size: float, speed: int, level: float = 100) -> list[float]:
    return [level * (1 + size * math.sin(i / speed)) for i in range(DAYS)]


def own(symbol: str, quantity: int = 10) -> None:
    portfolio.add(symbol=symbol, type="buy", quantity=quantity, price=100, date=day(3))


@pytest.fixture(autouse=True)
def index(give_prices, monkeypatch):
    """The Nifty 50 rises, falls by 20%, and recovers."""
    monkeypatch.setattr(market, "history_since", lambda *_: None)
    give_prices("NIFTY50", [100.0] * 300 + [100 - i * 0.2 for i in range(100)] + [80.2 + i * 0.05 for i in range(500)])


def test_two_that_move_as_one_count_as_one(give_prices):
    for symbol in ("TCS", "INFY"):
        give_prices(symbol, wave(0.2, 9))
        own(symbol)
    c = checkup.build()
    assert c["alike"]["like_separate"] == pytest.approx(1) and c["alike"]["pairs"][0]["match"] == 1
    assert c["swing"]["caused_pct"] == pytest.approx({"TCS": 50, "INFY": 50})
    assert [float(h["share_pct"]) for h in c["holdings"]] == [50, 50] and float(c["top_three_pct"]) == 100


def test_unrelated_holdings_count_apart_and_the_wild_one_causes_the_swings(give_prices):
    give_prices("TCS", wave(0.3, 9))
    give_prices("INFY", wave(0.02, 23))
    own("TCS")
    own("INFY")
    c = checkup.build()
    assert not c["alike"]["pairs"] and 1 < c["alike"]["like_separate"] < 2
    assert c["swing"]["caused_pct"]["TCS"] > 90 and sum(c["swing"]["caused_pct"].values()) == pytest.approx(100)


def test_a_bad_market_in_rupees(give_prices):
    bad = [100.0] * 300 + [100 - i * 0.5 for i in range(100)] + [50.5] * 499 + [100.0]
    give_prices("TCS", bad)
    own("TCS")
    [fall] = checkup.build()["falls"]
    assert fall["nifty_pct"] == pytest.approx(-19.8) and fall["pct"] == pytest.approx(-49.5)
    assert fall["amount"] == pytest.approx(-495)  # of the 1,000 it is worth today
    assert fall["hardest"][0]["symbol"] == "TCS" and not fall["assumed"]


def test_a_stock_listed_later_moves_with_the_index_and_is_named(give_prices):
    give_prices("TCS", [100.0 + i % 3 for i in range(400)])
    own("TCS")
    [fall] = checkup.build()["falls"]
    assert fall["pct"] == pytest.approx(fall["nifty_pct"]) and len(fall["assumed"]) == 1


def test_little_is_said_with_few_prices(give_prices):
    give_prices("TCS", [100.0, 101.0])
    own("TCS")
    c = checkup.build()
    assert c["swing"] is None and "Too little price history" in " ".join(c["notes"]) and c["holdings"]


def test_nothing_owned():
    assert checkup.build()["holdings"] == []


def test_a_message_when_one_grows_too_large(give_prices):
    give_prices("TCS", [100.0] * 5)
    give_prices("INFY", [100.0] * 5)
    own("TCS")
    own("INFY")
    checkup.set_limit(60)
    assert checkup.watch() == 0
    give_prices("TCS", [100.0] * 4 + [200.0])
    assert checkup.watch() == 1 and checkup.watch() == 0
    assert "66.7% of your portfolio" in notify.latest()[0]["title"]
    give_prices("TCS", [100.0] * 5)
    assert checkup.watch() == 0
    give_prices("TCS", [100.0] * 4 + [200.0])
    assert checkup.watch() == 1  # it had come back, so it is told again
    checkup.set_limit(None)
    assert checkup.limit() is None and checkup.watch() == 0


def test_no_message_when_a_price_is_missing(give_prices):
    give_prices("TCS", [100.0] * 5)
    own("TCS")
    own("INFY")
    checkup.set_limit(60)
    assert checkup.watch() == 0  # without INFY, TCS would look like 100%


@pytest.mark.parametrize("bad", [0, 100, "a lot", "nan"])
def test_a_wrong_limit(bad):
    with pytest.raises(ValueError):
        checkup.set_limit(bad)
    assert not database.rows("SELECT * FROM settings WHERE key = 'largest_share'")


def test_leo_answers(give_prices):
    give_prices("TCS", wave(0.2, 9))
    own("TCS")
    answer = leo.ask("How risky is my portfolio?")
    assert "100% of your money" in answer["text"] and "Nifty 50 changed by -20%" in answer["text"]
