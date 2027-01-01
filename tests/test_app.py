import subprocess
import sys
from decimal import Decimal

import pytest
from streamlit.testing.v1 import AppTest

from app import ui
from engine import cli, compare, config, database, jobs, portfolio
from tests.conftest import day

PAGES = config.ROOT / "app" / "screens"
TABS = [("portfolio.py", "portfolio-tab", t) for t in
        ("Holdings", "Check-up", "Against the Nifty 50", "Dividends", "Tax", "Trades", "Add or import")] + [
       ("stock.py", "stock-tab", t) for t in ("Chart", "Why it moved", "Company", "Research", "Price habits",
                                              "Dividends", "News", "Forecast")] + [
       ("data.py", "data-tab", t) for t in ("Prices and news", "Setup check", "Backup", "Connections")] + [
       ("backtest_page.py", "backtest-tab", t) for t in ("Summary", "On every stock", "Every trade", "Report")] + [
       ("matters_page.py", "matters-tab", t) for t in
       ("Look at", "Why it moved", "Red flags", "Tax dates", "Monthly review")] + [
       ("investigate_page.py", "investigate-tab", t) for t in ("Ask", "Leo's tasks", "Reports")] + [
       ("leaks_page.py", "leaks-tab", t) for t in ("Cost", "Other findings", "Funds")]


@pytest.mark.parametrize("page,key,tab", TABS)
def test_every_tab_with_demo_data(monkeypatch, page, key, tab):
    from demo import seed
    monkeypatch.setenv("MI_MODE", "demo")
    seed.load()
    screen = AppTest.from_file(str(PAGES / page), default_timeout=60)
    screen.session_state[key] = tab
    screen.run()
    assert not screen.exception and not screen.error
    if tab == "Dividends":
        assert screen.dataframe
    if tab == "Company":
        assert "Dividend yield" in {m.label for m in screen.metric}


def test_every_file_is_in_the_menu():
    menu = (config.ROOT / "app" / "Home.py").read_text()
    assert all(f"screens/{p.name}" in menu for p in PAGES.glob("*.py"))
    assert 'url_path="Portfolio"' in menu  # Zerodha returns here


def test_watch_a_stock_and_see_it_today(give_prices):
    give_prices("TCS", [100.0] * 50 + [110.0])
    screen = AppTest.from_file(str(PAGES / "stock.py"), default_timeout=60)
    screen.session_state["symbol"] = "TCS"
    screen.run()
    next(b for b in screen.button if b.label == "Watch").click().run()
    assert not screen.exception and any(b.label == "Stop watching" for b in screen.button)
    today = AppTest.from_file(str(PAGES / "today.py"), default_timeout=60).run()
    assert not today.exception and any(
        (b.key or "").startswith("open-watched-") and "Tata Consultancy" in b.label for b in today.button)


def test_today_starts_with_the_answer(give_prices):
    give_prices("NIFTY50", [100.0] * 500)
    give_prices("TCS", [100.0] * 400 + [150.0] * 100)
    portfolio.add(symbol="TCS", type="buy", quantity=10, price=100, date=day(300))
    screen = AppTest.from_file(str(PAGES / "today.py"), default_timeout=60).run()
    assert not screen.exception
    assert any("Your trades have made ₹500 since" in h.proto.body for h in screen.get("html"))


def test_tables_keep_numbers_and_write_them_the_indian_way(monkeypatch):
    shown = {}
    monkeypatch.setattr(ui, "theme", lambda: "light")
    monkeypatch.setattr(ui.st, "dataframe", lambda style, **more: shown.update(style=style, more=more))
    ui.table([{"Name": "A", "Value": Decimal(1234567), "Change": -0.001}, {"Name": "B", "Value": 2000, "Change": 2.0},
              {"Name": "C", "Value": None, "Change": None}],
             {"Value": "money0", "Change": "change"}, currency=["INR", "USD", "INR"])
    html = shown["style"].to_html()
    assert all(words in html for words in ("₹12,34,567", "$2,000", "0.00%", "+2.00%"))
    assert shown["style"].data["Value"].dtype == float and shown["more"]["placeholder"] == "–"


def test_a_time_is_shown_in_india():
    assert ui.moment("2024-01-05T19:00:00+00:00") == "6 Jan 2024, 12:30 am" and ui.day("2024-01-05") == "5 Jan 2024"


