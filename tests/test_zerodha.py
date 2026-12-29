import hashlib
import json
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from streamlit.testing.v1 import AppTest

from brokers import zerodha
from engine import database, market, portfolio

PAGE = Path(__file__).parent.parent / "app" / "pages" / "1_Portfolio.py"


def holding(symbol, quantity, price, t1=0, exchange="NSE", **more):
    return {"tradingsymbol": symbol, "exchange": exchange, "quantity": quantity, "t1_quantity": t1,
            "average_price": price, "collateral_quantity": 0, "used_quantity": 0, "mtf": {"quantity": 0}, **more}


@pytest.fixture
def kite(monkeypatch):
    """A pretend Zerodha, answering as its documentation says."""
    zerodha.turn_on("key12345", "secret12345")
    calls, state = [], {"holdings": [holding("RELIANCE", 10, 1200.55, t1=5), holding("SBIN", 16, 801.78125)]}

    def answer(method, url, headers, timeout, **sent):
        path = urlsplit(url).path
        calls.append((method, path))
        assert url.startswith("https://api.kite.trade/") and headers["X-Kite-Version"] == "3"
        bad = httpx.Response(403, json={"status": "error", "message": "x", "data": None,
                                        "error_type": "TokenException"})
        if method == "POST":
            good = hashlib.sha256(b"key12345" + b"code" + b"secret12345").hexdigest()
            if sent["data"] != {"api_key": "key12345", "request_token": "code", "checksum": good}:
                return bad
            data = {"access_token": "tok"}
        elif method == "GET":
            assert headers["Authorization"] == "token key12345:tok"
            if state.get("fails"):
                return bad
            data = state["holdings"]
        else:
            assert sent["params"] == {"api_key": "key12345", "access_token": "tok"}
            data = True
        return httpx.Response(200, content=json.dumps({"status": "success", "data": data}))
    monkeypatch.setattr(httpx, "request", answer)
    return state, calls


def started() -> str:
    """Begin a login and return its state code, as Zerodha would send it back."""
    query = parse_qs(urlsplit(zerodha.login_url()).query)
    assert query["api_key"] == ["key12345"]
    return parse_qs(query["redirect_params"][0])["state"][0]


def held() -> dict:
    return {p["symbol"]: (p["quantity"], p["average_price"]) for p in portfolio.positions()}


def test_load_then_change_then_sell(kite):
    state, calls = kite
    found = zerodha.fetch("code", started())
    assert calls == [("POST", "/session/token"), ("GET", "/portfolio/holdings"), ("DELETE", "/session/token")]
    assert held() == {}  # nothing is saved by reading
    assert zerodha.save(found["holdings"]) == {"added": 2, "changed": 0, "removed": 0}
    assert held() == {"RELIANCE": (Decimal(15), Decimal("1200.55")), "SBIN": (Decimal(16), Decimal("801.78125"))}
    assert zerodha.save(found["holdings"]) == {"added": 0, "changed": 0, "removed": 0}

    state["holdings"] = [holding("RELIANCE", 20, 1250.0)]
    found = zerodha.fetch("code", started())
    assert zerodha.save(found["holdings"]) == {"added": 0, "changed": 1, "removed": 1}
    assert held() == {"RELIANCE": (Decimal(20), Decimal("1250.0"))}


def test_a_login_not_started_here_is_refused(kite):
    good = started()
    with pytest.raises(zerodha.ZerodhaError, match="not started here"):
        zerodha.fetch("code", "someone-elses-é")
    zerodha.fetch("code", good)
    with pytest.raises(zerodha.ZerodhaError, match="already used"):
        zerodha.fetch("code", good)


def test_errors_log_out_and_never_show_secrets(kite, monkeypatch):
    state, calls = kite
    state["fails"] = True
    with pytest.raises(zerodha.ZerodhaError, match="Log in again"):
        zerodha.fetch("code", started())
    assert calls[-1] == ("DELETE", "/session/token")

    def broken(*_, **sent):
        raise httpx.ConnectError(f"failed {sent}")
    monkeypatch.setattr(httpx, "request", broken)
    with pytest.raises(zerodha.ZerodhaError) as e:
        zerodha.fetch("code", started())
    assert "secret12345" not in str(e.value) and "key12345" not in str(e.value) and e.value.__suppress_context__


