"""Starts the worker by itself when the user signs in to the computer. Off until they run `mi autostart on`.

Each system has its own list of programs to start, and none of them needs an administrator:
  Mac      a file in ~/Library/LaunchAgents
  Windows  an entry in the user's own "Run" list in the registry
  Linux    a file in ~/.config/autostart
That entry starts worker/keep.py, which does the same on each system.
"""

import json
import os
import platform
import plistlib
import subprocess
import sys
import time
from pathlib import Path

from engine import config, lock

LABEL = "com.market-intelligence.worker"
NAME = "Market Intelligence worker"
WORKER = ["-m", "worker.main"]
RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_LIMIT = 260  # Windows ignores a longer entry
# Settings the worker may need, which a program started by the computer would not get. No keys.
PASSED_ON = ("MI_DATA_DIR", "MI_MODEL", "MI_SEC_CONTACT", "MI_SPARK_MASTER", "MI_SPARK_MEMORY", "OLLAMA_URL",
             "JAVA_HOME", "PATH")


class AutostartError(RuntimeError):
    pass


def settings() -> Path:
    return config.data_dir() / "autostart.json"


def log() -> Path:
    return config.data_dir() / "worker.log"


def worker_runs() -> bool:
    return lock.is_taken(config.data_dir() / "worker.lock")


def keeper_runs() -> bool:
    return lock.is_taken(config.data_dir() / "keep.lock")


def _command() -> list[str]:
    python = Path(sys.executable)
    quiet = python.with_name("pythonw.exe")  # without it, Windows shows an empty black window
    return [str(quiet if platform.system() == "Windows" and quiet.exists() else python), "-m", "worker.keep",
            str(settings().resolve())]


# --- One pair for each system ---

def _mac_file() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True, timeout=30)


def _mac_on(command: list[str]) -> None:
    file = _mac_file()
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(plistlib.dumps({
        "Label": LABEL, "ProgramArguments": command, "RunAtLoad": True,
        "StandardOutPath": str(log()), "StandardErrorPath": str(log())}))
    done = _launchctl("bootstrap", f"gui/{os.getuid()}", str(file))
    if done.returncode:
        raise AutostartError(f"macOS refused it: {(done.stderr or done.stdout).strip()}")


def _mac_off() -> None:
    _launchctl("bootout", f"gui/{os.getuid()}/{LABEL}")  # fails if it is not loaded, which is fine
    _mac_file().unlink(missing_ok=True)


def _start_now(command: list[str]) -> None:
    """Free of this terminal, so that closing it changes nothing. From the home folder, as after signing in."""
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    with open(log(), "a", encoding="utf-8") as out:
        subprocess.Popen(command, cwd=Path.home(), stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                         creationflags=flags, start_new_session=os.name != "nt")


def _windows_on(command: list[str]) -> None:
    import winreg
    line = subprocess.list2cmdline(command)
    if len(line) > RUN_LIMIT:
        raise AutostartError("The folder names are too long for Windows. Move the project to a shorter path, such as "
                             r"C:\market_intelligence")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN) as key:
        winreg.SetValueEx(key, NAME, 0, winreg.REG_SZ, line)
    _start_now(command)


def _windows_off() -> None:
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN) as key:
        try:
            winreg.DeleteValue(key, NAME)
        except FileNotFoundError:
            pass


def _linux_file() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "autostart" / f"{LABEL}.desktop"


