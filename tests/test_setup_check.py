"""The setup check: it finds real faults, says what to do, and changes nothing."""

import json
import subprocess
import sys
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer

import httpx
import keyring
import pytest
from keyring.errors import KeyringError

from engine import backup, cli, database, notify, setup_check
from sources import base
from tests.conftest import day


def one(checks, name):
    return next(c for c in checks if c.name == name)


@pytest.fixture
def web():
    """A small web server on this computer that gives the same answer each time."""
    running = []

    def serve(answers, kind="application/json"):
        class Handler(BaseHTTPRequestHandler):
            def answer(self):
                self.rfile.read(int(self.headers.get("content-length", 0)))
                body = answers.get(self.path, "{}").encode()
                self.send_response(200)
                self.send_header("content-type", kind)
                self.end_headers()
                self.wfile.write(body)
            do_GET = do_POST = answer

            def log_message(self, *_):
                pass
        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        running.append(server)
        return f"http://127.0.0.1:{server.server_port}"
    yield serve
    for server in running:
        server.shutdown()
        server.server_close()


def test_a_new_computer_that_is_offline(monkeypatch):
    monkeypatch.setattr(base, "PAUSE_SECONDS", 0)
    monkeypatch.setattr(setup_check, "_claude", lambda: [])
    found = list(setup_check.run())
    assert not [c for c in found if c.group == "This check itself"]
    assert one(found, "Prices, India").fix == "Run: mi download"
    assert "never run" in one(found, "Daily worker").text
    assert one(found, "Local AI").state == setup_check.OFF
    assert {c.state for c in found if c.group == "Sources"} == {setup_check.DOWN}
    assert setup_check.offline(found) and "check this computer's internet" in setup_check.summary(found)


def test_demo_mode_asks_nothing_of_the_internet(monkeypatch):
    monkeypatch.setenv("MI_MODE", "demo")
    monkeypatch.setattr(setup_check, "_claude", lambda: [])
    monkeypatch.setattr(base, "get", lambda *_, **__: pytest.fail("demo mode used the network"))
    found = list(setup_check.run())
    assert not [c for c in found if c.group == "Sources"] and not setup_check.offline(found)


def test_one_site_down_needs_no_fixing():
    def refused():
        raise base.SourceError("example.com answered 429")
    down = setup_check._source("A site", "its headlines", refused)
    good = setup_check._source("Another", "its headlines", lambda: [1])
    empty = setup_check._source("Third", "its headlines", lambda: [])
    assert [c.state for c in down + good + empty] == [setup_check.DOWN, setup_check.OK, setup_check.DOWN]
    assert setup_check.summary(down + good) == "Everything that is set up works. 1 source does not answer right now."


def test_sec_asks_for_a_contact(monkeypatch):
    monkeypatch.delenv("MI_SEC_CONTACT", raising=False)

    def refused():
        raise base.SourceError("data.sec.gov answered 403")
    [found] = setup_check._source("SEC EDGAR", "US filings", refused)
    assert found.state == setup_check.FIX and "MI_SEC_CONTACT" in found.fix


def test_a_fault_in_one_check_does_not_hide_the_others(monkeypatch):
    monkeypatch.setattr(setup_check, "sources", lambda: [])
    monkeypatch.setattr(setup_check, "_claude", lambda: 1 / 0)
    found = list(setup_check.run())
    assert "ZeroDivisionError" in one(found, "Claude").text and one(found, "Disk").state == setup_check.OK


def test_prices(give_prices):
    give_prices("BTC", [1.0] * 5)
    give_prices("ETH", [1.0] * 5)
    assert one(setup_check._prices(), "Prices, Crypto").state == setup_check.OK
    with database.connect() as db:
        db.execute("UPDATE candles SET date = date(date, '-30 days')")
    assert one(setup_check._prices(), "Prices, Crypto").state == setup_check.FIX


def test_the_worker_and_its_last_jobs():
    def seen(ago):
        at = (datetime.now(UTC) - ago).isoformat(timespec="seconds")
        with database.connect() as db:
            db.execute("INSERT OR REPLACE INTO settings VALUES ('worker_seen', ?)", (at,))
    seen(timedelta(seconds=50))
    with pytest.raises(OSError), database.job("pipeline"):
        raise OSError("no Java")
    found = setup_check._worker()
    assert found[0].state == setup_check.OK
    assert "no Java" in found[1].text and found[1].fix == "Run: mi pipeline"
    with database.job("pipeline"):
        pass
    seen(timedelta(hours=2))
    [found] = setup_check._worker()  # the job has worked since
    assert found.state == setup_check.FIX and "last ran" in found.text


def test_backups(tmp_path):
    assert setup_check._backups()[0].state == setup_check.OFF
    database.watch("main", "TCS")
    assert setup_check._backups()[0].fix.startswith("Run: mi backup")
    drive = tmp_path / "drive"
    drive.mkdir()
    backup.set_folder(str(drive))
    backup.save()
    assert [c.state for c in setup_check._backups()] == [setup_check.OK] * 2
    for file in drive.iterdir():
        file.unlink()
    drive.rmdir()  # the drive is unplugged
    assert "cannot be used" in setup_check._backups()[1].text
    backup.saved()[0].rename(backup.home() / f"{backup.APP}-{day(9)}.json")
    assert setup_check._backups()[0].state == setup_check.FIX


