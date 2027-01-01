"""Results that are kept until the data behind them changes."""

import sqlite3

import numpy as np
import pandas as pd
import pytest

from engine import database, indicators, keep, market, screener
from leo import detective
from tests.conftest import day


@pytest.fixture
def counted():
    done = []

    @keep.until_changed("candles", *keep.FOLLOWED)
    def work(name: str, more: int = 0) -> dict:
        done.append(name)
        return {"name": name, "list": [more]}
    return work, done


def test_work_is_done_once_until_prices_change(counted, give_prices):
    work, done = counted
    assert work("a") == work("a") and done == ["a"]
    work("b"), work("a", more=1)
    assert done == ["a", "b", "a"]
    give_prices("TCS", [100.0] * 5)
    work("a")
    assert len(done) == 4


def test_a_change_by_another_program_is_seen(counted, give_prices):
    work, done = counted
    give_prices("TCS", [100.0] * 5)
    work("a")
    other = sqlite3.connect(database.path())  # such as the worker; it knows nothing of engine/keep.py
    other.execute("UPDATE candles SET close = 101")
    other.commit()
    other.close()
    work("a")
    assert len(done) == 2


def test_only_the_setting_that_matters_counts(counted):
    work, done = counted
    work("a")
    with database.connect() as db:
        db.execute("INSERT INTO settings VALUES ('last_brief', 'x')")
        db.execute("DELETE FROM settings WHERE key = 'last_brief'")
    work("a")
    assert len(done) == 1
    database.set_top(50)
    work("a")
    assert len(done) == 2


def test_changing_what_came_back_changes_nothing(counted):
    work, _ = counted
    work("a")["list"].append("spoiled")
    work("a")["list"].append("spoiled")
    assert work("a") == {"name": "a", "list": [0]}


def test_an_error_is_not_kept_and_an_unknown_table_is_refused(give_prices):
    with pytest.raises(ValueError):
        detective.cases("CRYPTO")
    with pytest.raises(ValueError):
        detective.cases("CRYPTO")
    with pytest.raises(KeyError):
        keep.changes(("no_such_table",))


def test_every_data_folder_has_its_own_results(counted, tmp_path, monkeypatch):
    work, done = counted
    work("a")
    monkeypatch.setenv("MI_DATA_DIR", str(tmp_path / "other"))
    work("a")
    assert len(done) == 2


def test_the_screens_see_new_prices_at_once(give_prices):
    give_prices("TCS", [100.0] * 59 + [110.0])
    assert next(r for r in screener.table("IN") if r["symbol"] == "TCS")["change_1d_pct"] == 10
    give_prices("TCS", [100.0] * 59 + [120.0])
    assert next(r for r in screener.table("IN") if r["symbol"] == "TCS")["change_1d_pct"] == 20
    assert market.overview("IN")["gainers"][0]["change_pct"] == pytest.approx(20)


@pytest.mark.parametrize("n", [14, 15, 16, 40, 300])
def test_the_quick_rsi_is_the_same(n):
    close = pd.Series(100 * np.exp(np.cumsum(np.random.default_rng(n).normal(0, .02, n))))
    slow, quick = indicators.rsi(close).iloc[-1], indicators.last_rsi(close.to_numpy())
    assert quick is None if pd.isna(slow) else quick == pytest.approx(slow)
    assert indicators.last_rsi(np.full(30, 5.0)) == 50


def test_a_short_history_has_no_numbers_it_cannot_know(give_prices):
    give_prices("TCS", [100.0])
    row = market.table("IN")[0]
    assert row["date"] == day(2) and row["from_1y_high_pct"] == 0
    assert all(row[k] is None for k in ("change_1d_pct", "change_1mo_pct", "rsi_14", "usual_daily_move_pct",
                                        "volume_vs_usual", "from_50d_average_pct"))
