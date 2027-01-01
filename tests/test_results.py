"""Results day: reading NSE's files, filling the gap in Yahoo's quarters, and never comparing what does not match."""

from datetime import UTC, date, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from api.main import app
from engine import database, filings, market, notify, portfolio, research, results_day
from leo import leo, worry
from sources import base, nse_results, yahoo

CR = 1e7


def xbrl(symbol="RELIANCE", start="2026-07-01", end="2026-09-30", year="2026-04-01", kind="Consolidated",
         quarter=None, so_far=None, extra="", currency="INR"):
    """The same shape as a real filing: OneD is the quarter, FourD the year so far."""
    lines = lambda span, facts: "".join(f'<c:{k} contextRef="{span}">{v}</c:{k}>' for k, v in facts.items())  # noqa: E731
    quarter = quarter or {"RevenueFromOperations": 1200 * CR, "ProfitLossForPeriod": 130 * CR,
                          "ProfitOrLossAttributableToOwnersOfParent": 120 * CR, "ExceptionalItemsBeforeTax": 0}
    so_far = so_far or {"RevenueFromOperations": 2300 * CR, "ProfitLossForPeriod": 250 * CR,
                        "ProfitOrLossAttributableToOwnersOfParent": 230 * CR}
    context = lambda name, a, b, more="": (  # noqa: E731
        f'<x:context id="{name}"><x:entity><x:identifier scheme="s">{symbol.replace("&", "&amp;")}</x:identifier>'
        f'</x:entity><x:period><x:startDate>{a}</x:startDate><x:endDate>{b}</x:endDate></x:period>{more}</x:context>')
    about = {"DateOfEndOfReportingPeriod": end, "NatureOfReportStandaloneConsolidated": kind}
    return f"""<?xml version="1.0"?><x:xbrl xmlns:x="http://www.xbrl.org/2003/instance" xmlns:c="http://c">
        {context("Part", start, end, "<x:scenario>one segment</x:scenario>")}{context("OneD", start, end)}
        {context("FourD", year, end)}
        <c:RevenueFromOperations contextRef="Part">1</c:RevenueFromOperations>
        {lines("OneD", {"Symbol": symbol.replace("&", "&amp;"), "DescriptionOfPresentationCurrency": currency, **about,
                        **quarter})}{lines("FourD", {**about, **so_far})}{extra}</x:xbrl>""".encode()


def feed(*items):
    return ("<rss><channel>" + "".join(
        f"<item><title>{name}</title><link>{nse_results.FILES}{file}</link><pubDate>{at}</pubDate></item>"
        for name, file, at in items) + "</channel></rss>").encode()


@pytest.fixture
def nse(monkeypatch):
    """NSE's site with the given files. Returns what was asked for."""
    monkeypatch.setattr(base, "PAUSE_SECONDS", 0)
    results_day._asked.clear()

    def use(listed, **files):
        asked = []

        def get(url, **_):
            asked.append(url.rsplit("/", 1)[-1])
            body = listed if url == nse_results.FEED else files.get(asked[-1].removesuffix(".xml"))
            if body is None:
                raise httpx.ConnectError("down")
            return httpx.Response(200, content=body, request=httpx.Request("GET", url))
        monkeypatch.setattr(httpx, "get", get)
        return asked
    return use


def yahoo_numbers(symbol="RELIANCE", revenue=None, profit=None, year=None):
    """In crore, by quarter end. `year` is (end, revenue, profit)."""
    rows = [("quarter_revenue", e, v * CR) for e, v in (revenue or {}).items()]
    rows += [("quarter_profit", e, v * CR) for e, v in (profit or {}).items()]
    if year:
        rows += [("revenue", year[0], year[1] * CR), ("net_income", year[0], year[2] * CR)]
    market.save_fundamentals(symbol, rows, "test")


LAST_YEAR = {"revenue": {"2025-06-30": 900, "2025-12-31": 1050, "2026-03-31": 1100, "2026-06-30": 1100},
             "profit": {"2025-06-30": 90, "2025-12-31": 105, "2026-03-31": 110, "2026-06-30": 110},
             "year": ("2026-03-31", 4050, 405)}


