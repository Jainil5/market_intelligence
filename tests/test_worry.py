from datetime import UTC, date, datetime, timedelta

import pytest

from engine import checkup, database, market, notify, portfolio
from leo import briefs, leo, monthly, mywhy, worry
from tests.conftest import day

TODAY = datetime.now(UTC).date()
OTHERS = ["ITC", "SBIN", "HDFCBANK", "ICICIBANK", "AXISBANK", "KOTAKBANK", "LT", "WIPRO"]


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    monkeypatch.setattr(market, "history_since", lambda *_: None)
    monkeypatch.setattr(market, "actions_since", lambda _: None)
    monkeypatch.setattr(market, "freshen", lambda _: None)
    with database.connect() as db:  # only these are followed, so they are the whole market
        keep = [*OTHERS, "TCS", "INFY", "NIFTY50"]
        db.execute(f"DELETE FROM index_members WHERE symbol NOT IN ({','.join('?' * len(keep))})", keep)
        db.executemany("INSERT OR IGNORE INTO index_members VALUES (?, 1)", [(s,) for s in keep])


OWN_WAY = [100 + (i % 3) * 0.1 for i in range(99)] + [100.0]  # a stock with habits of its own


def own(symbol="TCS", quantity=10, ago=50):
    portfolio.add(symbol=symbol, type="buy", quantity=quantity, price=100, date=day(ago))


def everyone(give_prices, change: float, before: int = 99):
    calm = [100 + (i % 2) * 0.1 for i in range(before)] + [100.0]
    for s in OTHERS:
        give_prices(s, [*calm, 100 + change])
    give_prices("NIFTY50", [*calm, 100 + change])
    return calm


def test_the_parts_add_up(give_prices):
    calm = everyone(give_prices, -1)
    give_prices("TCS", [*calm, 97.0])
    own()
    f = mywhy.build()
    [h] = f["holdings"]
    assert (f["total"], f["market"]) == (-30, -10) and f["market"] + f["sectors"] + f["own"] == f["total"]
    assert h["compared"] and "lost ₹30" in mywhy.line(f) and "the market took away ₹10" in mywhy.line(f)


def test_shares_bought_that_day_did_not_make_the_whole_move(give_prices):
    calm = everyone(give_prices, -10)
    give_prices("TCS", [*calm, 90.0])
    own(ago=2)
    f = mywhy.build()
    assert (f["total"], f["market"], f["own"]) == (-100, 0, -100)


def test_the_index_stands_in_while_prices_are_missing(give_prices):
    calm = [100.0] * 60
    for s in OTHERS:
        give_prices(s, calm)
        with database.connect() as db:
            db.execute("DELETE FROM candles WHERE symbol = ? AND date = ?", (s, day(2)))
    give_prices("NIFTY50", [*calm, 98.0])
    give_prices("TCS", [*calm, 97.0])
    own()
    assert mywhy.build()["market"] == -20


def test_nothing_owned():
    assert worry.headline(worry.build()).startswith("Add what you own") and not mywhy.build()["holdings"]
    assert not worry.tell(datetime.now(UTC)) and monthly.write(TODAY) == ""


def test_an_unusual_move_is_shown_and_a_usual_one_put_aside(give_prices):
    everyone(give_prices, 0)
    give_prices("TCS", [*OWN_WAY, 90.0])
    give_prices("INFY", [*OWN_WAY, 100.05])
    own()
    own("INFY")
    w = worry.build()
    assert [i["symbol"] for i in w["look"]] == ["TCS"] and [i["symbol"] for i in w["aside"]] == ["INFY"]
    assert "It took away ₹100" in w["look"][0]["text"] and worry.headline(w).startswith("1 thing to look at")
    own("INFY", 100_000)  # now the same fall is nothing
    assert worry.build()["look"] == []


def flag(title, symbol="TCS", ago=1):
    with database.connect() as db:
        db.execute("INSERT INTO announcements VALUES (?,?,?)", (symbol, day(ago), title))