FACT = "Example Ltd. won an order worth ₹20 crore that morning [E2]."


@pytest.mark.parametrize("installed,answer,state,words", [
    ("test-model:latest", FACT, setup_check.OK, "passed the checks"),
    ("test-model:latest", "You should buy it [E1].", setup_check.FIX, "Sounds like advice"),
    ("test-model:latest", None, setup_check.FIX, "gave an error"),
    ("other:latest", FACT, setup_check.FIX, "without the model")])
def test_the_local_ai(monkeypatch, web, installed, answer, state, words):
    monkeypatch.setenv("MI_MODEL", "test-model")
    monkeypatch.setenv("OLLAMA_URL", web({
        "/api/tags": json.dumps({"models": [{"name": installed}]}),
        "/api/chat": json.dumps({"message": {"content": answer}} if answer else {"error": "out of memory"})}))
    [found] = setup_check._ai()
    assert found.state == state and words in found.text


def test_another_program_on_the_api_port(monkeypatch, web):
    address, real = web({}, "text/html"), httpx.get
    monkeypatch.setattr(httpx, "get", lambda url, **more: real(url.replace("http://127.0.0.1:8000", address), **more))
    assert "Another program" in setup_check._api()[0].text


def test_popups_and_telegram(monkeypatch):
    monkeypatch.setattr(notify, "popup", lambda *_: "This computer has no pop-up tool (notify-send).")
    monkeypatch.setattr(setup_check.platform, "system", lambda: "Linux")
    assert "libnotify-bin" in setup_check._popup()[0].fix
    assert setup_check._telegram()[0].state == setup_check.OFF
    with database.connect() as db:
        db.execute("INSERT INTO settings VALUES ('telegram_chat', '5')")
    assert "No Telegram token" in setup_check._telegram()[0].text
    keyring.set_password(notify.SERVICE, "telegram", "1:secret")
    asked = []
    monkeypatch.setattr(httpx, "post", lambda url, **more: asked.append(url.rsplit("/", 1)[1]) or httpx.Response(
        200, json={"ok": True, "result": {}}))
    assert setup_check._telegram()[0].state == setup_check.OK and asked == ["getChat"]  # nothing is sent


def test_a_locked_password_store(monkeypatch):
    def locked(*_):
        raise KeyringError("locked")
    monkeypatch.setattr(keyring, "get_password", locked)
    [found] = setup_check._accounts()
    assert found.state == setup_check.OFF and "cannot be used" in found.text


@pytest.mark.parametrize("said,code,state,words", [
    ('openjdk version "21.0.5" 2026-01-01', 0, setup_check.OK, "Java 21"),
    ('java version "1.8.0_401"', 0, setup_check.FIX, "Java 8 is too old"),
    ('openjdk version "25" 2025-09-16', 0, setup_check.OK, "use 21 if forecasts fail"),
    ("The operation couldn’t be completed. Unable to locate a Java Runtime.", 1, setup_check.OFF, "was not found")])
def test_java(monkeypatch, said, code, state, words):
    monkeypatch.delenv("JAVA_HOME", raising=False)
    monkeypatch.setattr(setup_check.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(setup_check.subprocess, "run",
                        lambda *_, **__: subprocess.CompletedProcess([], code, "", said))
    [found] = setup_check._java()
    assert found.state == state and words in found.text


def test_claude_really_starts_the_connector(tmp_path, monkeypatch):
    monkeypatch.setattr(setup_check.Path, "home", lambda: tmp_path)
    first, second = setup_check._claude()
    assert first.state == setup_check.OK and "tools" in first.text and second.state == setup_check.OFF
    entry = {"command": sys.executable}
    settings = tmp_path / ".claude.json"
    settings.write_text(json.dumps({"mcpServers": {"market-intelligence": entry}}))
    assert setup_check._claude_entries() == {"Claude Code": entry}
    settings.write_text(json.dumps({"mcpServers": {"market-intelligence": {"command": str(tmp_path / "gone")}}}))
    monkeypatch.setattr("connector.setup.server", lambda: {"command": str(tmp_path / "gone"), "args": []})
    [broken] = setup_check._claude()
    assert broken.state == setup_check.FIX and "does not start" in broken.text


def test_the_command(monkeypatch, capsys):
    made = [setup_check.Check("A", "One", setup_check.OK, "Works."),
            setup_check.Check("A", "Two", setup_check.FIX, "Broken.", "Run: mi start")]
    monkeypatch.setattr(setup_check, "run", lambda: iter(made))
    monkeypatch.setattr(sys, "argv", ["mi", "check"])
    with pytest.raises(SystemExit) as stop:
        cli.main()
    said = capsys.readouterr().out
    assert stop.value.code == 1 and "FIX  Two: Broken." in said and "> Run: mi start" in said
    assert "1 thing needs fixing." in said
    made.pop()
    with pytest.raises(SystemExit) as stop:
        cli.main()
    assert stop.value.code == 0
