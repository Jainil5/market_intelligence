import io
import zipfile
from decimal import Decimal as D

import httpx
import openpyxl
import pytest
from streamlit.testing.v1 import AppTest

from engine import config, database, portfolio, tax
from leo import leo
from sources import base, bse_prices
from tests.conftest import day


def add(kind, quantity, price, on, symbol="TCS", **more):
    return portfolio.add(symbol=symbol, type=kind, quantity=quantity, price=price, date=on, **more)


def year(name) -> dict:
    return next(y for y in tax.summary()["years"] if y["year"] == name)


def test_financial_year():
    assert [tax.year_of(d) for d in ("2025-03-31", "2025-04-01", "2000-01-01", "1999-12-31")] == [
        "2024-25", "2025-26", "1999-00", "1999-00"]


@pytest.fixture(autouse=True)
def fresh_try(monkeypatch):
    monkeypatch.setattr(tax, "_last_try", float("-inf"))


@pytest.mark.parametrize("bought,sold,long", [
    ("2024-01-10", "2025-01-10", False), ("2024-01-10", "2025-01-11", True),
    ("2024-02-29", "2025-02-28", False), ("2024-02-29", "2025-03-01", True)])
def test_more_than_twelve_months(bought, sold, long):
    assert tax.is_long(bought, sold) == long


def test_oldest_shares_first_and_rates_by_day_of_sale():
    add("buy", 10, 100, "2023-01-02")
    add("buy", 10, 200, "2024-05-02")
    add("sell", 12, 300, "2024-07-22")  # 10 long, 2 short, at the old rates
    add("sell", 3, 150, "2024-07-23")  # a short-term loss at the new rate
    y = year("2024-25")
    assert (y["long"]["net"], y["short"]["net"], y["short"]["losses"]) == (2000, 50, -150)
    assert {(r["kind"], r["rate_pct"]): r["net"] for r in y["by_rate"]} == {
        ("long", 10): 2000, ("short", 15): 200, ("short", 20): -150}
    assert (y["limit"], y["limit_used"], y["long_above_limit"]) == (125000, 2000, 0)
    assert tax.rate("long", "2026-05-01") == D("12.5") and tax.tax_free_limit("2023-24") == 100000


def test_losses():
    """A short-term loss lowers long-term gains. A long-term loss does not lower short-term gains."""
    add("buy", 100, 1000, "2023-01-02")
    add("sell", 100, 3000, "2025-05-02")  # +200000 long
    add("buy", 100, 1000, "2025-06-02", "ITC")
    add("sell", 100, 500, "2025-07-02", "ITC")  # -50000 short
    y = year("2025-26")
    assert (y["short_loss_used_on_long"], y["long_after_losses"], y["long_above_limit"]) == (50000, 150000, 25000)
    assert (y["short_loss_left"], y["long_loss_left"]) == (0, 0)
    add("buy", 1, 500000, "2023-01-02", "INFY")
    add("sell", 1, 100000, "2025-08-02", "INFY")  # -400000 long
    y = year("2025-26")
    assert (y["long_after_losses"], y["limit_used"], y["long_loss_left"], y["short_loss_left"]) == (0, 0, 200000, 50000)


def test_same_day_trades_do_not_use_up_old_shares():
    add("buy", 10, 100, "2023-01-02")
    add("buy", 5, 200, "2025-05-02")
    add("sell", 8, 210, "2025-05-02")
    y = year("2025-26")
    assert (y["same_day"]["net"], y["long"]["net"], y["short"]["sales"]) == (50, 330, 0)
    assert [s["rate"] for s in y["sales"] if s["kind"] == "same_day"] == [None]


def test_accounts_are_matched_apart():
    add("buy", 10, 100, "2023-01-02", account="A")
    add("buy", 10, 200, "2025-01-02", account="B")
    add("sell", 10, 210, "2025-05-02", account="B")
    assert year("2025-26")["short"]["net"] == 100


def test_bonus_or_split_is_asked_not_guessed():
    add("buy", 10, 100, "2023-01-02", source="tradebook")
    add("split", 2, 0, "2025-01-02", source="tradebook")
    add("sell", 5, 80, "2024-12-02")  # before it, so nothing is unclear
    add("sell", 8, 60, "2025-06-02")
    found = tax.summary()
    assert [(q["symbol"], q["date"], q["new_for_each_old"]) for q in found["questions"]] == [("TCS", "2025-01-02", 2)]
    assert year("2024-25")["long"]["net"] == -100 and not year("2024-25")["waiting"]
    assert year("2025-26")["waiting"] == ["TCS"] and not year("2025-26")["sales"]

    tax.answer("tcs", "2025-01-02", "split")  # 10 shares at 50, all from 2023
    assert year("2025-26")["long"]["net"] == 80 and not tax.summary()["questions"]
    tax.answer("TCS", "2025-01-02", "bonus")  # 5 at 100 from 2023, then 3 of 5 that cost nothing from January
    y = year("2025-26")
    assert (y["long"]["net"], y["short"]["net"]) == (-200, 180)
    with pytest.raises(database.NotFound):
        tax.answer("TCS", "2025-01-03", "bonus")
    with pytest.raises(ValueError):
        tax.answer("TCS", "2025-01-02", "gift")