def filed(at="2026-10-16T14:00:00+00:00", **more):
    filings.save(nse_results.parse(xbrl(**more)), nse_results.Filed("x", nse_results.FILES + "a.xml", at))


def test_reading_a_filing():
    r = nse_results.parse(xbrl(quarter={"RevenueFromOperations": 1200 * CR, "ProfitLossForPeriod": 130 * CR,
                                        "ProfitOrLossAttributableToOwnersOfParent": 120 * CR,
                                        "ExceptionalItemsBeforeTax": -50 * CR}))
    assert (r.symbol, r.end, r.consolidated) == ("RELIANCE", "2026-09-30", True)
    assert (r.revenue, r.profit, r.one_time) == (1200 * CR, 120 * CR, -50 * CR)  # the owners' part of the profit
    assert (r.before_revenue, r.before_profit) == (1100 * CR, 110 * CR)
    alone = nse_results.parse(xbrl(kind="Standalone", quarter={"ProfitLossForPeriod": 7,
                                                               "ProfitOrLossAttributableToOwnersOfParent": 0}))
    assert (alone.profit, alone.revenue, alone.consolidated) == (7, None, False)


def test_a_bank_counts_interest_paid():
    bank = {"InterestEarned": 900, "Income": 1000, "InterestExpended": 600, "ProfitLossForThePeriod": 90,
            "ProfitLossAfterTaxesMinorityInterestAndShareOfProfitLossOfAssociates": 95}
    r = nse_results.parse(xbrl(symbol="J&KBANK", quarter=bank))
    assert (r.symbol, r.revenue, r.profit) == ("J&KBANK", 400, 95)


def test_half_years_and_other_currencies_are_left_out():
    assert nse_results.parse(xbrl(start="2026-04-01")) is None
    assert nse_results.parse(xbrl(currency="USD")) is None


def test_the_missing_quarter_is_worked_out():
    yahoo_numbers(**LAST_YEAR)
    facts, worked_out, _ = research.facts("RELIANCE")
    assert dict(facts["quarter_revenue"])["2025-09-30"] == 1000 * CR and worked_out == {"2025-09-30"}
    assert dict(facts["quarter_profit"])["2025-09-30"] == 100 * CR


@pytest.mark.parametrize("quarters,year", [
    ({"2025-06-30": 90, "2025-12-31": 105}, 405),  # two are missing
    ({"2025-06-30": 90, "2025-12-31": 105, "2026-03-31": 110}, 4000),  # the year is counted in another way
    ({"2025-06-30": 90, "2025-12-31": 105, "2026-03-31": 110}, 250)])  # would make a loss out of nowhere
def test_nothing_is_worked_out_from_numbers_that_do_not_fit(quarters, year):
    assert filings._work_out(quarters, {"2026-03-31": year}) == {}


def test_a_filing_is_compared_when_both_sources_agree():
    yahoo_numbers(**LAST_YEAR)
    filed()
    r = results_day.build("RELIANCE")
    assert (r["end"], r["source"], r["group"]) == ("2026-09-30", "NSE filing", True)
    assert r["revenue"]["change_pct"] == pytest.approx(20) and r["profit"]["change_pct"] == pytest.approx(20)
    assert r["margin_pct"]["now"] == pytest.approx(10) and any("worked out" in n for n in r["notes"])
    assert "up 20% on a year before" in results_day.summary(r)


def test_a_filing_that_counts_differently_is_not_compared():
    yahoo_numbers(**LAST_YEAR)
    filed(so_far={"RevenueFromOperations": 2320 * CR, "ProfitOrLossAttributableToOwnersOfParent": 300 * CR})
    r = results_day.build("RELIANCE")
    assert r["end"] == "2026-09-30" and r["revenue"]["now"] == 1200 * CR
    assert r["revenue"]["change_pct"] is None and r["changed"] is None
    assert any("no comparison yet" in n for n in r["notes"])
    # once Yahoo has the quarter too, its own numbers are used
    yahoo_numbers(revenue={**LAST_YEAR["revenue"], "2026-09-30": 1190},
                  profit={**LAST_YEAR["profit"], "2026-09-30": 120}, year=LAST_YEAR["year"])
    assert results_day.build("RELIANCE")["revenue"]["change_pct"] == pytest.approx(19)


