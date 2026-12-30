import io
import re

import openpyxl
import pytest

from engine import database, market, report
from leo import briefs, leo
from tests.test_backtest import prices


@pytest.fixture(autouse=True)
def stock(give_prices, monkeypatch):
    monkeypatch.setattr(market, "actions_since", lambda _: None)
    prices(give_prices)


def test_the_page_stands_alone_and_agrees_with_the_test():
    with database.connect() as db:
        db.execute("UPDATE instruments SET name = '<b>T & Co</b>' WHERE symbol = 'TCS'")
    found = report.build("TCS", "breakout", {"high": 50})
    page = report.html(found)
    assert "<b>T & Co" not in page and "&lt;b&gt;T &amp; Co" in page
    assert not re.search(r"<script|src=|href=|url\(", page)
    became = found["test"]["results"]["rule"]["became"]
    assert report.money(became, "INR", 0) in page and "highest close in 50 days" in page
    assert page.count("<polyline") == len(found["test"]["lines"]) and "not advice" in page
    assert len(found["rules"]) == 3 and found["wide"]["stocks"] == 1


def test_the_excel_file():
    found = report.build("TCS", "dip")
    book = openpyxl.load_workbook(io.BytesIO(report.excel(found)))
    assert book.sheetnames == ["Summary", "Years", "Trades", "Rules", "Day by day", "Every stock"]
    assert book["Trades"].max_row == len(found["test"]["trades"]) + 1
    assert book["Day by day"].max_row == len(found["test"]["lines"]["rule"]) + 1
    assert book["Day by day"].cell(book["Day by day"].max_row, 2).value == found["test"]["lines"]["rule"][-1][1]


@pytest.mark.parametrize("question, words", [
    ("Would buying the dip have worked on TCS?", "RSI falls below 30"), ("Backtest new highs on TCS", "highest close"),
    ("backtest TCS", "average price"), ("Would following the trend have worked?", "of the 1 stocks tested in India")])
def test_leo_tests_a_rule(question, words):
    answer = leo.ask(question)
    assert words in answer["text"] and "past only" in answer["text"]


def test_leo_says_when_there_are_too_few_prices(give_prices):
    give_prices("INFY", [100.0] * 50)
    assert "Not enough saved prices" in leo.ask("Would the trend rule have worked on Infosys?")["text"]


def test_the_weekly_report_shows_the_mix(give_prices, monkeypatch):
    from engine import portfolio
    from tests.conftest import day
    give_prices("TCS", [100.0] * 9 + [100.0] * 5 + [300.0])
    give_prices("INFY", [100.0] * 15)
    for symbol in ("TCS", "INFY"):
        portfolio.add(symbol=symbol, type="buy", quantity=10, price=100, date=day(12))
    text = briefs.weekly(market.datetime.now(market.UTC).date())
    assert "75% of your money. With the shares you have now, it was 50% a week ago." in text