def test_serious_flags_are_never_cut_off(give_prices):
    calm = everyone(give_prices, 0)
    for s in ("TCS", "INFY"):
        give_prices(s, [*calm, 100.0])
        own(s)
    for s in ("TCS", "INFY"):
        flag("Resignation of Statutory Auditor", s)
        flag("Default in payment of interest on debentures", s)
        flag("Resignation of Independent director", s)
    w = worry.build()
    assert len(w["look"]) == 4 and {i["level"] for i in w["look"]} == {"serious"}
    assert sum(i["aside"].startswith("less pressing") for i in w["aside"]) == 2 and w["notices_checked"] == 6


def test_one_message_in_the_evening(give_prices, monkeypatch):
    from worker import main as worker
    everyone(give_prices, 0)
    give_prices("TCS", [*OWN_WAY, 90.0])
    own()
    checkup.set_limit(50)
    worry.set_one_message(True)
    evening = datetime.combine(TODAY, datetime.min.time(), market.ZONES["IN"]) + timedelta(hours=20)
    monkeypatch.setattr(briefs, "make", lambda *_: False)
    worker.moves_job()
    worker.brief_job(evening)
    worker.brief_job(evening + timedelta(hours=1))
    [message] = notify.latest()
    assert message["title"] == "2 to look at" and "100% of your money" in message["text"]
    assert not worry.tell(evening + timedelta(days=1)) or "100% of your money" not in notify.latest()[0]["text"]


def test_the_morning_brief_says_why(give_prices):
    everyone(give_prices, 0)
    give_prices("TCS", [*OWN_WAY, 90.0])
    own()
    text = briefs.morning(TODAY)
    assert "Your holdings lost ₹100" in text and "One thing to check: Tata" in text


# --- The monthly review ---

def test_a_finished_month(give_prices):
    give_prices("NIFTY50", [100.0] * 200 + [110.0] * 100)
    give_prices("TCS", [100.0] * 298 + [120.0] * 2)
    own(ago=250)
    last = date.fromisoformat(monthly.before(TODAY) + "-15")
    m = monthly.build(today=TODAY)
    assert m["month"] == last.isoformat()[:7] and m["figures"]
    total = sum(monthly.build(x, TODAY)["figures"]["gain"] for x in monthly.months(TODAY))
    from engine import returns
    d = [x for x in returns.history()["days"] if x["date"] < TODAY.replace(day=1).isoformat()][-1]
    assert total == pytest.approx(d["yours"] - d["put_in"])  # every month together is the whole
    with pytest.raises(ValueError, match="finished month"):
        monthly.build(TODAY.isoformat()[:7], TODAY)


def test_what_changed_and_the_review_comes_once(give_prices):
    ago = (TODAY - date.fromisoformat(monthly.before(TODAY) + "-10")).days
    n = 300
    give_prices("NIFTY50", [100.0] * n)
    give_prices("TCS", [100.0] * (n + 1 - ago) + [150.0] * (ago - 1))
    own(ago=250)
    flag("Resignation of Statutory Auditor", ago=ago)
    m = monthly.build(today=TODAY)
    assert m["figures"]["gain"] == 500 and [c["title"] for c in m["changes"]][0].endswith("the auditor left")
    assert "added ₹500" in m["changes"][1]["title"]
    assert briefs.make("monthly", TODAY) and not briefs.make("monthly", TODAY + timedelta(days=0))
    assert "Your money gained ₹500" in notify.latest()[0]["text"]


# --- Leo ---

@pytest.mark.parametrize("question, words", [
    ("Is there anything I should worry about?", "Nothing stood out"), ("Why is my portfolio down today?", "the market"),
    ("Any red flags in my stocks?", "the auditor left"), ("Any warning signs at TCS?", "the auditor left"),
    ("Any red flags at Infosys?", "no warning signs"), ("How can I save tax on my shares?", "days are left"),
    ("How did my last month go?", "month to review"), ("What are my capital gains?", "no sales")])
def test_leo(give_prices, question, words):
    calm = everyone(give_prices, -1)
    give_prices("TCS", [*calm, 99.0])
    own(ago=0 if "month" in question else 50)
    if "red flags" in question or "warning" in question:
        flag("Resignation of Statutory Auditor")
    assert words in leo.ask(question)["text"]


def test_advice_is_still_refused(give_prices):
    everyone(give_prices, 0)
    own()
    assert leo.ask("Should I sell to save tax on my shares?")["note"] == leo.NO_ADVICE
