from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import numpy as np
import pandas as pd
import pytest

from engine import database, indicators, market
from sources import base, crypto, news, yahoo
from tests.conftest import day


def test_indicators_on_known_series():
    up = pd.Series(np.arange(1.0, 61))
    assert indicators.rsi(up).iloc[-1] == 100
    assert indicators.rsi(up[::-1].reset_index(drop=True)).iloc[-1] == 0
    flat = pd.Series([5.0] * 60)
    assert indicators.rsi(flat).iloc[-1] == 50
    assert indicators.macd(flat)["macd_hist"].iloc[-1] == 0
    b = indicators.bollinger(pd.Series([1.0, 3] * 10)).iloc[-1]
    assert (b.bb_mid, b.bb_upper, b.bb_lower) == (2, 4, 0)
    assert indicators.ema(pd.Series([1.0, 2, 3]), 3).iloc[-1] == pytest.approx(2.25)


def test_weekly_candles():
    d = pd.DataFrame({"date": ["2024-01-04", "2024-01-05", "2024-01-08"], "open": [1, 2, 3], "high": [9, 5, 4],
                      "low": [1, 0.5, 3], "close": [2, 3, 4], "volume": [10, 20, 30]})
    first = indicators.resample(d, "1w").iloc[0]
    assert (first.date, first.open, first.high, first.low, first.close, first.volume) == ("2024-01-05", 1, 9, .5, 3, 30)


def test_unfinished_days_are_never_saved():
    at = lambda text: datetime.fromisoformat(text)  # noqa: E731
    assert market.last_complete_day("IN", at("2024-01-10T09:00+00:00")) == date(2024, 1, 9)  # 14:30 in India
    assert market.last_complete_day("IN", at("2024-01-10T11:00+00:00")) == date(2024, 1, 10)
    assert market.last_complete_day("US", at("2024-01-10T21:00+00:00")) == date(2024, 1, 9)  # 16:00 in New York
    assert market.last_complete_day("CRYPTO", at("2024-01-10T23:59+00:00")) == date(2024, 1, 9)
    bars = pd.DataFrame({"date": [day(1), day(0)], "open": [1, 1], "high": [1, 1], "low": [1, 1], "close": [1, 1],
                         "volume": [1, 1]})
    assert market.save_candles("BTC", bars, "test") == 1


def test_quote_status_is_honest(give_prices):
    give_prices("BTC", [100, 110])
    assert market.quote("BTC")["status"] == "end of day"
    now = datetime.now(UTC)
    market.save_quote("BTC", Decimal("121"), now, "live", "Binance")
    q = market.quote("BTC")
    assert q["status"] == "live"
    assert q["change_pct"] is None  # our last close is two days old, so this is not "today's change"
    market.save_quote("BTC", Decimal("121"), now - timedelta(minutes=5), "live", "Binance")
    assert market.quote("BTC")["status"] == "delayed"


def test_binance_then_coinbase(monkeypatch):
    def fake(url, params=None):
        if "binance" in url:
            raise base.SourceError("blocked")
        if url.endswith("ticker"):
            return {"price": "50000.10", "time": "2024-01-10T00:00:00Z"}
        return [[1704844800, 1, 4, 2, 3, 9]]  # time, low, high, open, close, volume
    monkeypatch.setattr(crypto, "get_json", fake)
    bars, source = crypto.candles("BTC", 10)
    assert source == "Coinbase"
    assert bars.iloc[0].to_list() == ["2024-01-10", 2, 4, 1, 3, 9]
    assert crypto.quote("BTC")[0] == Decimal("50000.10")


def test_binance_pages(monkeypatch):
    pages = [[[i * 86_400_000, "1", "2", "0.5", "1.5", "9"] for i in range(1000)],
             [[1000 * 86_400_000, "1", "2", "0.5", "1.5", "9"]]]
    monkeypatch.setattr(crypto, "get_json", lambda *_: pages.pop(0))
    bars, source = crypto.candles("BTC", 1500)
    assert (len(bars), source, bars["date"].is_unique) == (1001, "Binance", True)


