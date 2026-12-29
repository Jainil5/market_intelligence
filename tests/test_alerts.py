from datetime import UTC, datetime
from decimal import Decimal

import httpx
import pytest

from engine import alerts, database, market, notify, portfolio
from leo import briefs, client, draft_alert
from sources import news
from tests.conftest import day
from worker import main as worker


def price_now(value, symbol="RELIANCE"):
    market.save_quote(symbol, Decimal(str(value)), datetime.now(UTC), "delayed", "test")


@pytest.fixture
def reliance(give_prices):
    give_prices("RELIANCE", [100.0 + i % 3 for i in range(60)])


def test_fires_once_per_event_and_again_only_after_moving_back(reliance):
    alerts.create("RELIANCE", "price_above", 110)
    fired = []
    for price in (105, 110, 112, 109.5, 111, 108, 111):  # 109.5 is only a wobble; 108 is clearly back
        price_now(price)
        fired.append(alerts.check())
    assert fired == [0, 1, 0, 0, 0, 0, 1]
    message = notify.latest()[0]
    assert message["title"] == "Alert: Reliance Industries Ltd.: price is at or above ₹110.00"
    assert "₹111.00" in message["text"] and "delayed" in message["text"]


def test_buy_price_alerts(reliance):
    alerts.create("RELIANCE", "down_from_buy_price", 10)
    price_now(50)
    assert alerts.check() == 0  # nothing is owned
    portfolio.add(symbol="RELIANCE", type="buy", quantity=1, price=200, date="2024-01-01")
    price_now(181)
    assert alerts.check() == 0
    price_now(180)
    assert alerts.check() == 1
    assert "10.0% below your average buy price of ₹200.00" in notify.latest()[0]["text"]


def test_rsi_includes_the_latest_price(reliance):
    alerts.create("RELIANCE", "rsi_above", 80)
    assert alerts.check() == 0
    price_now(200)
    assert alerts.check() == 1


def test_paused_and_stale_alerts_stay_quiet(reliance):
    a = alerts.create("RELIANCE", "price_above", 50)
    alerts.set_active(a["id"], False)
    assert alerts.check() == 0
    alerts.set_active(a["id"], True)
    with database.connect() as db:
        db.execute("UPDATE candles SET date = date(date, '-30 day')")
    assert alerts.check() == 0
    alerts.delete(a["id"])
    with pytest.raises(database.NotFound):
        alerts.get(a["id"])


@pytest.mark.parametrize("args", [("NOPE", "price_above", 1), ("TCS", "odd", 1), ("TCS", "price_above", 0),
                                  ("TCS", "rsi_above", 100), ("TCS", "price_above", "NaN"),
                                  ("TCS", "down_from_buy_price", 100)])
def test_bad_alerts_are_refused(args):
    with pytest.raises((ValueError, database.NotFound)):
        alerts.create(*args)


@pytest.mark.parametrize("text,condition,value", [
    ("Tell me when Reliance goes above 3,000", "price_above", "3000"),
    ("alert me if tcs rsi drops below 30", "rsi_below", "30"),
    ("bitcoin over 1.5 lakh", "price_above", "150000"),
    ("BTC falls under 60k", "price_below", "60000"),
    ("Infosys down 10% from my buy price", "down_from_buy_price", "10"),
    ("Nifty 50 above 25000", "price_above", "25000")])
def test_plain_language(text, condition, value):
    drafted = draft_alert.draft(text)
    assert (drafted["condition"], drafted["value"]) == (condition, value)
    assert alerts.every() == []  # only a draft


def test_unclear_sentences_and_the_ai(monkeypatch):
    for text in ("tell me when it goes above 30", "Reliance or TCS above 3000", "Reliance hits 3000",
                 "Reliance up 5%", "Reliance looks nice"):
        with pytest.raises(ValueError):
            draft_alert.draft(text)
    monkeypatch.setattr(client, "write", lambda *_: '{"symbol":"RELIANCE","condition":"price_above","value":3000}')
    assert draft_alert.draft("Reliance hits 3000")["condition"] == "price_above"
    with pytest.raises(ValueError):  # the AI brought its own number
        draft_alert.draft("Reliance hits 2500")


