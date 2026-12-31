"""The economy, bets and mood: what is counted, what is left out, and what happens when a site is down."""

import json
from datetime import UTC, datetime, timedelta

import httpx
import pandas as pd
import pytest

from engine import database, outside
from leo import leo
from sources import base, polymarket, stocktwits, yahoo


def ago(hours):
    return (datetime.now(UTC) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def message(who, mood, hours=1):
    return {"user": {"id": who}, "created_at": ago(hours), "entities": {"sentiment": mood and {"basic": mood}}}


def event(title="Fed Decision in March?", volume=50_000, days=30, **more):
    yes = lambda name, p, closed=False: {  # noqa: E731
        "groupItemTitle": name, "closed": closed, "outcomes": '["Yes", "No"]',
        "outcomePrices": json.dumps([str(p), str(1 - p)])}
    return {"title": title, "volume": volume, "closed": False, "endDate": ago(-24 * days),
            "markets": [yes("Cut", .2), yes("No change", .795), yes("Over", 1, True)], **more}


@pytest.fixture
def web(monkeypatch):
    """Answers by site; what is not listed is down. Returns the addresses that were asked."""
    monkeypatch.setattr(base, "PAUSE_SECONDS", 0)

    def use(**sites):
        asked = []

        def get(url, **_):
            asked.append(url)
            for name, answer in sites.items():
                if name in url:
                    return httpx.Response(200, json=answer, request=httpx.Request("GET", url))
            raise httpx.ConnectError("down")
        monkeypatch.setattr(httpx, "get", get)
        return asked
    return use


def test_each_person_counts_once_with_their_newest_mark(web):
    web(stocktwits={"messages": [message(1, "Bearish"), message(1, "Bullish"), message(2, None), message(3, "Bullish"),
                                 message(4, "Bullish", hours=24 * 8), *(message(n, "Bullish") for n in range(10, 17))]})
    mood = outside.about("AAPL")["mood"]
    assert (mood["people"], mood["bullish"], mood["enough"]) == (9, 8, True)
    assert "8 expect the price to rise and 1" in outside.mood_line(mood)


def test_too_few_people_say_nothing(web):
    asked = web(stocktwits={"messages": [message(1, "Bullish"), message(2, "Bullish")]})
    mood = outside.about("TCS")["mood"]
    assert not mood["enough"] and outside.mood_line(mood) is None
    assert any(u.endswith("/TCS.NSE.json") for u in asked)


def test_bets_about_a_company(web):
    web(polymarket={"events": [
        event("Will Apple launch a car?"), event("Apple's Market Cap end of 2026?"), event("Apple above $300?"),
        event("Will pineapple exports rise?"), event("Will Apple sue someone?", volume=100)]})
    assert [b["title"] for b in outside.about("AAPL")["bets"]] == ["Will Apple launch a car?"]


def test_only_open_answers_are_shown_likeliest_first(web):
    web(polymarket={"events": [event(), event("Closed one", closed=True)]})
    [question] = polymarket.search("x")
    assert question.answers == (("No change", 79.5), ("Cut", 20.0))


def test_the_next_decision_is_chosen_and_kept_for_an_hour(web, monkeypatch):
    monkeypatch.setattr(yahoo, "history", lambda *_: (pd.DataFrame({
        "date": ["2025-01-01", "2025-12-05", "2026-01-05"], "close": [80.0, 85.0, 90.0]}), (), []))
    asked = web(polymarket={"events": [event("Fed Decision in April?", days=60), event("Fed Decision in March?"),
                                       event("Fed Decision in January?", days=0), event("Fed Decision in May?", 5, 9)]})
    found = outside.economy()
    assert [b["title"] for b in found["bets"]] == ["Fed Decision in March?"] and found["problems"] == []
    rupee = found["numbers"][0]
    assert (rupee["now"], rupee["month"], rupee["year"]) == (90, 85, 80)
    before = len(asked)
    assert outside.economy() == found and len(asked) == before
    answer = leo.ask("How is the rupee doing?")
    assert "₹90.00, against ₹85.00 a month before" in answer["text"]


def test_a_site_that_is_down(web):
    asked = web()
    found = outside.economy()
    assert found["numbers"] == [] and any("Polymarket" in p for p in found["problems"])
    assert sum("polymarket" in u for u in asked) == 1  # not asked again for each question
    before = len(asked)
    assert outside.economy()["problems"] == found["problems"] and len(asked) == before  # nor right away
    with database.connect() as db:  # an old answer is better than none
        db.execute("INSERT INTO outside VALUES ('mood:AAPL', ?, '2026-01-01T00:00:00+00:00')",
                   (json.dumps({"people": 9, "bullish": 5, "since": None}),))
    around = outside.about("AAPL")
    assert around["mood"]["people"] == 9 and around["problems"]


def test_a_new_format_is_an_error_and_not_a_guess(web):
    web(stocktwits={"messages": [{"user": None}]}, polymarket={"events": [{"title": "x"}]})
    with pytest.raises(base.SourceError, match="new format"):
        stocktwits.marks("AAPL", "US")
    with pytest.raises(base.SourceError, match="new format"):
        polymarket.search("x")


@pytest.mark.parametrize("percent,words", [(.2, "under 1%"), (99.7, "over 99%"), (50.4, "50%")])
def test_chances_are_never_certain(percent, words):
    assert outside.chance(percent) == words