def test_only_followed_companies_are_read_and_the_group_wins(nse):
    asked = nse(feed(("Reliance Industries Limited", "group.xml", "16-Oct-2026 19:36:44"),
                     ("Tiny Unknown Limited", "tiny.xml", "16-Oct-2026 19:36:00"),
                     ("Reliance Industries Limited", "alone.xml", "16-Oct-2026 19:20:00")),
                group=xbrl(), alone=xbrl(kind="Standalone", quarter={"ProfitLossForPeriod": 1}))
    assert filings.refresh() == [] and "tiny.xml" not in asked
    [found] = filings.filed("RELIANCE")
    assert found["consolidated"] and found["filed_at"] == "2026-10-16T13:50:00+00:00"  # when the first one came
    before = len(asked)
    filings.refresh()
    assert len(asked) == before + 1  # only the list again


def test_a_broken_file_does_not_stop_the_others(nse):
    nse(feed(("Reliance Industries Limited", "good.xml", "16-Oct-2026 19:36:44"),
             ("Reliance Industries Limited", "bad.xml", "16-Oct-2026 19:20:00")), good=xbrl(), bad=b"<x")
    [problem] = filings.refresh()
    assert "new format" in problem and filings.filed("RELIANCE")
    nse(b"<html>blocked")
    assert "new format" in filings.refresh()[0]


@pytest.mark.parametrize("hour,day,change", [(8, 1, 10), (11, 2, -10)])  # 13:30 and 16:30 in India; it closes at 15:30
def test_the_first_session_that_could_know(give_prices, hour, day, change):
    give_prices("RELIANCE", [100.0] * 60 + [110.0, 99.0])
    give_prices("NIFTY50", [1000.0] * 62)
    bars = market.candles("RELIANCE")["date"]
    said = {"day": bars.iloc[-2], "at": f"{bars.iloc[-2]}T{hour:02}:00:00+00:00"}
    move = results_day.reaction("RELIANCE", said)
    assert move["change_pct"] == pytest.approx(change) and move["day"] == bars.iloc[-3 + day]
    assert move["index_pct"] == 0 and move["sessions"] == 1
    # without an hour it can be either session, so both are counted together
    assert results_day.reaction("RELIANCE", {**said, "at": None})["change_pct"] == pytest.approx(-1)
    assert results_day.reaction("RELIANCE", {"day": bars.iloc[-1], "at": f"{bars.iloc[-1]}T12:00:00+00:00"}) is None


def own(symbol="RELIANCE"):
    portfolio.add(symbol=symbol, type="buy", quantity=1, price=100, date="2024-01-02", note="Profit will keep growing")


def recently(days=1):
    """A quarter that ended lately and was filed `days` ago, with a year of Yahoo's numbers before it."""
    now = datetime.now(UTC)
    month = (now - timedelta(days=10)).date().replace(day=1)  # so that the quarter ended 11 days ago or more
    ends = filings._quarters((month - timedelta(days=1)).isoformat())
    before = date.fromisoformat(ends[3]).replace(day=1) - timedelta(days=1)
    older = [(before.replace(day=1) - timedelta(days=32)).replace(day=1).isoformat()]
    known = {e: 100 for e in [*ends[1:], older[0]]}
    yahoo_numbers(revenue={e: v * 10 for e, v in known.items()}, profit=known)
    start = (date.fromisoformat(ends[1]) + timedelta(days=1)).isoformat()
    return ends, start, (now - timedelta(days=days)).isoformat(timespec="seconds")


def save_new(end, start, at, kind="Consolidated"):
    r = nse_results.Result("RELIANCE", end, kind == "Consolidated", 1200 * CR, 80 * CR, None, 1000 * CR, 100 * CR)
    filings.save(r, nse_results.Filed("x", nse_results.FILES + f"{kind}.xml", at))