def test_yahoo_formats(monkeypatch):
    chart = {"chart": {"result": [{
        "meta": {"exchangeTimezoneName": "Asia/Kolkata", "regularMarketPrice": 101.5, "regularMarketTime": 1704880800},
        "timestamp": [1704858300], "indicators": {"quote": [
            {"open": [1], "high": [2], "low": [1], "close": [None], "volume": [5]}]}}]}}
    monkeypatch.setattr(yahoo, "get_json", lambda *_: chart)
    assert yahoo.candles("X", 5)[0].iloc[0]["date"] == "2024-01-10"
    assert yahoo.quote("X")[0] == Decimal("101.5")
    facts = {"timeseries": {"result": [
        {"meta": {"type": ["annualNetIncome"]},
         "annualNetIncome": [None, {"asOfDate": "2024-03-31", "reportedValue": {"raw": 5.0}}]},
        {"meta": {"type": ["trailingPeRatio"]}}]}}
    monkeypatch.setattr(yahoo, "get_json", lambda *_: facts)
    assert yahoo.fundamentals("X") == [("net_income", "2024-03-31", 5.0)]
    monkeypatch.setattr(yahoo, "get_json", lambda *_: {"chart": {"result": None}})
    with pytest.raises(base.SourceError):
        yahoo.candles("X", 5)


def test_one_broken_source_does_not_stop_the_rest(monkeypatch):
    def refresh(symbol):
        if symbol == "TCS":
            raise base.SourceError("down")
    monkeypatch.setattr(market, "refresh", refresh)
    monkeypatch.setattr(market, "refresh_usd_inr", lambda: None)
    assert market.refresh_many(["TCS", "INFY"]) == ["TCS: down"]


def test_overview_ignores_stale_symbols_and_indices(give_prices):
    give_prices("TCS", [100, 110])
    give_prices("INFY", [100, 95])
    give_prices("NIFTY50", [100, 101])
    old = pd.DataFrame({"date": [day(9), day(8)], "open": [1, 9], "high": [1, 9], "low": [1, 9], "close": [1, 9],
                        "volume": [1, 1]})
    market.save_candles("ITC", old, "test")
    view = market.overview("IN")
    assert (view["count"], view["advancers"], view["decliners"]) == (2, 1, 1)
    assert [g["symbol"] for g in view["gainers"]] == ["TCS"]
    assert [i["symbol"] for i in view["indices"]] == ["NIFTY50"]


@pytest.mark.parametrize("headline,symbols", [
    ("Reliance Industries Ltd - 500325 - Board Meeting", {"RELIANCE"}),
    ("Reliance Power shares jump", set()),
    ("SBI Life Insurance profit up", {"SBILIFE"}),
    ("SBI cuts lending rates, HDFC Bank follows", {"SBIN", "HDFCBANK"}),
    ("HDFC Life Insurance results", {"HDFCLIFE"}),
    ("L&T and M&M gain", {"LT", "M&M"}),
    ("apple growers in Himachal protest", set()),
    ("Apple unveils a phone", {"AAPL"}),
    ("BSE announces new holiday list", set()),
    ("Adani Power wins bid", {"ADANIPOWER"}),
    ("Bitcoin tops record", {"BTC"}),
    ("Trent Boult takes five wickets", set()),
    ("Nifty 50 ends flat", {"NIFTY50"}),
])
def test_news_matching(headline, symbols):
    assert news.match(headline) == symbols


RSS = b"""<rss version="2.0"><channel><title>x</title>
<item><title>Infosys &lt;b&gt;wins&lt;/b&gt; deal</title><link>https://example.com/1</link>
  <pubDate>Wed, 10 Jan 2024 10:00:00 +0530</pubDate></item>
<item><title>No date</title><link>https://example.com/2</link></item>
<item><title>Bad link</title><link>javascript:alert(1)</link><pubDate>Wed, 10 Jan 2024 10:00:00 GMT</pubDate></item>
</channel></rss>"""


def test_feed_reading_and_no_duplicates():
    items = news.parse("Test", "news", RSS)
    assert [(i.title, i.published_at) for i in items] == [("Infosys wins deal", "2024-01-10T04:30:00+00:00")]
    assert (news.save(items), news.save(items)) == (1, 0)
    assert news.latest(["INFY"])[0]["symbols"] == ["INFY"]
    assert news.latest(["TCS"]) == []
    assert news.latest([]) == []


def test_search():
    assert database.search("reliance")[0]["symbol"] == "RELIANCE"
    assert database.search("V")[0]["symbol"] == "V"
    assert database.search("%") == []
