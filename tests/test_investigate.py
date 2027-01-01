"""Investigations and the tasks Leo repeats. The local AI is a stand-in that gives the answers written in each test."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from streamlit.testing.v1 import AppTest

from api.main import app
from engine import backup, config, database, notify, portfolio
from leo import client, investigate, leo, tasks, toolbox
from tests.test_research import healthy, reports
from worker import main as worker


@pytest.fixture
def tcs(give_prices):
    give_prices("TCS", [100 + i * .1 for i in range(300)])
    healthy(symbol="TCS")


def headline(title, symbol="TCS", url=None):
    with database.connect() as db:
        made = db.execute("INSERT INTO news_items (source,kind,title,url,published_at) VALUES ('BSE','filing',?,?,?)",
                          (title, url or f"https://example.com/{title}", database.now())).lastrowid
        db.execute("INSERT INTO news_links VALUES (?,?)", (made, symbol))


@pytest.fixture
def ai(monkeypatch):
    """Give the steps the AI chooses. Its report repeats the first fact."""
    asked = []

    def start(*answers):
        left = [json.dumps(a) if isinstance(a, dict) else a for a in answers]

        def write(system, user):
            asked.append(user)
            if "Choose the single next lookup" in system:
                return left.pop(0) if left else '{"look_up": "done"}'
            first = user.split("[E1] (")[1].split("\n")[0].split(") ", 1)[1]
            return f"{first} [E1]"
        monkeypatch.setattr(client, "write", write)
        monkeypatch.setattr(client, "status", lambda: {"ready": True, "hint": None, "model": "x", "running": True})
        return asked
    return start


def steps(report):
    return [(s["look_up"], s["about"], s["by"]) for s in report["steps"]]


# --- Investigations ---

def test_rules_choose_without_the_ai(tcs):
    report = investigate.run("What speaks for and against TCS?")
    assert steps(report)[:2] == [("both_sides", "TCS", "rules"), ("results", "TCS", "rules")]
    assert report["written_by"] == "evidence only" and report["chosen_by_ai"] == 0
    assert any("for it: " in e["text"] for e in report["evidence"])
    assert any("Headlines" in n for n in report["not_found"])  # said, not hidden


def test_the_ai_chooses_and_reads_what_came_before(tcs, ai):
    asked = ai({"look_up": "both_sides", "about": "tcs", "why": "To see both sides"},
               'Sure! {"look_up": "price", "about": "TCS", "why": "To see the trend"}', {"look_up": "done"})
    report = investigate.run("How is TCS doing?")
    assert steps(report) == [("both_sides", "TCS", "ai"), ("price", "TCS", "ai")]
    assert report["steps"][0]["why"] == "To see both sides" and report["written_by"] == "ai"
    assert "for it: " in asked[1] and "both_sides TCS" in asked[1]


def test_bad_choices_are_refused_and_then_rules_take_over(tcs, ai):
    asked = ai({"look_up": "price", "about": "TCS"}, {"look_up": "place_order", "about": "TCS"}, "no idea")
    report = investigate.run("How is TCS doing?")
    assert "place_order is not one of the lookups" in asked[2]
    assert steps(report)[0] == ("price", "TCS", "ai") and {s[2] for s in steps(report)[1:]} == {"rules"}
    assert len(set(steps(report))) == len(report["steps"])


@pytest.mark.parametrize("said", [
    {"look_up": "price", "about": "NOPE"}, {"look_up": "results", "about": "BTC"},
    {"look_up": "market", "about": "TCS"},
    {"look_up": "price", "about": "TCS"}, {"look_up": ["price"]}, "{broken", "[]"])
def test_choices_that_code_refuses(said):
    with pytest.raises(ValueError):
        investigate._choice(said if isinstance(said, str) else json.dumps(said), {("price", "TCS")})


def test_a_reason_with_advice_numbers_or_links_is_not_shown():
    why = lambda text: investigate._choice(json.dumps(  # noqa: E731
        {"look_up": "price", "about": "TCS", "why": text}), set())[2]
    assert why("To see the trend") == "To see the trend"
    assert why("You should buy it") == why("It rose 40%") == why("See www.example.com") == ""


def test_the_ai_is_shown_only_what_is_left(tcs):
    left = {t.name: about for t, about in investigate._left(["TCS", "NIFTY50"], [
        {"look_up": "results", "about": "TCS"}, {"look_up": "price", "about": "TCS"},
        {"look_up": "economy", "about": ""},
        {"look_up": "market", "about": "IN"}])}
    assert "results" not in left and "economy" not in left  # results exist only for the company
    assert left["price"] == ["NIFTY50"] and left["both_sides"] == ["TCS"] and left["market"] == ["US", "CRYPTO"]


def test_several_at_once_means_the_first_that_is_left():
    said = '{"look_up": "price", "about": "TCS or INFY", "why": ""}'
    assert investigate._choice(said, set())[1] == "TCS"
    assert investigate._choice(said, {("price", "TCS")})[1] == "INFY"


def test_one_bad_step_does_not_switch_the_ai_off(tcs, ai):
    ai("no idea", "no idea", {"look_up": "price", "about": "TCS"}, {"look_up": "done"})
    assert [s[2] for s in steps(investigate.run("How is TCS doing?"))] == ["rules", "ai"]


def test_stopping_at_once_is_not_allowed(tcs, ai):
    ai({"look_up": "done"})
    assert investigate.run("How is TCS doing?")["evidence"]


def test_the_ai_gets_a_limited_number_of_steps(tcs, ai, monkeypatch):
    ai(*[{"look_up": n, "about": {"a stock": "TCS", "a company": "TCS", "a market": "IN"}.get(t.about, "")}
         for n, t in toolbox.TOOLS.items()])
    assert len(investigate.run("Tell me all about TCS")["steps"]) == investigate.STEPS


def test_one_broken_lookup_does_not_end_it(tcs, monkeypatch):
    def broken(_):
        raise RuntimeError("boom")
    monkeypatch.setitem(toolbox.TOOLS, "both_sides",
                        toolbox.Tool("both_sides", toolbox.COMPANY, "Both sides", broken))
    report = investigate.run("What about TCS?")
    assert report["steps"][0]["problem"] == "RuntimeError: boom" and report["evidence"]


def test_every_lookup_works_without_any_data():
    for tool in toolbox.TOOLS.values():
        about = {"a stock": "TCS", "a company": "TCS", "a market": "IN"}.get(tool.about, "")
        assert isinstance(tool.look(toolbox.target(tool, about)), list), tool.name


def test_too_vague():
    with pytest.raises(investigate.TooVague):
        investigate.run("hello there")
    assert TestClient(app, base_url="http://127.0.0.1").post(
        "/leo/investigate", json={"question": "hello there"}).status_code == 422


def test_two_stocks_side_by_side(tcs, give_prices):
    give_prices("INFY", [100.0] * 300)
    found = steps(investigate.run("Compare TCS with INFY"))
    assert found[:2] == [("similar_companies", "INFY", "rules"), ("similar_companies", "TCS", "rules")]
    assert len(found) == investigate.BY_RULES


def test_old_reports_make_room(tcs, monkeypatch):
    monkeypatch.setattr(investigate, "KEPT", 2)
    report = investigate.run("What about TCS?")
    made = [investigate.save(report) for _ in range(3)]
    assert [r["id"] for r in investigate.reports()] == made[:0:-1]
    investigate.delete(made[2])
    with pytest.raises(database.NotFound):
        investigate.report(made[2])


# --- Tasks ---

def test_only_new_facts_are_told(tcs):
    task = tasks.add("What is new at TCS?", "daily", "TCS")["id"]
    headline("Board approves a large acquisition")
    first = tasks.run(task)
    assert first["first"] and first["new"] == [] and notify.latest() == []
    assert tasks.run(task)["new"] == [] and notify.latest() == []
    headline("Auditor resigns")
    again = tasks.run(task)
    assert any("Auditor resigns" in e["text"] for e in again["new"])
    [message] = notify.latest()
    assert "Auditor resigns" in message["text"] and "What is new at TCS?" in message["title"]
    assert tasks.run(task)["new"] == []  # told once


def test_a_changed_price_is_not_news(tcs, give_prices):
    task = tasks.add("What is new at TCS?", "daily", "TCS")["id"]
    tasks.run(task)
    give_prices("TCS", [100 + i * .1 for i in range(299)] + [131.0])
    assert tasks.run(task)["new"] == []


def test_a_message_every_time_if_asked(tcs):
    task = tasks.add("How is the Indian market?", "weekly", tell="always")["id"]
    tasks.run(task)
    assert "Nothing new" in notify.latest()[0]["text"]


def india(*when):
    return datetime(*when, tzinfo=tasks.INDIA)


@pytest.mark.parametrize("repeat,now,last", [
    ("daily", (2027, 1, 5, 20, 0), (2027, 1, 5, 19, 45)), ("daily", (2027, 1, 5, 9, 0), (2027, 1, 4, 19, 45)),
    ("weekly", (2027, 1, 2, 9, 30), (2027, 1, 2, 9, 30)), ("weekly", (2027, 1, 2, 9, 0), (2026, 12, 26, 9, 30)),
    ("weekly", (2027, 1, 8, 23, 0), (2027, 1, 2, 9, 30))])
def test_when_a_task_runs(repeat, now, last):
    assert tasks._last_time(repeat, india(*now)) == india(*last)


def test_due_once_and_made_up_for_when_the_computer_was_off(tcs):
    task = tasks.add("What is new at TCS?", "daily", "TCS")["id"]
    assert tasks.due() == []  # made just now
    later = datetime.now(UTC) + timedelta(days=3)
    assert [t["id"] for t in tasks.due(later)] == [task]
    tasks.set_active(task, False)
    assert tasks.due(later) == []


def test_after_results(tcs):
    reports("TCS", quarter_profit=[10, 11, 12], quarter_revenue=[100, 110, 120])
    task = tasks.add("What did the results of TCS change?", "results", "TCS")["id"]
    far = datetime.now(UTC) + timedelta(days=30)
    assert tasks.due(far) == []
    with database.connect() as db:
        db.execute("INSERT INTO fundamentals VALUES ('TCS','quarter_profit','2027-03-31',20,'test','2027-04-10')")
    assert [t["id"] for t in tasks.due()] == [task]
    tasks.run(task)
    assert tasks.due() == []


def test_the_worker_runs_them_and_a_failure_is_not_repeated(tcs, monkeypatch):
    task = tasks.add("What is new at TCS?", "daily", "TCS")["id"]
    with database.connect() as db:
        db.execute("UPDATE leo_tasks SET created_at = '2026-01-01T00:00:00+00:00'")
    monkeypatch.setattr(investigate, "run", lambda *_: 1 / 0)
    worker.tasks_job()
    assert "ZeroDivisionError" in database.rows("SELECT detail FROM job_runs WHERE job = 'leo tasks'")[0]["detail"]
    assert tasks.due() == [] and tasks.get(task)["last_run"]


def test_what_is_refused(monkeypatch):
    for args in (("hi", "daily"), ("What is new at TCS?", "hourly"), ("What did results change?", "results"),
                 ("Results of Bitcoin?", "results", "BTC"), ("Anything at all then", "daily")):
        with pytest.raises(ValueError):
            tasks.add(*args)
    monkeypatch.setattr(tasks, "MOST", 1)
    tasks.add("How is TCS doing?", "daily")
    with pytest.raises(ValueError, match="at most 1"):
        tasks.add("How is TCS doing?", "daily")


def test_backups_keep_the_tasks(tcs):
    tasks.add("What did the results of TCS change?", "results", "TCS")
    saved = backup.make()
    tasks.delete(1)
    backup.restore(saved)
    assert tasks.every()[0]["question"] == "What did the results of TCS change?"
    assert tasks.due() == []  # starts from what is known now
    old = json.loads(saved)
    del old["tables"]["leo_tasks"]  # a backup from before there were tasks
    assert backup.read(json.dumps(old).encode())["tables"]["leo_tasks"] == []


def test_api(tcs):
    api = TestClient(app, base_url="http://127.0.0.1")
    made = api.post("/leo/investigate", json={"question": "What about TCS?"}).json()
    assert api.get(f"/leo/reports/{made['id']}").json()["text"] == made["text"]
    assert api.delete(f"/leo/reports/{made['id']}").status_code == 204 and api.get("/leo/reports").json() == []
    task = api.post("/leo/tasks", json={"question": "What is new at TCS?", "repeat": "daily", "symbol": "TCS"}).json()
    assert api.post(f"/leo/tasks/{task['id']}/run").json()["first"] is True
    assert api.put(f"/leo/tasks/{task['id']}?active=false").json()["active"] is False
    assert api.delete(f"/leo/tasks/{task['id']}").status_code == 204
    assert api.delete(f"/leo/tasks/{task['id']}").status_code == 404
    assert api.get("/habits/TCS").json()["falls"] == []


# --- Screens ---

def page(name, **state):
    screen = AppTest.from_file(str(config.ROOT / f"app/screens/{name}"), default_timeout=60)
    for k, v in state.items():
        screen.session_state[k.replace("_", "-")] = v
    return screen.run()


def press(screen, label):
    next(b for b in screen.button if b.label == label).click().run()
    assert not screen.exception, screen.exception
    return screen


def test_ask_on_the_page(tcs):
    screen = page("investigate_page.py")
    screen.text_area[0].input("What speaks against TCS?")
    press(screen, "Look into it")
    assert any("What speaks against TCS?" in m.value for m in screen.markdown) and len(investigate.reports()) == 1
    press(screen, "Delete this report")
    assert investigate.reports() == []


def test_tasks_on_the_page(tcs):
    screen = page("investigate_page.py", investigate_tab="Leo's tasks")
    screen.selectbox(key="task-company").select("TCS").run()
    press(screen, "Save task")
    assert tasks.every()[0]["symbol"] == "TCS" and "Tata Consultancy" in tasks.every()[0]["question"]
    press(screen, "Run now")
    assert len(investigate.reports()) == 1
    press(screen, "Pause")
    assert not tasks.every()[0]["active"]
    press(screen, "Delete")
    assert tasks.every() == [] and investigate.reports() == []


def test_what_if_on_the_page(tcs, give_prices):
    assert "Add your trades" in page("whatif_page.py").markdown[-1].value
    give_prices("NIFTY50", [100 + i % 7 for i in range(300)])
    portfolio.add(symbol="TCS", type="buy", quantity=10, price=100, date="2025-01-02")
    screen = page("whatif_page.py")
    assert not screen.exception and screen.dataframe
    screen = page("whatif_page.py", whatif_example="My own mix")
    assert not screen.exception and "Enter at least one change" in screen.markdown[-1].value
    screen.number_input(key="whatif-india").set_value(-20).run()
    assert not screen.exception and screen.dataframe


def test_a_name_inside_a_longer_name():
    assert leo.find_symbols("How is State Bank of India doing?") == ["SBIN"]
    assert leo.find_symbols("State Bank of India or Bank of India?") == ["BANKINDIA", "SBIN"]


def test_leo_keeps_its_old_answers(tcs):
    assert "Oil India" not in leo.ask("How is oil doing?")["text"]