def test_typed_split_is_trusted():
    add("buy", 10, 100, "2023-01-02")
    add("split", 5, 0, "2024-01-02")
    add("sell", 50, 30, "2025-06-02")
    assert not tax.summary()["questions"] and year("2025-26")["long"]["net"] == 500


@pytest.mark.parametrize("sold,cost", [(500, 300), (250, 250), (80, 100)])
def test_shares_from_before_february_2018(monkeypatch, sold, cost):
    """The price then was 600. After a 1 into 2 split that is 300 for each new share."""
    monkeypatch.setattr(bse_prices, "highs_2018", lambda: {"INE467B01": "600.00"})
    add("buy", 10, 200, "2017-01-02")
    add("split", 2, 0, "2020-01-01")
    add("sell", 20, sold, "2025-06-02")
    s = year("2025-26")["sales"][0]
    assert (s["cost"], s["paid"], s["gain"]) == (20 * cost, 2000, 20 * (sold - cost))


def test_unknown_price_of_2018_is_said():
    add("buy", 1, 200, "2017-01-02")
    add("sell", 1, 500, "2025-06-02")
    s = year("2025-26")["sales"][0]
    assert s["gain"] == 300 and "may be lower" in s["remark"]


def test_bse_file(monkeypatch):
    head = "SC_CODE,SC_NAME,SC_GROUP,SC_TYPE,HIGH,ISIN_CODE"
    rows = [f"{500000 + i},X,A ,Q,{i + 1}.50,INE{i:03d}{i // 1000}A0101" for i in range(1200)]
    rows += ["600001,X,A ,Q,999.00,INE0010A0101", "800001,BOND,F ,B,1.00,INE0020A0701"]

    def reply(lines):
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as pack:
            pack.writestr("a.CSV", "\n".join([head, *lines]))
        return lambda *_, **__: httpx.Response(200, content=out.getvalue())
    monkeypatch.setattr(bse_prices, "get", reply(rows))
    assert bse_prices.highs_2018()["INE0010A0"] == "2.50"
    monkeypatch.setattr(bse_prices, "get", reply(rows[:5]))
    with pytest.raises(base.SourceError):
        bse_prices.highs_2018()


def test_what_cannot_be_counted():
    add("buy", 10, 100, day(20), source="zerodha", account="Zerodha")
    add("sell", 5, 120, day(10), account="Zerodha")
    add("buy", 1, 100, day(20), "AAPL")
    add("sell", 1, 120, day(10), "AAPL")
    database.add_instrument("GOLDFUND", "GOLDFUND", "IN")
    add("buy", 1, 100, day(20), "GOLDFUND")
    add("sell", 1, 120, day(10), "GOLDFUND")
    found = tax.summary()
    assert [x["symbol"] for x in found["left_out"]] == ["TCS"] and found["not_covered"] == ["AAPL"]
    this = next(y for y in found["years"] if y["sales"])
    assert this["short"]["net"] == 20 and this["waiting"] == ["TCS"]
    words = " ".join(tax.warnings(found, this))
    assert "GOLDFUND" in words and "AAPL" in words and "Not complete" in words


def test_excel():
    add("buy", 10, 100, "2023-01-02")
    add("sell", 10, "150.5", "2025-06-02")
    book = openpyxl.load_workbook(io.BytesIO(tax.excel("2025-26")))
    assert book.sheetnames == ["Summary", "Sales", "Dividends"]
    head, row = [[c.value for c in r] for r in book["Sales"].iter_rows()]
    assert dict(zip(head, row, strict=True))["Gain, ₹"] == 505
    with pytest.raises(database.NotFound):
        tax.excel("1990-91")


def test_screen_api_and_leo(monkeypatch):
    from fastapi.testclient import TestClient

    from api.main import app
    add("buy", 10, 100, "2023-01-02", source="tradebook")
    add("split", 2, 0, "2025-01-02", source="tradebook")
    add("sell", 20, 80, "2025-06-02")
    screen = AppTest.from_file(str(config.ROOT / "app" / "screens" / "portfolio.py"), default_timeout=60)
    screen.session_state["portfolio-tab"] = "Tax"
    screen.session_state["tax-year"] = "2025-26"
    screen.run()
    assert not screen.exception and any("Not complete" in w.value for w in screen.warning)
    next(b for b in screen.button if b.label == "Split").click().run()
    assert not screen.exception and not any("Not complete" in w.value for w in screen.warning)
    assert {m.label: m.value for m in screen.metric}["Long-term gains"] == "+₹600"

    api = TestClient(app, base_url="http://127.0.0.1")
    assert api.get("/portfolio/tax?year=2025-26").json()["years"][0]["long"]["net"] == "600.00"
    assert api.get("/portfolio/tax.xlsx?year=2025-26").content[:2] == b"PK"
    change = {"symbol": "TCS", "date": "2025-01-02", "kind": "bonus"}
    assert api.post("/portfolio/tax/share-change", json=change).status_code == 204
    assert api.post("/portfolio/tax/share-change", json={**change, "date": "2025-01-09"}).status_code == 404
    answer = leo.ask("How much capital gains tax do I owe?")
    assert "a loss of ₹200" in answer["evidence"][0]["text"] and "do not work out" in answer["evidence"][-1]["text"]