def test_the_token_and_keys_never_reach_the_database(kite):
    zerodha.save(zerodha.fetch("code", started())["holdings"])
    with database.connect() as db:
        dump = "\n".join(db.iterdump())
    assert "secret12345" not in dump and "key12345" not in dump and "'tok'" not in dump


def test_unclear_shares_are_pointed_out():
    found = zerodha.read([
        holding("TCS", 10, 100, collateral_quantity=4), holding("INFY", 0, 0, mtf={"quantity": 7}),
        holding("WIPRO", 5, 0), holding("BTC", 1, 10), holding("ITC", 0, 90)])
    assert list(found["holdings"]) == ["TCS"]
    text = "\n".join(found["check"])
    for part in ("4 pledged", "7 bought on margin", "WIPRO: left out", "BTC: left out"):
        assert part in text


def test_names_and_exchanges():
    found = zerodha.read([holding("SBIN-BE", 10, 100), holding("SBIN", 30, 200, exchange="BSE"),
                          holding("SMALLCO", 1, 5, exchange="BSE"), holding("BAJAJ-AUTO", 1, 9000)])["holdings"]
    assert (found["SBIN"]["quantity"], found["SBIN"]["price"]) == (40, 175)
    zerodha.save(found)
    assert database.instrument("SMALLCO")["yahoo"] == "SMALLCO.BO"
    assert set(held()) == {"SBIN", "SMALLCO", "BAJAJ-AUTO"}


@pytest.mark.parametrize("answer", [None, [{}], [holding("TCS", "x", 1)], [holding("TCS", -1, 1)], ["text"]])
def test_a_new_format_loads_nothing(answer):
    with pytest.raises(zerodha.ZerodhaError, match="new format"):
        zerodha.read(answer)


def test_only_rows_from_zerodha_are_touched():
    mine = portfolio.add(symbol="SBIN", type="buy", quantity=3, price=500, date="2024-01-02", account="Zerodha")
    portfolio.add(symbol="TCS", type="buy", quantity=3, price=500, date="2024-01-02")
    portfolio.add(symbol="TCS", type="sell", quantity=3, price=600, date="2024-01-03")
    new = zerodha.read([holding("SBIN", 3, 500), holding("TCS", 1, 700)])["holdings"]
    assert {c["symbol"]: c["elsewhere"] for c in zerodha.compare(new)} == {"SBIN": ["Zerodha"], "TCS": []}
    zerodha.save(new, leave_out=["SBIN"])
    assert held()["SBIN"][0] == 3 and held()["TCS"][0] == 1
    zerodha.save({})
    assert [t["id"] for t in portfolio.transactions("SBIN")] == [mine["id"]]


def test_todays_change_counts_from_the_last_close(give_prices):
    give_prices("SBIN", [100.0, 110.0])
    zerodha.save(zerodha.read([holding("SBIN", 10, 50)])["holdings"])
    with database.connect() as db:  # even if the price is from the day the holdings were loaded
        db.execute("UPDATE transactions SET date = ?", (market.quote("SBIN")["date"],))
    assert portfolio.summary()["total"]["today_change"] == 100


def test_the_screen_from_login_to_saved(kite):
    portfolio.add(symbol="SBIN", type="buy", quantity=16, price=800, date="2024-01-02")
    screen = AppTest.from_file(str(PAGE), default_timeout=60)
    screen.query_params["request_token"], screen.query_params["state"] = "code", started()
    screen.run()
    assert not screen.exception and "request_token" not in screen.query_params
    assert screen.multiselect[0].value == ["SBIN"]  # already added by hand, so not counted twice
    assert "RELIANCE" not in held()
    screen.button(key="zerodha-save").click().run()
    assert not screen.exception and "1 added" in screen.success[0].value
    assert held()["RELIANCE"][0] == 15 and held()["SBIN"][0] == 16


def test_off_forgets_the_keys(kite):
    assert zerodha.is_on()
    zerodha.turn_off()
    assert not zerodha.is_on()
