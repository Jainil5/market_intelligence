from datetime import date, timedelta
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from engine import database, download, market, screener
from sources import yahoo
from tests.conftest import day

PAGE = Path(__file__).parent.parent / "app" / "screens" / "screener_page.py"
END = f"{date.today().year - 1}-03-31"
BEFORE = f"{date.today().year - 2}-03-31"


def company(symbol, *, profit, revenue=1000.0, before=800.0, equity=500.0, debt=100.0, shares=10.0, end=END):
    market.save_fundamentals(symbol, [
        ("net_income", end, profit), ("revenue", end, revenue), ("equity", end, equity), ("total_debt", end, debt),
        ("shares", end, shares), ("revenue", BEFORE, before)], "test")


@pytest.fixture
def stocks(give_prices):
    """TCS: PE 10. ITC: a loss. HDFCBANK: a bank. INFY: prices only."""
    give_prices("TCS", [80.0] * 59 + [100.0], [100.0] * 59 + [300.0])
    give_prices("ITC", [100.0] * 59 + [50.0])
    give_prices("HDFCBANK", [100.0] * 60)
    give_prices("INFY", [100.0] * 60)
    give_prices("NIFTY50", [100.0] * 60)
    company("TCS", profit=100.0)
    company("ITC", profit=-50.0)
    company("HDFCBANK", profit=50.0)


def symbols(**filters) -> list[str]:
    return [r["symbol"] for r in screener.screen("IN", filters)["stocks"]]


def test_the_numbers(stocks):
    rows = {r["symbol"]: r for r in screener.table("IN")}
    assert set(rows) == {"TCS", "ITC", "HDFCBANK", "INFY"}  # an index is not a stock
    tcs = rows["TCS"]
    assert {k: tcs[k] for k in ("market_cap", "pe_ratio", "price_to_book", "profit_margin_pct", "return_on_equity_pct",
                                "revenue_growth_pct", "debt_to_equity", "volume_vs_usual", "change_1d_pct")} == {
        "market_cap": 1000, "pe_ratio": 10, "price_to_book": 2, "profit_margin_pct": 10, "return_on_equity_pct": 20,
        "revenue_growth_pct": 25, "debt_to_equity": .2, "volume_vs_usual": 3, "change_1d_pct": 25}
    assert tcs["from_50d_average_pct"] == round((100 / 80.4 - 1) * 100, 2) and tcs["from_1y_low_pct"] == 25
    assert rows["ITC"]["pe_ratio"] is None and rows["ITC"]["return_on_equity_pct"] == -10
    assert rows["HDFCBANK"]["debt_to_equity"] is None and rows["HDFCBANK"]["pe_ratio"] == 20
    assert rows["INFY"]["market_cap"] is None and rows["INFY"]["change_1d_pct"] == 0


def test_dividend_yield(stocks):
    market.save_actions("TCS", day(400), [(day(380), "dividend", 9.0), (day(200), "dividend", 6.0),
                                          (day(100), "split", 2.0), (day(50), "dividend", 1.0)], "test")
    market.save_actions("ITC", day(400), [], "test")
    rows = {r["symbol"]: r["dividend_yield_pct"] for r in screener.table("IN")}
    assert (rows["TCS"], rows["ITC"], rows["INFY"]) == (4, 0, None)  # 6 on an old share is 3 on a new one


def test_filters(stocks):
    assert symbols(pe_ratio=(None, 15)) == ["TCS"]
    assert symbols(pe_ratio=(10, 10)) == ["TCS"]  # both ends are included
    assert set(symbols(pe_ratio=(None, None))) == {"TCS", "ITC", "HDFCBANK", "INFY"}
    assert symbols(change_1d_pct=(None, -10)) == ["ITC"] and symbols(pe_ratio=(1, 50), rsi_14=(90, None)) == ["TCS"]
    got = screener.screen("IN", {"pe_ratio": (None, 100)}, sort_by="pe_ratio")
    assert [r["symbol"] for r in got["stocks"]] == ["HDFCBANK", "TCS"]
    assert (got["searched"], got["matching"], got["no_data"]) == (4, 2, {"pe_ratio": 2})
    assert screener.screen("IN", sectors=["financial services"])["matching"] == 1
    last = screener.screen("IN", sort_by="market_cap", highest_first=False)["stocks"][-1]
    assert last["symbol"] == "INFY"  # no number goes last, whichever way it is sorted


@pytest.mark.parametrize("filters,sectors,sort", [
    ({"nope": (1, 2)}, None, "rsi_14"), ({"rsi_14": (5, 1)}, None, "rsi_14"), ({}, ["Nope"], "rsi_14"),
    ({}, None, "x")])
def test_mistakes_are_explained(stocks, filters, sectors, sort):
    with pytest.raises(ValueError):
        screener.screen("IN", filters, sectors, sort)


def test_old_reports_and_stopped_shares_are_not_used(stocks, give_prices):
    company("TCS", profit=100.0, end=f"{date.today().year - 3}-03-31")
    assert symbols(pe_ratio=(None, None)) and "TCS" not in symbols(pe_ratio=(0, None))
    with database.connect() as db:
        db.execute("DELETE FROM candles WHERE symbol = 'ITC' AND date > ?", (day(20),))
    assert "ITC" not in [r["symbol"] for r in screener.table("IN")]


@pytest.mark.parametrize("ago,change", [(400, 1), (130, 1), (90, None), (30, 2)])
def test_a_split_changes_the_number_of_shares_once(ago, change):
    """Yahoo corrects old share counts itself, months after a split. In between we say nothing."""
    today = date(2026, 12, 29)
    counted, split = "2025-09-30", (today - timedelta(days=ago)).isoformat()
    assert yahoo._share_change([(split, 2.0)], counted, today.isoformat()) == change
    assert yahoo._share_change([(split, 2.0)], "2026-12-29", today.isoformat()) == 1


def test_a_split_after_the_report_was_saved_drops_the_old_numbers(stocks, give_prices):
    give_prices("HDFCBANK", [100.0] * 60)
    assert "HDFCBANK" in symbols(pe_ratio=(0, None))
    give_prices("HDFCBANK", [50.0] * 60)  # every old price halves
    assert "HDFCBANK" not in symbols(pe_ratio=(0, None))


def test_numbers_saved_by_an_older_version_are_fetched_again(stocks, monkeypatch):
    monkeypatch.setattr(yahoo, "fundamentals", lambda *_: [("shares", END, 7.0)])
    download.facts()
    assert {r["value"] for r in database.rows("SELECT value FROM fundamentals")} == {7.0}


def test_the_screen(stocks):
    screen = AppTest.from_file(str(PAGE), default_timeout=60).run()
    assert not screen.exception and screen.subheader[0].value == "4 of 4 stocks match"
    screen.multiselect(key="fields").select("pe_ratio").run()
    screen.number_input(key="high-pe_ratio").set_value(15.0).run()
    assert not screen.exception and screen.subheader[0].value == "1 of 4 stocks match"
    assert "2 for PE" in " ".join(c.value for c in screen.caption)


def test_every_example_works(stocks):
    for filters in screener.EXAMPLES.values():
        screener.screen("IN", filters)
