"""Automatic start: one worker at a time, started again when it stops, and nothing left behind when turned off."""

import json
import os
import platform
import plistlib
import signal
import subprocess
import sys
import threading
import time

import pytest

from engine import autostart, cli, config, lock, setup_check
from worker import keep
from worker import main as worker


def wait(until, seconds=30):
    assert autostart._wait(until, seconds)


@pytest.fixture
def kept():
    """The keeper with a stand-in worker, trying again after one second."""
    folder = config.data_dir()
    autostart.settings().write_text(json.dumps({
        "python": sys.executable, "args": ["-m", "tests.stand_in_worker"], "folder": str(config.ROOT),
        "env": {"MI_DATA_DIR": str(folder.parent)}}))
    thread = threading.Thread(target=keep.keep, args=(autostart.settings(), 1), daemon=True)

    def pid():
        file = folder / "alive.txt"
        return int(file.read_text() or 0) if file.exists() else 0
    yield thread, pid
    autostart.settings().unlink(missing_ok=True)
    if thread.ident:
        thread.join(20)
        assert not thread.is_alive()


def test_a_lock_is_for_one():
    path = config.data_dir() / "x.lock"
    assert not lock.is_taken(path)
    mine = lock.take(path)
    assert mine and lock.is_taken(path) and lock.take(path) is None
    mine.close()
    assert not lock.is_taken(path)


def test_the_worker_starts_again_and_stops_when_turned_off(kept):
    thread, pid = kept
    thread.start()
    wait(pid)
    first = pid()
    os.kill(first, signal.SIGTERM)
    wait(lambda: pid() != first and autostart.worker_runs())
    assert "It starts again" in autostart.log().read_text()
    autostart.settings().unlink()
    wait(lambda: not autostart.worker_runs() and not autostart.keeper_runs())


def test_a_worker_started_by_hand_comes_first(kept):
    thread, pid = kept
    by_hand = lock.take(config.data_dir() / "worker.lock")
    thread.start()
    time.sleep(2.5)
    assert not pid()
    by_hand.close()
    wait(pid)  # it takes over


def test_a_second_worker_leaves_at_once(monkeypatch, caplog):
    monkeypatch.setattr(worker, "BlockingScheduler", lambda **_: pytest.fail("it started"))
    mine = lock.take(config.data_dir() / "worker.lock")
    with caplog.at_level("INFO"):
        worker.main()
    assert "already running" in caplog.text
    mine.close()


def test_the_log_does_not_grow_for_ever(monkeypatch):
    monkeypatch.setattr(keep, "MAX_LOG", 10)
    autostart.log().write_text("x" * 20)
    keep._open_log(autostart.log()).close()
    assert autostart.log().read_text() == "" and (config.data_dir() / "worker.old.log").exists()


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(autostart.Path, "home", lambda: tmp_path)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("DISPLAY", ":0")
    return tmp_path


@pytest.mark.skipif(os.name == "nt", reason="needs a shell")
def test_linux_entry(home, monkeypatch):
    started = []
    monkeypatch.setattr(autostart, "_start_now", started.append)
    monkeypatch.setattr(autostart.platform, "release", lambda: "6.1")
    command = ["/my apps/py$thon", "-m", "worker.keep", '/data 100%/a"b\\c.json']
    autostart._linux_on(command)
    line = next(x for x in autostart._linux_file().read_text().splitlines() if x.startswith("Exec="))
    # The desktop reads it twice: first \\ becomes \, then the quoted parts are read as a shell would.
    once = line[5:].replace("\\\\", "\\").replace("%%", "%")
    assert subprocess.run(["sh", "-c", f"printf '%s\\n' {once}"], capture_output=True, text=True,
                          check=True).stdout.splitlines() == command and started == [command]
    autostart._linux_off()
    assert not autostart._linux_file().exists()
    monkeypatch.setattr(autostart.platform, "release", lambda: "5.15-microsoft-standard-WSL2")
    with pytest.raises(autostart.AutostartError, match="WSL"):
        autostart._linux_on(command)
    monkeypatch.delenv("DISPLAY")
    for name in ("XDG_CURRENT_DESKTOP", "WAYLAND_DISPLAY"):
        monkeypatch.delenv(name, raising=False)
    with pytest.raises(autostart.AutostartError, match="no desktop"):
        autostart._linux_on(command)


