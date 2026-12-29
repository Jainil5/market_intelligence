import pytest
from fastapi.testclient import TestClient

from api.main import app
from engine import config


@pytest.fixture
def api():
    return TestClient(app, base_url="http://127.0.0.1")


def test_add_a_holding_and_see_the_profit(api, give_prices):
    for price, date in ((3000, "2024-01-01"), (3400, "2024-02-01")):
        body = {"symbol": "RELIANCE", "quantity": 10, "price": price, "date": date}
        assert api.post("/portfolio/transactions", json=body).status_code == 201
    give_prices("RELIANCE", [3500, 3520])
    result = api.get("/portfolio").json()
    assert result["holdings"][0]["average_price"] == "3200.00"
    assert (result["total"]["paper_profit"], result["total"]["paper_profit_pct"]) == ("6400.00", "10.00")
    assert result["holdings"][0]["price_status"] == "end of day"


def test_errors_are_clear(api):
    assert api.get("/quotes/NOPE").status_code == 404
    sale = {"symbol": "TCS", "type": "sell", "quantity": 1, "price": 1, "date": "2024-01-01"}
    r = api.post("/portfolio/transactions", json=sale)
    assert r.status_code == 422 and "Cannot sell" in r.json()["detail"]
    r = api.post("/portfolio/import", files={"file": ("a.csv", b"symbol,quantity,price,date\nNOPE,1,1,2024-01-01")})
    assert r.status_code == 422 and "Row 2" in r.json()["errors"][0]


def test_other_websites_and_computers_are_refused(api, monkeypatch):
    assert api.get("/portfolio", headers={"Origin": "https://evil.example"}).status_code == 403
    assert api.get("/portfolio", headers={"Host": "evil.example"}).status_code == 403
    assert api.get("/portfolio", headers={"Origin": "http://localhost:3000"}).status_code == 200
    monkeypatch.setenv("MI_API_KEY", "secret")
    assert api.get("/portfolio").status_code == 401
    assert api.get("/portfolio", headers={"Host": "my-laptop", "X-API-Key": "secret"}).status_code == 200


def test_only_one_job_at_a_time(api, monkeypatch):
    monkeypatch.setattr("engine.download.prices", lambda **_: ["TCS: down"])
    run = api.post("/jobs/prices").json()["run_id"]
    assert api.get(f"/jobs/{run}").json()["detail"] == "TCS: down"
    from engine import database
    database.start_job("news")
    assert api.post("/jobs/news").status_code == 409


def test_watchlist(api):
    assert api.put("/watchlists/main/M&M").status_code == 204
    assert api.get("/watchlists/main").json()["items"] == [{"symbol": "M&M", "quote": None}]
    assert api.delete("/watchlists/main/M&M").status_code == 204
    assert api.get("/watchlists/main").json()["items"] == []


@pytest.mark.parametrize("mode", ["demo", "live"])
def test_every_page_opens_without_internet(monkeypatch, mode):
    from streamlit.testing.v1 import AppTest
    monkeypatch.setenv("MI_MODE", mode)
    for page in [config.ROOT / "app" / "Home.py", *sorted((config.ROOT / "app" / "screens").glob("*.py"))]:
        ran = AppTest.from_file(str(page), default_timeout=60).run()
        assert not ran.exception, page.name


def test_alerts(api):
    drafted = api.post("/alerts/draft", json={"text": "TCS above 4000"}).json()
    assert api.get("/alerts").json() == []
    body = {k: drafted[k] for k in ("symbol", "condition", "value")}
    made = api.post("/alerts", json=body).json()
    assert made["text"] == "Tata Consultancy Services Ltd.: price is at or above ₹4,000.00"
    assert api.patch(f"/alerts/{made['id']}?active=false").json()["active"] is False
    assert api.delete(f"/alerts/{made['id']}").status_code == 204
    assert api.delete(f"/alerts/{made['id']}").status_code == 404
    assert api.get("/briefs/morning").status_code == 200


def test_screener(api):
    got = api.post("/screener", json={"filters": {"rsi_14": [0, 100]}, "sectors": ["Technology"], "market": "US"})
    assert got.status_code == 200 and got.json()["matching"] == len(got.json()["stocks"])
    assert api.post("/screener", json={"filters": {"nope": [0, 1]}}).status_code == 422


def test_returns_and_tradebook(api, monkeypatch):
    monkeypatch.setattr("sources.yahoo.splits", lambda *_: [])
    assert api.get("/portfolio/returns").json()["stocks"] == []
    head = "symbol,isin,trade_date,exchange,segment,trade_type,quantity,price,trade_id\n"
    file = {"files": ("t.csv", head + "ITC,INE154A01025,2024-03-05,NSE,EQ,buy,5,400,1\n", "text/csv")}
    assert api.post("/portfolio/tradebook", files=file).json()["saved"] is False
    assert not [t for t in api.get("/portfolio/transactions").json() if t["symbol"] == "ITC"]
    api.post("/portfolio/tradebook", files=file, data={"dry_run": "false"})
    assert [t for t in api.get("/portfolio/transactions").json() if t["symbol"] == "ITC"]


def test_dividends_history_and_compare(api, give_prices, monkeypatch):
    monkeypatch.setenv("MI_MODE", "demo")
    from demo import seed
    seed.load()
    assert float(api.get("/portfolio/dividends").json()["total"]) > 0
    assert api.get("/portfolio/history").json()["days"][-1]["yours"] > 0
    assert api.get("/dividends/tcs").json()["dividends"][0]["amount"] == 45
    assert len(api.get("/compare?symbols=TCS&symbols=BTC").json()["lines"]) == 2
