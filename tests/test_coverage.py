import csv
import time

import httpx
import pytest

from engine import alerts, database, download, market, portfolio
from pipeline import spark
from sources import base, news, nse, yahoo
from tests.conftest import day


def following(code="IN") -> set[str]:
    return {r["symbol"] for r in database.rows("SELECT symbol FROM tracked WHERE market = ?", (code,))}


def test_the_lists_in_the_repo_are_complete():
    rows = list(csv.DictReader(nse.FILE.open(encoding="utf-8")))
    counts = [sum(int(r["top"]) <= n for r in rows) for n in database.TOPS]
    assert all(abs(have - n) <= 5 for have, n in zip(counts, database.TOPS, strict=True))


def test_choosing_how_many_stocks_to_follow():
    assert database.top() == 100
    sizes = {}
    for n in database.TOPS:
        database.set_top(n)
        sizes[n] = following()
        assert abs(len(sizes[n]) - n - 1) <= 5  # one more for the Nifty index itself
    assert sizes[50] < sizes[100] < sizes[500]
    assert following("US") and following("CRYPTO") == {"BTC", "ETH"}
    with pytest.raises(ValueError):
        database.set_top(200)


def test_what_you_own_watch_or_added_is_always_followed():
    database.set_top(50)
    small = sorted(r["symbol"] for r in database.rows("SELECT symbol FROM index_members WHERE top = 500"))[:4]
    assert not following() & set(small)
    portfolio.add(symbol=small[0], type="buy", quantity=1, price=10, date="2024-01-02")
    database.watch("mine", small[1])
    alerts.create(small[2], "price_above", "5")
    database.add_instrument("MYSTOCK", "My Stock Ltd.", "IN")
    assert following() & {*small, "MYSTOCK"} == {*small[:3], "MYSTOCK"}
    assert database.search(small[3])[0]["symbol"] == small[3]  # the rest can still be looked up


def test_summaries_news_and_the_model_use_only_what_is_followed(give_prices):
    outside = database.rows("SELECT symbol, name FROM instruments JOIN index_members USING (symbol) "
                            "WHERE top = 500 AND name LIKE '% Bank Ltd.' ORDER BY symbol")[0]
    for symbol in ("TCS", outside["symbol"]):
        give_prices(symbol, [100.0, 101.0, 102.0])
    filing = base.Item("BSE", "filing", outside["name"], "https://example.com/1", f"{day(1)}T10:00:00+00:00")
    assert market.overview("IN")["count"] == len(market.table("IN")) == 1 and news.save([filing]) == 0
    database.set_top(500)
    assert market.overview("IN")["count"] == len(market.table("IN")) == 2 and news.save([filing]) == 1

    class Session:
        class read:
            parquet = staticmethod(__import__("pandas").read_parquet)
    assert set(spark.load_candles(Session)["symbol"]) == {"TCS", outside["symbol"]}
    database.set_top(50)
    assert set(spark.load_candles(Session)["symbol"]) == {"TCS"}


@pytest.fixture
def fetched(monkeypatch):
    seen = []
    monkeypatch.setattr(market, "refresh_usd_inr", lambda: None)
    monkeypatch.setattr(market, "refresh", seen.append)
    return seen


def test_a_second_download_only_fetches_what_is_missing(fetched, monkeypatch):
    database.set_top(50)
    monkeypatch.setattr(market, "is_old", lambda s: s != "TCS")
    steps = []
    assert download.prices(progress=lambda *step: steps.append(step)) == []
    assert "TCS" not in fetched and "INFY" in fetched and len(fetched) == len(set(fetched))
    assert steps[-1] == ("Prices", len(fetched), len(fetched))
    fetched.clear()
    download.prices(everything=True)
    assert "TCS" in fetched


def test_is_old(give_prices):
    assert market.is_old("TCS")
    give_prices("BTC", [1.0, 2.0])  # ends two days ago, and crypto trades every day
    assert market.is_old("BTC")


def test_it_stops_when_the_source_keeps_failing(fetched, monkeypatch):
    def down(symbol):
        fetched.append(symbol)
        time.sleep(0.02)  # a real answer takes longer still
        raise base.SourceError("answered 429")
    monkeypatch.setattr(market, "refresh", down)
    problems = download.prices()
    assert "stopped early" in problems[-1] and len(fetched) <= download.GIVE_UP_AFTER + 2 * download.WORKERS


def test_stopping_by_hand_drops_the_rest(monkeypatch):
    fetched = []

    def slow(symbol):
        fetched.append(symbol)
        time.sleep(0.02)  # a real answer takes longer still
    monkeypatch.setattr(market, "refresh", slow)

    def stop(*_):
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        download.prices(progress=stop)
    assert len(fetched) < 60


def test_company_reports_are_fetched_once_a_month(monkeypatch):
    asked = []

    def facts(symbol, _):
        asked.append(symbol)
        return [("shares", "2026-03-31", 1.0)]
    monkeypatch.setattr(yahoo, "fundamentals", facts)
    database.set_top(50)
    download.facts()
    assert "TCS.NS" in asked and not {"^NSEI", "BTC-USD"} & set(asked)
    asked.clear()
    download.facts()
    assert asked == []


def nse_list(symbols):
    return "Company Name,Industry,Symbol,Series,ISIN Code\n" + "\n".join(f"{s} Ltd.,Power,{s},EQ,X" for s in symbols)


def test_updating_the_lists(monkeypatch, tmp_path):
    names = [f"S{i}" for i in range(500)]
    monkeypatch.setattr(nse, "FILE", tmp_path / "list.csv")
    monkeypatch.setattr(database, "reload_lists", lambda: None)
    sent = {n: nse_list(names[:n]) for n in database.TOPS}
    monkeypatch.setattr(nse, "get", lambda url: httpx.Response(
        200, content=sent[int("".join(c for c in url if c.isdigit()))].encode()))
    assert len(nse.update()["joined"]) == 500
    sent[500] = nse_list([*names[:499], "NEWCO"])
    assert nse.update() == {"joined": ["NEWCO"], "left": ["S499"]}
    good = nse.FILE.read_text()
    for bad in ("<html>blocked</html>", nse_list(names[:300]), nse_list(["X" + n for n in names])):
        sent[500] = bad
        with pytest.raises(nse.SourceError):
            nse.update()
        assert nse.FILE.read_text() == good


def test_a_zerodha_share_gets_its_real_name_when_it_joins_a_list():
    with database.connect() as db:
        db.execute("UPDATE instruments SET name = 'ACE', sector = 'Unknown' WHERE symbol = 'ACE'")
        db.execute("DELETE FROM index_members WHERE symbol = 'ACE'")
    database.reload_lists()
    assert database.instrument("ACE")["name"].startswith("Action Construction")


@pytest.mark.parametrize("headline", ["Supreme Court (SCI) clears the ACE deal", "Clean energy: a FACT check",
                                      "Urban demand slows", "Trident submarine visits", "MCX gold rises"])
def test_ordinary_words_are_not_stocks_even_with_500_followed(headline):
    database.set_top(500)
    assert news.match(headline) == set()


def test_a_sister_company_is_only_matched_when_it_is_followed():
    text = "SBI Card profit rises, L&T Finance and NTPC Green gain"
    assert news.match(text) == set()
    database.set_top(500)
    assert news.match(text) == {"SBICARD", "LTF", "NTPCGREEN"}
