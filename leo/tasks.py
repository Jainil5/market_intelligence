"""Questions Leo looks into again and again by itself: every day, every week, or after a company's results.

Each run is an investigation. What it found is compared with what earlier runs found, so that the user gets a message
only if there is something new. Code compares, not the AI.
"""

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from engine import database, market, notify, research, results_day
from engine.evidence import Evidence, as_dicts
from leo import investigate

INDIA = market.ZONES["IN"]
REPEATS = {"daily": "Every evening", "weekly": "Every Saturday morning", "results": "After its quarterly results"}
TELLS = {"new": "Only if there is something new", "always": "Every time"}
EVENING, MORNING, SATURDAY = (19, 45), (9, 30), 5  # in India; the evening's prices and notices are in by then
MOST = 10  # active tasks, so that the local AI gets through them
REMEMBERED = 600  # facts of a task
IDEAS = [  # (name, question, needs a company, repeat)
    ("Watch a company", "What is new at {name}, and does it speak for or against the company?", True, "daily"),
    ("Read a company's results", "What did the newest results of {name} change, for better and for worse?", True,
     "results"),
    ("Look over my portfolio", "What in my portfolio needs a closer look, and what do my companies have in common?",
     False, "weekly"),
    ("Follow the Indian market", "What moved the Indian market, and what do the rupee, oil and interest rates show?",
     False, "weekly"),
]


def _row(number: int) -> dict:
    found = database.rows("SELECT * FROM leo_tasks WHERE id = ?", (number,))
    if not found:
        raise database.NotFound(f"There is no task {number}")
    return found[0]


def _results_end(symbol: str) -> str:
    r = results_day.build(symbol)
    return r["end"] if r else ""


def add(question: str, repeat: str, symbol: str | None = None, tell: str = "new") -> dict:
    question = " ".join(question.split())
    if not 5 <= len(question) <= 500:
        raise ValueError("Write a question of 5 to 500 letters")
    if repeat not in REPEATS or tell not in TELLS:
        raise ValueError(f"Choose from {', '.join(REPEATS)}, and {' or '.join(TELLS)}")
    info = database.instrument(symbol) if symbol else None
    if repeat == "results" and not (info and research.is_company(info)):
        raise ValueError("Choose the company whose results this waits for")
    if not info and not investigate.can_answer(question):
        raise investigate.TooVague("Name a stock, a market or your portfolio, so that Leo knows what to look into")
    if sum(t["active"] for t in every()) >= MOST:
        raise ValueError(f"Leo keeps at most {MOST} tasks going. Pause or delete one first")
    with database.connect() as db:
        made = db.execute(
            "INSERT INTO leo_tasks (question, symbol, repeat, tell, created_at, mark) VALUES (?,?,?,?,?,?)",
            (question, info and info["symbol"], repeat, tell, database.now(),
             _results_end(info["symbol"]) if repeat == "results" else None)).lastrowid
    return get(made)


def get(number: int) -> dict:
    return _shown(_row(number))


def _shown(task: dict) -> dict:
    return {k: task[k] for k in ("id", "question", "symbol", "repeat", "tell", "created_at", "last_run")} | {
        "active": bool(task["active"])}


def every() -> list[dict]:
    return [_shown(t) for t in database.rows("SELECT * FROM leo_tasks ORDER BY id")]


def set_active(number: int, on: bool) -> dict:
    _row(number)
    with database.connect() as db:
        db.execute("UPDATE leo_tasks SET active = ? WHERE id = ?", (int(on), number))
    return get(number)


def delete(number: int) -> None:
    """The task and its reports."""
    _row(number)
    with database.connect() as db:
        db.execute("DELETE FROM leo_reports WHERE task = ?", (number,))
        db.execute("DELETE FROM leo_tasks WHERE id = ?", (number,))


def _last_time(repeat: str, now: datetime) -> datetime:
    """The newest moment, up to now, at which a task of this kind was to run."""
    hour, minute = EVENING if repeat == "daily" else MORNING
    at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if repeat == "weekly":
        at -= timedelta(days=(now.weekday() - SATURDAY) % 7)
    if at > now:
        at -= timedelta(days=7 if repeat == "weekly" else 1)
    return at


def due(now: datetime | None = None) -> list[dict]:
    """Tasks whose time has come, also if it came while the computer was off."""
    now = (now or datetime.now(UTC)).astimezone(INDIA)
    found = []
    for t in database.rows("SELECT * FROM leo_tasks WHERE active = 1 ORDER BY id"):
        if t["repeat"] == "results":
            end = _results_end(t["symbol"])
            if t["mark"] is None:  # restored from a backup: what is known now is where it starts
                with database.connect() as db:
                    db.execute("UPDATE leo_tasks SET mark = ? WHERE id = ?", (end, t["id"]))
            elif end > t["mark"]:
                found.append(t)
        elif datetime.fromisoformat(t["last_run"] or t["created_at"]) < _last_time(t["repeat"], now):
            found.append(t)
    return found


def run(number: int, say: Callable[[str], None] = lambda _: None, message: bool = True) -> dict:
    """Run a task now. Returns the saved report, with the facts that no earlier run had found in `new`."""
    task = _row(number)
    end = _results_end(task["symbol"]) if task["repeat"] == "results" else None
    with database.connect() as db:  # first, so that a run that fails is not tried again every few minutes
        db.execute("UPDATE leo_tasks SET last_run = ?, mark = ? WHERE id = ?", (database.now(), end, number))
    report = investigate.run(task["question"], task["symbol"], say)
    seen, first = json.loads(task["seen"]), task["last_run"] is None
    before, facts = set(seen), [Evidence(**e) for e in report["evidence"]]
    new = [] if first else [e for e, k in zip(facts, report["keys"], strict=True) if k and k not in before]
    report |= {"new": as_dicts(new), "first": first}
    seen += [k for k in dict.fromkeys(report["keys"]) if k and k not in before]
    with database.connect() as db:
        db.execute("UPDATE leo_tasks SET seen = ? WHERE id = ?", (json.dumps(seen[-REMEMBERED:]), number))
    made = investigate.save(report, number)
    if message and (new or task["tell"] == "always"):
        words = ([f"{len(new)} new {'fact' if len(new) == 1 else 'facts'}:", *(f"• {e.text}" for e in new[:3])]
                 if new else ["Nothing new since the last time."])
        with database.connect() as db:
            notify.queue(db, "task", f"Leo looked into: {task['question']}"[:140],
                         "\n".join([*words, "The report is on the Investigate page."]), key=f"task:{made}")
    return {**report, "id": made, "task": number}


def run_due(now: datetime | None = None) -> list[str]:
    """Run what is due, one after the other. One that fails does not stop the rest."""
    notes = []
    for t in due(now):
        try:
            report = run(t["id"])
            notes.append(f"{t['question'][:60]}: {len(report['new'])} new")
        except Exception as e:
            notes.append(f"{t['question'][:60]}: failed, {type(e).__name__}: {e}")
    return notes
