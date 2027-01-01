from datetime import UTC, datetime, timedelta

import httpx
import numpy as np
import pytest

from engine import database
from leo import leo
from sources import base, news, sec_edgar
from tests.conftest import day


@pytest.fixture
def sec(monkeypatch):
    """A pretend SEC with one company. Returns the headers it was sent."""
    now, seen = datetime.now(UTC), []
    rows = [  # form, days ago, items, document
        ("4", 1, "", "a.xml"), ("8-K", 2, "2.02,9.01", "b.htm"), ("8-K", 3, "5.07", "c.htm"),
        ("10-Q/A", 4, "", "d.htm"), ("424B2", 5, "", "e.htm"), ("10-K", 200, "", "f.htm")]
    recent = {
        "form": [r[0] for r in rows], "items": [r[2] for r in rows], "primaryDocument": [r[3] for r in rows],
        "acceptanceDateTime": [(now - timedelta(days=r[1])).strftime("%Y-%m-%dT%H:%M:%S.000Z") for r in rows],
        "accessionNumber": [f"0000000001-26-00000{i}" for i in range(len(rows))]}

    def fake(url, params=None, headers=None):
        seen.append(headers["User-Agent"])
        if url == sec_edgar.TICKERS:
            return {"0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."}}
        assert url.endswith("/CIK0000320193.json")
        return {"filings": {"recent": recent}}
    monkeypatch.setattr(sec_edgar, "get_json", fake)
    monkeypatch.setattr(sec_edgar, "_tickers", (float("-inf"), {}))
    return seen


def test_only_filings_that_matter_are_kept(sec, monkeypatch):
    monkeypatch.setenv("MI_SEC_CONTACT", "Test User test@example.com")
    found = sec_edgar.filings("AAPL", "Apple Inc.", "AAPL")
    assert [f.title for f in found] == [
        "Apple Inc.: Company update (8-K): financial results",
        "Apple Inc.: Company update (8-K): shareholder vote results",
        "Apple Inc.: Quarterly report (10-Q/A), corrected"]
    assert found[0].url == "https://www.sec.gov/Archives/edgar/data/320193/000000000126000001/b.htm"
    assert sec_edgar.filings("NEW", "New", "NEW") == []
    assert all("test@example.com" in agent for agent in sec) and len(sec) == 2  # the company list is read once
    news.save(found)
    kept = [n["title"] for n in news.important(news.latest(["AAPL"]))]
    assert kept == [found[0].title, found[2].title]  # the vote results are routine


def feed(*titles):
    stamp = datetime.now(UTC).strftime("%a, %d %b %Y %H:%M:%S GMT")
    items = "".join(f"<item><title>{t}</title><link>https://example.com/{abs(hash(t))}</link>"
                    f"<pubDate>{stamp}</pubDate></item>" for t in titles)
    return httpx.Response(200, content=f"<rss version='2.0'><channel><title>x</title>{items}</channel></rss>".encode())


def test_yahoo_headlines_must_name_the_company(monkeypatch):
    monkeypatch.setattr(news, "get", lambda *_: feed("Visa signs a deal", "Apple and Visa team up", "Fed holds rates",
                                                     "Mastercard results"))
    found = news._stock_news("V", "Visa Inc.", "V")
    assert {f.title: f.symbols for f in found} == {
        "Visa signs a deal": ("V",), "Apple and Visa team up": ("AAPL", "V")}


def test_a_story_in_two_feeds_is_saved_once_with_both_links():
    stamp = f"{day(1)}T10:00:00+00:00"
    for symbol in ("V", "MA"):
        news.save([base.Item("Yahoo Finance", "news", "Card fees", "https://example.com/1", stamp, symbols=(symbol,))])
    assert [n["symbols"] for n in news.latest()] == [["MA", "V"]]


def test_a_source_that_is_down_is_not_asked_thirty_times(monkeypatch):
    asked = []

    def down(symbol, *_):
        asked.append(symbol)
        raise base.SourceError("down")
    stocks = [{"symbol": str(i), "name": "", "yahoo": ""} for i in range(30)]
    assert news._per_stock("SEC", down, stocks)[0] == 0
    assert asked == ["0", "1"]


@pytest.mark.parametrize("title,kept", [
    ("Tesla recalls 2 million cars", True), ("Meta to appeal smart glasses ruling", True),
    ("Oracle shares fall after results miss estimates", True), ("Apple cuts iPhone price by $100 in China", True),
    ("Should You Buy Nvidia Stock Before Jan. 5?", False), ("PepsiCo vs. Coca-Cola: which giant wins", False),
    ("$10,000 In Eli Lilly Became $79,700", False), ("Is Broadcom Stock a Buy Right Now?", False),
    ("If You Invested $1000 in Cisco 10 Years Ago", False)])
def test_opinion_is_not_evidence(title, kept):
    assert bool(news.important([{"kind": "news", "title": title}])) == kept


@pytest.mark.parametrize("headline,symbols", [
    ("Nvidia and Lilly gain", {"NVDA", "LLY"}), ("ExxonMobil finds oil", {"XOM"}),
    ("Coca-Cola HBC raises outlook", set()), ("P&G names new chief", {"PG"}), ("Meta wins case", {"META"})])
def test_us_names(headline, symbols):
    assert news.match(headline) == symbols


@pytest.mark.parametrize("hour,strength", [(15, "Strong"), (22, "Unclear")])
def test_a_filing_after_the_close_did_not_cause_the_days_move(give_prices, hour, strength):
    """15:00 UTC is during New York trading. 22:00 UTC is after it, all year round."""
    closes = list(100 * np.exp(np.cumsum(np.random.default_rng(1).normal(0, .01, 80))))
    give_prices("AAPL", [*closes, closes[-1] * 1.06], [1000.0] * 80 + [5000.0])
    news.save([base.Item("SEC EDGAR", "filing", "Apple Inc.: Company update (8-K): financial results",
                         "https://example.com/8k", f"{day(2)}T{hour}:00:00+00:00", symbols=("AAPL",))])
    assert leo.why_moved("AAPL")["strength"] == strength
    assert database.rows("SELECT * FROM explanations")
