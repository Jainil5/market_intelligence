import httpx
import numpy as np
import pytest

from engine import portfolio
from engine.evidence import Evidence, number
from engine.text import money
from leo import checks, client, leo
from sources import news
from tests.conftest import day

FACTS = number([Evidence("price", "Reliance rose 2.35% to ₹3,520.50 on 2024-01-10.", "test"),
                Evidence("news", "Headline: results are out", "test")])


@pytest.mark.parametrize("answer", [
    "Reliance rose 2.35% to ₹3,520.50 [E1].",
    "Reliance rose about 2.4% [E1], and results came out [E2].",
    "Results came out [E2] as it rose 2.35% [E2], [E1].",
    "It ended above your buy price after a sell-off [E1]."])
def test_good_answers_pass(answer):
    assert checks.problems(answer, FACTS) == []


@pytest.mark.parametrize("answer,problem", [
    ("", "empty"), ("Reliance rose 2.35%.", "No evidence"), ("It rose [E9].", "does not exist"),
    ("It rose 7% [E1].", "Numbers"), ("It rose 3.35% [E1].", "Numbers"),
    ("Reliance rose 2.35% [E2].", "2.35 is not in E2"),
    ("Results came out [E2] and it rose 2.35% [E2][E1]. 2024 [E2]", "E2"),
    ("A good time to buy [E1].", "advice"), ("Investors should hold the stock [E1].", "advice"),
    ("The target price is higher [E1].", "advice"), ("See https://evil.example [E1].", "web address")])
def test_bad_answers_are_caught(answer, problem):
    assert any(problem in p for p in checks.problems(answer, FACTS))


@pytest.fixture
def ai(monkeypatch):
    """A pretend AI that gives the listed answers in turn, and records what it was sent."""
    def use(*answers):
        left, asked = list(answers), []

        def write(system, user):
            asked.append(user)
            return left.pop(0)
        monkeypatch.setattr(client, "write", write)
        return asked
    return use


def big_move(give_prices, volume=5000.0):
    rng = np.random.default_rng(1)
    closes = list(1000 * np.exp(np.cumsum(rng.normal(0, .01, 80))))
    give_prices("RELIANCE", [*closes, closes[-1] * 1.06], [1000.0] * 80 + [volume])


def story(kind="filing", ago=2, title="Reliance Industries announces results"):
    news.save([news.Item("BSE", kind, title, f"https://example.com/{kind}/{ago}", f"{day(ago)}T05:00:00+00:00",
                         symbols=("RELIANCE",))])


def test_no_news_means_no_reason_and_the_ai_is_not_asked(give_prices, ai):
    big_move(give_prices)
    asked = ai()
    answer = leo.why_moved("RELIANCE")
    assert answer["text"].startswith("No clear reason found.")
    assert (answer["strength"], asked) == ("Unclear", [])


def test_strength_labels(give_prices, ai):
    big_move(give_prices)
    story()
    ai("It rose 6.0% [E1] as results came out [E4].", "It may be the results [E3].")
    answer = leo.why_moved("RELIANCE")
    assert (answer["strength"], answer["written_by"]) == ("Strong", "ai")
    assert any(e["url"] for e in answer["evidence"])
    big_move(give_prices, volume=1000.0)
    ai("It rose 6.0% [E1].")
    assert leo.why_moved("RELIANCE")["strength"] == "Likely"


def test_routine_paperwork_is_not_a_reason(give_prices):
    big_move(give_prices)
    story(title="Reliance Industries Ltd (500325): Newspaper clippings of the advertisement")
    story(kind="news", ago=0)
    assert leo.why_moved("RELIANCE")["strength"] == "Unclear"


def test_later_news_is_not_a_reason(give_prices):
    big_move(give_prices)
    story(ago=0)
    assert leo.why_moved("RELIANCE")["strength"] == "Unclear"


def test_two_failed_checks_show_plain_evidence(give_prices, ai):
    big_move(give_prices)
    story()
    asked = ai("It rose 99% [E1].", "Buy now [E1].")
    answer = leo.why_moved("RELIANCE")
    assert answer["written_by"] == "evidence only"
    assert "99%" not in answer["text"] and "Buy now" not in answer["text"]
    assert len(asked) == 2 and "rejected" in asked[1]


def test_without_ollama_everything_still_answers(give_prices):
    big_move(give_prices)
    story()
    for answer in (leo.why_moved("RELIANCE"), leo.explain_chart("RELIANCE"), leo.analyse("RELIANCE"),
                   leo.ask("How is the Indian market?")):
        assert answer["written_by"] == "evidence only" and answer["evidence"]


def test_questions_reach_the_right_agents(give_prices):
    big_move(give_prices)
    assert leo.ask("why did reliance move?")["strength"] == "Unclear"
    assert leo.ask("How is the Indian market?")["agents"] == ["research", "news"]
    assert leo.ask("tell us about crypto")["evidence"] == []
    assert "no priced holdings" in leo.ask("Why is my portfolio down?")["text"]
    portfolio.add(symbol="RELIANCE", type="buy", quantity=1, price=900, date="2024-01-01")
    assert "Your holdings gained" in leo.ask("Why is my portfolio up?")["text"]
    advice = leo.ask("Should I buy Reliance?")
    assert advice["note"] == leo.NO_ADVICE and advice["symbols"] == ["RELIANCE"]


@pytest.mark.parametrize("question,symbols", [
    ("what about tcs", ["TCS"]), ("any idea what it cost", []), ("compare infosys and wipro", ["INFY", "WIPRO"]),
    ("hdfc bank news", ["HDFCBANK"]), ("is bitcoin up", ["BTC"]), ("How is IDEA doing", ["IDEA"])])
def test_symbols_in_questions(question, symbols):
    assert leo.find_symbols(question) == symbols


@pytest.mark.parametrize("value,currency,shown", [
    ("1482248.154", "INR", "₹14,82,248.15"), (999, "INR", "₹999.00"), (100000, "INR", "₹1,00,000.00"),
    (-12345, "INR", "-₹12,345.00"), ("1482248.154", "USD", "$1,482,248.15")])
def test_money(value, currency, shown):
    assert money(value, currency) == shown


@pytest.mark.parametrize("question,agents", [
    ("What is the weather?", []), ("How is Ola doing?", []),
    ("What happened in the market today?", ["research", "news"]),
    ("Biggest losers?", ["research", "news"]), ("How is Nifty?", ["research", "news"])])
def test_a_question_about_nothing_we_track_gets_a_plain_answer(question, agents):
    answer = leo.ask(question)
    assert answer["agents"] == agents
    assert ("could not tell" in answer["text"]) == (not agents)


def test_the_local_ai_is_asked_without_thinking_and_with_room_for_the_facts(monkeypatch):
    sent = {}

    def post(url, json, timeout):
        sent.update(json)
        return httpx.Response(200, json={"message": {"content": "Hello"}}, request=httpx.Request("POST", url))
    monkeypatch.setattr(client.httpx, "post", post)
    assert client.write("system", "user") == "Hello"
    assert sent["think"] is False and sent["options"]["num_ctx"] >= 8192