@pytest.mark.skipif(os.name == "nt", reason="needs a user number")
def test_mac_entry(home, monkeypatch):
    asked = []

    def launchctl(command, **_):
        asked.append(command[1])
        return subprocess.CompletedProcess(command, int(command[1] == "bootstrap"), "", "Bootstrap failed: 5")
    monkeypatch.setattr(autostart.subprocess, "run", launchctl)
    with pytest.raises(autostart.AutostartError, match="Bootstrap failed"):
        autostart._mac_on(["/usr/bin/python3", "-m", "worker.keep", "x"])
    entry = plistlib.loads(autostart._mac_file().read_bytes())
    assert entry["RunAtLoad"] is True and entry["ProgramArguments"][1:3] == ["-m", "worker.keep"]
    autostart._mac_off()
    assert asked == ["bootstrap", "bootout"] and not autostart._mac_file().exists()


def test_a_failed_start_leaves_nothing(monkeypatch):
    def refuse(_):
        raise autostart.AutostartError("no")
    removed = []
    monkeypatch.setitem(autostart._SYSTEMS, platform.system(), (refuse, lambda: removed.append(1)))
    monkeypatch.setattr(autostart, "is_listed", lambda: False)
    with pytest.raises(autostart.AutostartError):
        autostart.on()
    assert not autostart.settings().exists() and removed
    monkeypatch.setitem(autostart._SYSTEMS, platform.system(), (lambda _: None, lambda: None))
    autostart.log().write_text("ModuleNotFoundError: x\n")
    with pytest.raises(autostart.AutostartError, match="ModuleNotFoundError"):
        autostart.on(seconds=1)
    assert not autostart.settings().exists()


def test_keys_are_not_written_down(monkeypatch):
    monkeypatch.setenv("MI_API_KEY", "secret-word")
    monkeypatch.setenv("MI_MODEL", "my-model")
    seen = []
    monkeypatch.setitem(autostart._SYSTEMS, platform.system(),
                        (lambda _: seen.append(autostart.settings().read_text()), lambda: None))
    monkeypatch.setattr(autostart, "is_listed", lambda: False)
    with pytest.raises(autostart.AutostartError):
        autostart.on(seconds=0)
    assert "my-model" in seen[0] and "secret-word" not in seen[0]


def test_what_the_setup_check_says(monkeypatch):
    monkeypatch.setattr(autostart, "is_listed", lambda: False)
    assert setup_check._autostart()[0].state == setup_check.OFF
    monkeypatch.setattr(autostart, "is_listed", lambda: True)
    assert "half" in setup_check._autostart()[0].text
    autostart.settings().write_text(json.dumps({"python": "/gone/python"}))
    [found] = setup_check._autostart()
    assert found.state == setup_check.FIX and "/gone/python" in found.text and found.fix == "Run: mi autostart on"
    autostart.settings().write_text(json.dumps({"python": sys.executable}))
    assert "not running now" in setup_check._autostart()[0].text
    mine = lock.take(config.data_dir() / "keep.lock")
    assert setup_check._autostart()[0].state == setup_check.OK
    mine.close()


def test_start_does_not_add_a_second_worker(monkeypatch, capsys):
    begun = []
    monkeypatch.setattr(cli.subprocess, "Popen", lambda command, **_: begun.append(command[2]) or type(
        "P", (), {"terminate": lambda s: None, "wait": lambda s, t: None})())
    monkeypatch.setattr(cli, "_app", lambda: 0)
    mine = lock.take(config.data_dir() / "worker.lock")
    cli._start()
    mine.close()
    assert "worker.main" not in begun and "worker already runs" in capsys.readouterr().out


@pytest.mark.skipif(not os.environ.get("MI_TEST_AUTOSTART"), reason="changes what this computer starts at sign-in")
def test_on_this_computer_for_real(monkeypatch):
    """Changes the list of programs that start at sign-in, so it only runs where it is asked for."""
    monkeypatch.setattr(autostart, "WORKER", ["-m", "tests.stand_in_worker"])
    alive = config.data_dir() / "alive.txt"
    assert autostart.status()[0] == "off"
    autostart.on()
    try:
        assert autostart.status()[0] == "on" and autostart.is_listed()
        wait(lambda: alive.exists() and alive.read_text())
        first = alive.read_text()
        os.kill(int(first), signal.SIGTERM)
        wait(lambda: alive.read_text() not in ("", first), 90)
        autostart.on()  # a second time only renews it
        assert autostart.status()[0] == "on"
    finally:
        assert autostart.off()
    assert autostart.status()[0] == "off" and not autostart.worker_runs() and not autostart.off()
