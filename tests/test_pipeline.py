from datetime import UTC, datetime, timedelta

import numpy as np
import pandas as pd
import pytest

from engine import database, forecasts, market
from pipeline import features
from tests.conftest import day


def walk(n=400, seed=0, memory=0.0):
    """Closing prices. `memory` makes tomorrow repeat part of today's move, which a model can learn."""
    noise = np.random.default_rng(seed).normal(0, .01, n)
    moves = noise.copy()
    for i in range(1, n):
        moves[i] += memory * moves[i - 1]
    return 100 * np.exp(np.cumsum(moves))


def frame(close, symbol="BTC"):
    n = len(close)
    return pd.DataFrame({"symbol": symbol, "date": [day(n - i) for i in range(n)], "open": close,
                         "high": close * 1.01, "low": close * .99, "close": close, "volume": 1000.0})


def test_features_never_see_the_future():
    bars = frame(walk())
    full, cut = features.build(bars, 5), features.build(bars.iloc[:300], 5)
    both = full.merge(cut, on="date", suffixes=("", "_cut"))
    assert len(both) == len(cut) > 200
    for f in features.FEATURES:
        np.testing.assert_allclose(both[f], both[f"{f}_cut"], err_msg=f)


def test_target_is_the_future_return():
    bars = frame(walk())
    row = features.build(bars, 5).iloc[0]
    at = bars.index[bars["date"] == row["date"]][0]
    assert row["target"] * row["scale"] == pytest.approx(np.log(bars["close"][at + 5] / bars["close"][at]))
    assert row["target_date"] == bars["date"][at + 5]
    assert features.build(bars, 5)["target"].tail(5).isna().all()


def save_forecast(as_of, predicted=110.0, horizon=1):
    with database.connect() as db:
        db.execute("INSERT INTO predictions (symbol,kind,horizon,as_of,base_price,predicted_price,low,high,"
                   "model_version,created_at) VALUES ('BTC','live',?,?,100,?,90,120,'m',?)",
                   (horizon, as_of, predicted, as_of))


def test_forecasts_are_checked_once_the_day_has_passed(give_prices):
    save_forecast(day(3))
    save_forecast(day(2))
    give_prices("BTC", [100, 105])  # days 3 and 2
    assert forecasts.check_due() == 1
    checked = forecasts.history("BTC")
    assert [(p["as_of"], p["actual_price"]) for p in checked] == [(day(2), None), (day(3), 105.0)]
    assert forecasts.check_due() == 0


def test_a_split_does_not_spoil_the_check(give_prices):
    save_forecast(day(3))
    give_prices("BTC", [20, 21])  # the source has since divided old prices by 5
    forecasts.check_due()
    assert forecasts.history("BTC")[0]["actual_price"] == pytest.approx(105)


def done(days, per_day, guess_error, seed=0):
    rng = np.random.default_rng(seed)
    real = np.repeat(rng.normal(0, .02, days), per_day)
    guess = real + rng.normal(0, guess_error, days * per_day)
    return pd.DataFrame({"as_of": np.repeat([f"{d:04}" for d in range(days)], per_day), "base_price": 100.0,
                         "actual_price": 100 * (1 + real), "predicted_price": 100 * (1 + guess), "low": 0, "high": 999})


def test_verdicts():
    assert forecasts.score(done(100, 5, .002), 1)["verdict"] == "Better than assuming no change"
    assert forecasts.score(done(100, 5, .08), 1)["verdict"] == "Worse than assuming no change"
    # Many stocks on a few days is still only a few days of proof.
    assert forecasts.score(done(5, 200, .002), 1)["verdict"] == "Not enough results yet"
    assert forecasts.score(done(60, 5, .002), 5)["verdict"] == "Not enough results yet"


@pytest.mark.spark
def test_train_forecast_and_check_from_start_to_finish(monkeypatch):
    """The model must find a pattern that is there, and must not claim one that is not."""
    from pipeline import model, run, spark
    monkeypatch.setattr(forecasts, "HORIZONS", (1,))

    def prices(memory, skip):
        for i, symbol in enumerate(("BTC", "ETH")):
            bars = frame(walk(1000, seed=i, memory=memory), symbol)
            market.save_candles(symbol, bars.iloc[:len(bars) - skip], "test")

    prices(memory=.6, skip=2)
    notes = run.run("all")
    assert "Better than assuming no change" in notes and "Made 2 new forecasts" in notes
    session = spark.session()
    made = forecasts.history("BTC")
    assert model.needs_training(1) is None
    assert model.predict(spark.load_candles(session), 1) == 0  # a saved forecast is never rewritten
    assert forecasts.history("BTC") == made

    prices(memory=.6, skip=0)
    assert forecasts.check_due() == 2
    assert forecasts.track_record(1)["forecasts"] == 2

    with database.connect() as db:
        db.execute("DELETE FROM candles")
        old = (datetime.now(UTC) - timedelta(days=31)).isoformat()
        db.execute("UPDATE models SET trained_at = ?", (old,))
    assert "days old" in model.needs_training(1)
    prices(memory=0, skip=0)
    assert "Better" not in run.run("train")
    assert len([m for m in forecasts.models() if m["active"]]) == 1