class Telegram:
    def __init__(self, monkeypatch):
        self.sent, self.up, self.updates = [], True, []
        monkeypatch.setattr(httpx, "post", self.post)

    def post(self, url, json, timeout):
        if not self.up:
            raise httpx.ConnectError(f"failed {url}")
        if url.endswith("getUpdates"):
            return httpx.Response(200, json={"ok": True, "result": self.updates})
        self.sent.append(json)
        return httpx.Response(200, json={"ok": True, "result": {}})


def say(text, key=None):
    with database.connect() as db:
        notify.queue(db, "alert", text, "body", key)


def test_telegram_is_off_until_the_right_person_turns_it_on(monkeypatch):
    telegram = Telegram(monkeypatch)
    say("before")
    notify.deliver()
    assert telegram.sent == []
    stranger = {"message": {"text": "hello", "chat": {"id": 666, "type": "private"}}}
    telegram.updates = [stranger]
    with pytest.raises(notify.TelegramError, match="not received"):
        notify.telegram_on("SECRET", "mi-1")
    telegram.updates = [{"message": {"text": "mi-1", "chat": {"id": 7, "type": "private"}}}, stranger]
    with database.connect() as db:
        db.execute("UPDATE notifications SET created_at = '2000-01-01T00:00:00+00:00'")
    notify.telegram_on("SECRET", "mi-1")
    say("after")
    notify.deliver()
    notify.deliver()
    assert [(m["chat_id"], m["text"]) for m in telegram.sent] == [("7", "after\n\nbody")]
    assert "SECRET" not in str(database.rows("SELECT * FROM settings"))
    notify.telegram_off()
    say("later")
    notify.deliver()
    assert len(telegram.sent) == 1


def test_telegram_retries_and_never_leaks_the_token(monkeypatch, caplog):
    telegram = Telegram(monkeypatch)
    telegram.updates = [{"message": {"text": "mi-1", "chat": {"id": 7, "type": "private"}}}]
    notify.telegram_on("SECRET", "mi-1")
    say("x")
    telegram.up = False
    notify.deliver()
    assert "could not be reached" in caplog.text and "SECRET" not in caplog.text
    telegram.up = True
    notify.deliver()
    assert len(telegram.sent) == 1


def test_briefs(reliance, give_prices):
    give_prices("NIFTY50", [100.0] * 20 + [110.0])
    portfolio.add(symbol="RELIANCE", type="buy", quantity=10, price=90, date="2024-01-01")
    stamp = datetime.now(UTC).isoformat(timespec="seconds")
    news.save([news.Item("BSE", "filing", f"Reliance Industries Ltd (500325): {t}", f"https://example.com/{t}", stamp,
                         symbols=("RELIANCE",))
               for t in ("Results", "Closure of Trading Window")])
    text = briefs.morning(datetime.now(UTC).date())
    assert "worth ₹1,020" in text and "Reliance Industries Ltd. rose 1.0%" in text and "Results" in text
    assert "Trading Window" not in text
    assert "Nifty 50 Index rose 10.0%" in briefs.weekly(datetime.now(UTC).date())


def test_briefs_are_made_once_and_at_the_right_time():
    at = lambda text: datetime.fromisoformat(text).replace(tzinfo=briefs.INDIA)  # noqa: E731
    worker.brief_job(at("2024-01-05T07:59"))
    assert notify.latest() == []
    worker.brief_job(at("2024-01-05T08:00"))
    worker.brief_job(at("2024-01-05T09:00"))
    assert len(notify.latest()) == 1
    worker.brief_job(at("2024-01-06T09:00"))  # a Saturday
    assert [n["title"].split(",")[0] for n in notify.latest()] == ["Weekly report", "Morning brief", "Morning brief"]


def test_worker_check_is_recorded(reliance):
    worker.alerts_job()
    assert database.rows("SELECT * FROM settings")[0]["key"] == "worker_seen"


def test_market_table(give_prices):
    give_prices("TCS", [100.0] * 40 + [110.0])
    give_prices("INFY", [100.0, 90.0])
    rows = market.table("IN")
    assert [r["symbol"] for r in rows] == ["TCS", "INFY"]
    assert (rows[0]["change_1d_pct"], rows[0]["change_1mo_pct"], rows[0]["change_1y_pct"]) == (10, 10, None)
    assert (rows[1]["from_1y_high_pct"], rows[1]["rsi_14"], rows[1]["date"]) == (-10, None, day(2))