def test_delete_a_trade_from_the_table(monkeypatch):
    kept = portfolio.add(symbol="TCS", type="buy", quantity=10, price=100, date="2024-01-01")
    gone = portfolio.add(symbol="ITC", type="buy", quantity=5, price=50, date="2024-02-01")
    monkeypatch.setattr(ui, "table", lambda rows, *_, **more: 0 if more.get("pick") else None)  # newest is ticked
    screen = AppTest.from_file(str(PAGES / "portfolio.py"), default_timeout=60)
    screen.session_state["portfolio-tab"] = "Trades"
    screen.run()
    next(b for b in screen.button if b.label == "Delete").click().run()
    assert not screen.exception and kept != gone
    assert [t["symbol"] for t in portfolio.transactions()] == ["TCS"]


def test_compare(give_prices):
    give_prices("TCS", [100.0] * 100 + [150.0] * 100)
    give_prices("ITC", [10.0] * 50 + [20.0, 10.0] * 25)  # starts later
    got = compare.compare(["TCS", "ITC", "TCS", "INFY"], 365)
    rows = {r["symbol"]: r for r in got["rows"]}
    assert got["since"] == day(101) and got["no_prices"] == ["INFY"]
    assert rows["TCS"]["change_pct"] == 0 and rows["ITC"]["biggest_fall_pct"] == -50
    assert got["lines"][0]["points"][0] == {"date": day(101), "change_pct": 0}
    assert got["together"]["ITC"]["ITC"] == 1
    for bad in ([], ["TCS", "ITC", "INFY", "SBIN", "LT", "MARUTI"], ["NOPE"]):
        with pytest.raises((ValueError, database.NotFound)):
            compare.compare(bad, 365)
    screen = AppTest.from_file(str(PAGES / "compare_page.py"), default_timeout=60)
    screen.session_state["compare"] = ["TCS", "ITC"]
    assert not screen.run().exception and screen.dataframe


def test_start_runs_everything_and_stops_it(monkeypatch):
    started = []

    class Fake:
        def __init__(self, command, **_):
            started.append(command)
            self.stopped = False

        def terminate(self):
            self.stopped = True
            started.append("stopped")

        def wait(self, _):
            assert self.stopped
    monkeypatch.setattr(subprocess, "Popen", Fake)
    monkeypatch.setattr(cli, "_app", lambda: 0)
    assert cli._start() == 0
    assert [c[2] for c in started if c != "stopped"][-1] == "worker.main" and started.count("stopped") >= 1


def test_a_forecast_job_that_dies_is_reported(monkeypatch):
    class Now:
        def __init__(self, target, daemon):
            self.start = target
    monkeypatch.setattr(jobs.threading, "Thread", Now)
    monkeypatch.setattr(jobs.subprocess, "run",
                        lambda *_, **__: subprocess.CompletedProcess([sys.executable], 1, "", "Java not found"))
    jobs.start_forecasts()
    assert (jobs.recent()[0]["status"], jobs.recent()[0]["detail"]) == ("failed", "Java not found")


def test_no_folder_that_streamlit_takes_over():
    """With app/pages, the first visit after a start says "Page not found" on every tab but Today."""
    assert not (config.ROOT / "app" / "pages").exists()


def test_index_prices_alone_do_not_finish_the_set_up(give_prices):
    give_prices("NIFTY50", [100.0] * 5)
    screen = AppTest.from_file(str(PAGES / "today.py"), default_timeout=60).run()
    assert not screen.exception and any("download prices" in m.value for m in screen.markdown)


def test_the_setup_check_on_the_page(monkeypatch):
    from engine import setup_check
    made = [setup_check.Check("Sources", "Site A", setup_check.OK, "It answers."),
            setup_check.Check("Sources", "Site B", setup_check.DOWN, "It is down."),
            setup_check.Check("Messages", "Pop-ups", setup_check.FIX, "No tool.", "Install it")]
    monkeypatch.setattr(setup_check, "run", lambda: iter(made))
    screen = AppTest.from_file(str(PAGES / "data.py"), default_timeout=60)
    screen.session_state["data-tab"] = "Setup check"
    screen.run()
    next(b for b in screen.button if b.label == "Check my setup").click().run()
    said = "\n".join(m.value for m in screen.markdown)
    assert not screen.exception and "1 thing needs fixing" in screen.warning[0].value
    assert "Install it" in said and "1 answer" in said and "Site B" in said