def test_one_message_for_each_new_report():
    own()
    ends, start, at = recently()
    save_new(ends[0], start, at)
    assert results_day.tell() == 1 and results_day.tell() == 0
    [message] = notify.latest()
    assert message["title"] == "Results: Reliance Industries Ltd." and "₹80.0 crore" in message["text"]
    look = [i for i in worry.build()["look"] if i["kind"] == "results"]
    assert look and "gave its results" in look[0]["title"]


def test_the_first_day_counts_in_india():
    yahoo_numbers(**LAST_YEAR)
    with database.connect() as db:
        db.execute("INSERT INTO events (symbol,date,kind,what,announced,source,url) VALUES "
                   "('RELIANCE','2026-10-15','results','Board meeting on results','2026-10-01','BSE','https://example.com')")
    filed()
    assert results_day.build("RELIANCE")["announced"]["day"] == "2026-10-15"


def test_a_loss_is_called_a_loss():
    yahoo_numbers(profit={"2025-09-30": -50, "2026-09-30": -80})
    assert "Net loss ₹80.0 crore, against a loss of ₹50.0 crore a year before" in results_day.summary(
        results_day.build("RELIANCE"))


def test_old_news_and_half_the_story_are_not_told():
    own()
    ends, start, at = recently(days=20)
    save_new(ends[0], start, at)
    assert results_day.tell() == 0
    with database.connect() as db:
        db.execute("DELETE FROM filed_results")
    just_now = (datetime.now(UTC) - timedelta(minutes=5)).isoformat(timespec="seconds")
    save_new(ends[0], start, just_now, "Standalone")  # the group's figures may follow in minutes
    assert results_day.tell() == 0


def test_figures_that_are_late(nse, monkeypatch):
    own()
    ends, *_ = recently()
    today = results_day.events.today().isoformat()
    with database.connect() as db:
        db.execute("DELETE FROM fundamentals WHERE period_end > ?", (ends[2],))
        db.execute("INSERT INTO events (symbol,date,kind,what,announced,source,url) VALUES "
                   "('RELIANCE',?,'results','Board meeting on results',?,'BSE','https://example.com')", (today, today))
    assert [w["symbol"] for w in results_day.waiting()] == ["RELIANCE"] and results_day.due()
    nse(feed())
    times = []
    monkeypatch.setattr(yahoo, "fundamentals", lambda *_: times.append(1) or [("quarter_profit", ends[0], 5 * CR)])
    assert results_day.refresh() == [] and len(times) == 1 and results_day.waiting() == []
    assert results_day.build("RELIANCE")["announced"]["day"] == today


def test_what_the_results_changed():
    quarters = ["2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30"]
    yahoo_numbers(revenue=dict.fromkeys(quarters, 1000), profit=dict(zip(quarters, [100, 100, 100, 100, 130, 60],
                                                                         strict=True)))
    changed = results_day.build("RELIANCE")["changed"]
    assert [p["side"] for p in changed["new"]] == ["against"] and "fell 40.0%" in changed["new"][0]["text"]
    assert [p["side"] for p in changed["gone"]] == ["for"] and "rose 30.0%" in changed["gone"][0]["text"]


def test_leo_api_and_nothing_to_say():
    assert results_day.build("TCS") is None
    assert "no quarterly figures" in leo.ask("How were the results of TCS?")["text"]
    yahoo_numbers(**LAST_YEAR)
    own()
    answer = leo.ask("How were the results of Reliance?")
    assert "Net profit ₹110 crore, up 22% on a year before" in answer["text"] and "Profit will keep" in answer["text"]
    api = TestClient(app, base_url="http://127.0.0.1")
    assert [r["symbol"] for r in api.get("/results").json()["reports"]] == ["RELIANCE"]
    assert api.get("/results", params={"symbol": "BTC"}).json() == {"reports": [], "waiting": []}
    from connector.main import get_results
    assert "reason" not in get_results("RELIANCE")
    with pytest.raises(ValueError, match="not a company"):
        results_day.build("NIFTY50")
