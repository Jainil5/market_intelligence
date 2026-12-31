"""All companies of the user together: what changed, what they share, and whose reason is missing."""

import json
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from api.main import app
from engine import config, database, holdings_research, market, portfolio, research
from leo import leo
from tests.test_research import healthy

TODAY = date.today()


def own(*symbols, note=""):
    for s in symbols:
        portfolio.add(symbol=s, type="buy", quantity=10, price=100, date="2024-01-02", note=note)


@pytest.fixture
def three(give_prices):
    """Two companies whose profit fell, and one that is well."""
    for symbol, price in (("RELIANCE", 100.0), ("TCS", 200.0), ("ITC", 700.0)):
        give_prices(symbol, [price] * 260)
        healthy(symbol=symbol, **({} if symbol == "ITC" else {"net_income": [100, 120, 60]}))
    own("RELIANCE", "TCS", "ITC")


def test_what_they_share(three):
    found = holdings_research.build()
    assert [c["symbol"] for c in found["companies"]] == ["ITC", "TCS", "RELIANCE"]  # the largest first
    profit = next(t for t in found["shared"] if t["label"].startswith("Falling profit"))
    assert [c["symbol"] for c in profit["companies"]] == ["TCS", "RELIANCE"]
    assert profit["share_pct"] == 30 and "fell 50.0%" in profit["companies"][0]["text"]
    assert not any("debt" in t["label"] for t in found["shared"])
    assert json.dumps(market.plain(found))  # nothing in it that the API cannot send


def test_one_company_shares_nothing(give_prices):
    give_prices("TCS", [100.0] * 260)
    healthy(symbol="TCS", net_income=[100, 120, 60])
    own("TCS")
    assert holdings_research.build()["shared"] == []


def test_the_quarter_speaks_before_the_year():
    point = lambda key: research.Point(key, research.AGAINST, key, "test")  # noqa: E731
    points = [point("quarter_profit"), point("year_profit"), point("year_revenue"), point("flag:pledge:2026-01-01")]
    assert holdings_research._topics(points, {})["profit"].key == "quarter_profit"
    # The quarter is known and says nothing bad, so last year's fall is old news.
    assert set(holdings_research._topics(points[1:], {"quarter": {"profit": {"now": 1}, "revenue": None}})) == {
        "revenue", "flag"}


def test_what_changed_since_the_last_look(three):
    first = holdings_research.build(TODAY - timedelta(days=9), remember=True)
    assert first["changed"] == [] and len(first["first_look"]) == 3
    healthy(symbol="ITC", net_income=[100, 120, 60])
    looked = holdings_research.build(TODAY)  # a look by a program is not a look by the user
    assert [c["symbol"] for c in looked["changed"]] == ["ITC"] and looked["first_look"] == []
    again = holdings_research.build(TODAY, remember=True)["changed"][0]["since_last"]
    assert again["day"] == (TODAY - timedelta(days=9)).isoformat()
    assert any(p["key"] == "year_profit" and p["side"] == "against" for p in again["new"])
    assert any(p["key"] == "year_profit" and p["side"] == "for" for p in again["gone"])
    # Seen here is seen on the stock's own tab too.
    assert holdings_research.build(TODAY + timedelta(days=1), remember=True)["changed"] == []


def test_an_old_notice_is_not_called_untrue():
    flag = research.Point("flag:pledge:2026-01-01", research.AGAINST, "Shares pledged", "BSE")
    research.compare_with_last("TCS", [flag], "2026-01-02")
    assert research.compare_with_last("TCS", [], "2026-05-02") == {"day": "2026-01-02", "new": [], "gone": []}


def test_reasons_dates_and_what_is_left_out(three, give_prices):
    give_prices("BTC", [100.0] * 30)
    own("BTC", "CUB")  # CUB has no price and no numbers
    research.save_reason("TCS", "It grows slowly but surely")
    soon = (TODAY + timedelta(days=12)).isoformat()
    with database.connect() as db:
        db.execute("INSERT INTO events (symbol,date,kind,what,announced,source,url) VALUES "
                   "('TCS',?,'results','Board meeting on results',?,'BSE','https://example.com')", (soon, soon))
    found = holdings_research.build()
    tcs = next(c for c in found["companies"] if c["symbol"] == "TCS")
    assert tcs["reason"] == "It grows slowly but surely" and tcs["next_results"] == {"date": soon, "sure": True}
    assert set(found["no_reason"]) == {"RELIANCE", "ITC", "CUB"}
    assert found["left_out"] == ["Bitcoin"] and len(found["no_numbers"]) == len(found["no_price"]) == 1


def test_leo_and_the_api(three):
    answer = leo.ask("What do my companies have in common?")
    assert "Falling profit, or a loss at 2 of the companies owned" in answer["text"]
    assert "30% of your money" in answer["text"]
    found = TestClient(app, base_url="http://127.0.0.1").get("/portfolio/research").json()
    assert len(found["companies"]) == 3
    assert not database.rows("SELECT * FROM research_seen")
    # These still go where they went before.
    assert "in common" not in leo.ask("How risky is my portfolio?")["text"]


def test_the_page(three):
    page = lambda: AppTest.from_file(str(config.ROOT / "app/screens/companies_page.py"), default_timeout=60)  # noqa: E731
    screen = page().run()
    assert not screen.exception and any("first look" in m.value for m in screen.markdown)
    assert screen.selectbox[0].value == "ITC"  # the largest without a reason
    screen.text_area[0].input("People keep smoking")
    next(b for b in screen.button if b.label == "Save reason").click().run()
    assert not screen.exception and "Saved for ITC" in screen.success[0].value
    assert research.reason("ITC") == "People keep smoking" and screen.selectbox[0].value == "TCS"
    next(b for b in screen.button if b.label == "Let Leo sum it up").click().run()
    assert not screen.exception


def test_the_page_without_companies(give_prices):
    path = str(config.ROOT / "app/screens/companies_page.py")
    assert "Add your trades" in AppTest.from_file(path, default_timeout=60).run().markdown[-1].value
    give_prices("BTC", [100.0] * 30)
    own("BTC")
    screen = AppTest.from_file(path, default_timeout=60).run()
    assert not screen.exception and "no company behind it" in screen.markdown[-1].value