def _linux_on(command: list[str]) -> None:
    if not any(os.environ.get(k) for k in ("XDG_CURRENT_DESKTOP", "DISPLAY", "WAYLAND_DISPLAY")):
        raise AutostartError("This Linux has no desktop to sign in to, so nothing would start it. Keep mi worker "
                             "running instead")
    if "microsoft" in platform.release().lower():
        raise AutostartError("Inside WSL nothing starts when you sign in to Windows. Install the app on Windows, "
                             "or keep mi worker running")

    def quoted(part: str) -> str:  # the rules of the desktop entry format, which reads the line twice
        for letter in '\\"`$':
            part = part.replace(letter, "\\" + letter)
        return '"' + part.replace("\\", "\\\\").replace("%", "%%") + '"'
    file = _linux_file()
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(f"[Desktop Entry]\nType=Application\nName={NAME}\nExec={' '.join(map(quoted, command))}\n"
                    f"Terminal=false\nNoDisplay=true\n", encoding="utf-8")
    _start_now(command)


def _linux_off() -> None:
    _linux_file().unlink(missing_ok=True)


_SYSTEMS = {"Darwin": (_mac_on, _mac_off), "Windows": (_windows_on, _windows_off), "Linux": (_linux_on, _linux_off)}


def is_listed() -> bool:
    """True if the computer has it in its list."""
    system = platform.system()
    if system == "Windows":
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN) as key:
                return bool(winreg.QueryValueEx(key, NAME)[0])
        except FileNotFoundError:
            return False
    return {"Darwin": _mac_file, "Linux": _linux_file}[system]().exists() if system in _SYSTEMS else False


# --- For the user ---

def _wait(until, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if until():
            return True
        time.sleep(.5)
    return until()


def on(seconds: float = 60) -> str:
    """Turn it on and start the worker now. Returns what to know about it."""
    if config.is_demo():
        raise AutostartError("Demo mode needs no worker. Run this without --demo")
    if (system := platform.system()) not in _SYSTEMS:
        raise AutostartError(f"This does not work on {system} yet. Keep mi worker running instead")
    off()
    env = {k: os.environ[k] for k in PASSED_ON if os.environ.get(k)}
    env |= {"MI_MODE": "live", "MI_DATA_DIR": str(config.data_dir().parent.resolve()), "PYTHONUNBUFFERED": "1"}
    settings().write_text(json.dumps({"python": sys.executable, "args": WORKER, "folder": str(config.ROOT), "env": env},
                                     indent=1), encoding="utf-8")
    try:
        _SYSTEMS[system][0](_command())
    except Exception:
        off()
        raise
    if not _wait(lambda: keeper_runs() and worker_runs(), seconds):
        said = log().read_text(encoding="utf-8", errors="replace").strip().splitlines() if log().exists() else []
        off()
        raise AutostartError(f"The worker did not start, so this is off again. The last line of {log()} is: "
                             f"{said[-1] if said else 'empty'}")
    guarded = [Path.home() / n for n in ("Desktop", "Documents", "Downloads")]
    if system == "Darwin" and any(f in (config.ROOT / "x").parents for f in guarded):
        return ("The project is in a folder that macOS guards. If macOS asks whether Python may read it, press Allow. "
                "Otherwise the worker cannot start after you sign in.")
    return ""


def off(seconds: float = 25) -> bool:
    """Turn it off and stop the worker it started. True if it was on."""
    was = settings().exists() or is_listed()
    settings().unlink(missing_ok=True)  # the keeper stops the worker when this is gone
    _wait(lambda: not keeper_runs(), seconds)
    if platform.system() in _SYSTEMS:
        _SYSTEMS[platform.system()][1]()
    return was


def status() -> tuple[str, str]:
    """(on, off or broken, in words)."""
    listed, saved = is_listed(), settings().exists()
    if not listed and not saved:
        return "off", "The worker does not start by itself."
    if not (listed and saved):
        return "broken", "Automatic start is only half set up."
    try:
        python = json.loads(settings().read_text(encoding="utf-8"))["python"]
    except (OSError, ValueError, KeyError):
        return "broken", "The settings of automatic start cannot be read."
    if not Path(python).exists():
        return "broken", f"It uses {python}, which does not exist any more."
    if not keeper_runs():
        return "broken", "It is on but not running now. It starts when you sign in."
    return "on", "The worker starts when you sign in, and again if it stops."
