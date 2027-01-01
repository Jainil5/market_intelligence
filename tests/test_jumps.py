import pandas as pd
import pytest

from engine import database, jumps, market
from sources import nse_calendar
from sources.base import SourceError
from tests.conftest import day

N = 30  # saved days; the newest is two days ago, and the jump is on day(12)


@pytest.fixture
def nse(monkeypatch):
    """NSE's files, as {day: ({symbol: close}, [(symbol, purpose)])}. Every price of a day is the same."""
    files, asked = {}, []

    def prices(d):
        asked.append(d.isoformat())
        if d.isoformat() not in files:
            return None
        found, events = files[d.isoformat()]
        return nse_calendar.Prices({s: (p, p, p, p) for s, p in found.items()},
                                   [(s, d.isoformat(), what) for s, what in events], d.isoformat())
    monkeypatch.setattr(nse_calendar, "prices", prices)
    monkeypatch.setattr(jumps, "_suspects", lambda real=jumps._suspects: [
        r for r in real() if not 0.8 <= r["open"] / r["last"] <= 1.3])  # the test's dates may cross a new year
    files["asked"] = asked
    return files


def save(before: float, after: float, symbol: str = "TCS") -> None:
    dates = [day(n) for n in range(N + 1, 1, -1)]
    close = [before if d < day(12) else after for d in dates]
    market.save_candles(symbol, pd.DataFrame({"date": dates, "open": close, "high": close, "low": close,
                                              "close": close, "volume": 100.0}), "test")


def closes() -> set[float]:
    return {round(c, 4) for c in market.candles("TCS")["close"]}


def test_a_missed_split_is_repaired_and_stays_repaired(nse):
    nse[day(13)], nse[day(12)] = ({"TCS": 400}, []), ({"TCS": 404}, [])  # nothing happened that day
    save(400, 101)
    assert jumps.check() == []
    bars = market.candles("TCS")
    assert closes() == {100, 101} and bars["volume"].iloc[0] == 400 and bars["volume"].iloc[-1] == 100
    save(400, 101)  # the next download has the same fault
    assert closes() == {100, 101}
    save(100, 101)  # the source repaired it: do not correct twice
    assert closes() == {100, 101}
    asked = len(nse["asked"])
    jumps.check()
    assert len(nse["asked"]) == asked  # it is looked up once


def test_a_break_up(nse):
    nse[day(13)], nse[day(12)] = ({"TCS": 1000}, []), ({"TCS": 600}, [("TCS", "DEMERGER")])
    save(1000, 600)
    jumps.check()
    assert closes() == {600} and market.candles("TCS")["volume"].iloc[0] == 100
    [found] = jumps.corrections("TCS")
    assert found["reason"] == "breakup" and found["factor"] == pytest.approx(0.6)


def test_a_break_up_of_a_company_with_a_new_symbol(nse):
    nse[day(13)], nse[day(12)] = ({"OLD": 1000}, []), ({"OLD": 600, "X": 5}, [("OLD", "DEMERGER")])
    save(1000, 600)
    jumps.check()
    assert closes() == {600}


def test_a_split_that_the_source_has_not_applied_yet(nse):
    nse[day(13)], nse[day(12)] = ({"TCS": 1000}, []), ({"TCS": 510}, [("TCS", "BONUS 1:1")])
    save(1000, 510)
    jumps.check()
    assert closes() == {500, 510}


def test_a_real_crash_is_left_alone(nse):
    nse[day(13)], nse[day(12)] = ({"TCS": 1000}, []), ({"TCS": 600}, [("TCS", "INT DIV - RS 5 PER SH")])
    save(1000, 600)
    jumps.check()
    assert closes() == {1000, 600} and not jumps.corrections()


def test_a_split_that_was_applied_rightly_is_left_alone(nse):
    # Yahoo lacks a Sunday session, so its own gap looks big, but the scale is right on both sides.
    nse[day(13)], nse[day(12)] = ({"TCS": 1000}, []), ({"TCS": 650}, [("TCS", "FVSPLT FRM RS 10 TO RS 5")])
    save(500, 650)
    jumps.check()
    assert closes() == {500, 650}


def test_a_missing_file_settles_nothing_and_a_broken_source_is_tried_again(nse, monkeypatch):
    save(1000, 600)

    def broken(_):
        raise SourceError("down")
    with monkeypatch.context() as m:
        m.setattr(nse_calendar, "prices", broken)
        assert "down" in jumps.check()[0]
    assert not database.rows("SELECT * FROM price_checks")
    jumps.check()
    assert closes() == {1000, 600}
    assert database.rows("SELECT reason FROM price_checks")[0]["reason"].startswith("not in")


@pytest.mark.parametrize("purpose, ratio", [
    ("FVSPLT FRM RS 10 TO RE 1", 0.1), ("FV SPLT FRM RS 2 TO RE 1", 0.5), ("BONUS 1:4", 0.8), ("BONUS 2:1", 1 / 3),
    ("DIV-RS 30/SPLDIV-RS 30", None), ("DEMERGER", None)])
def test_read_what_changed(purpose, ratio):
    got = nse_calendar.Prices({}, [("A", "2026-01-02", purpose)], "2026-01-02").share_ratio("A")
    assert got == (ratio and pytest.approx(ratio))


def test_read_the_price_file():
    head = "MKT,SERIES,SYMBOL,SECURITY,PREV_CL_PR,OPEN_PRICE,HIGH_PRICE,LOW_PRICE,CLOSE_PRICE\n"
    got = nse_calendar._prices(head + "Y, , ,Nifty 50, 100.00, 101.00, 102.00, 99.00, 100.00\n"
                               "N,BE,TCS,TCS LTD, 9.00, 9.00, 9.00, 9.00, 9.00\n"
                               "N,EQ,TCS,TCS LTD, 10.00, 11.00, 12.00, 9.50, 11.50\nN,GB,BOND,X, 1, 1, 1, 1, 1\n")
    assert got == {"TCS": (11, 12, 9.5, 11.5)}
    assert nse_calendar._iso("20/12/2017") == nse_calendar._iso("2017-12-20") == "2017-12-20"
