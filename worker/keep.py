"""Keeps the worker running: python -m worker.keep <settings file>

The computer starts this when the user signs in, if they ran `mi autostart on`. It starts the worker again if that
stops, and stops with it as soon as the settings file is gone.
"""

import json
import os
import signal
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from engine import lock

WAIT = 60  # seconds before another try, so that a worker that cannot start does not use up the computer
MAX_LOG = 5_000_000


def _open_log(path: Path):
    if path.exists() and path.stat().st_size > MAX_LOG:
        path.replace(path.with_suffix(".old.log"))
    return open(path, "a", encoding="utf-8")


def _stop(process: subprocess.Popen) -> None:
    process.terminate()
    try:
        process.wait(10)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


def keep(settings: Path, wait: float = WAIT) -> None:
    folder = settings.parent
    if (mine := lock.take(folder / "keep.lock")) is None:
        return  # another one already does this
    process, started = None, float("-inf")
    try:
        while settings.exists():
            if process and process.poll() is not None:
                with _open_log(folder / "worker.log") as log:
                    log.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} The worker stopped with code {process.returncode}. "
                              f"It starts again in {wait:.0f} seconds.\n")
                process, started = None, time.monotonic()
            # A worker that the user started by hand comes first. This one takes over when that one stops.
            if not process and time.monotonic() - started >= wait and not lock.is_taken(folder / "worker.lock"):
                how = json.loads(settings.read_text(encoding="utf-8"))
                with _open_log(folder / "worker.log") as log:
                    process = subprocess.Popen(
                        [how["python"], *how["args"]], cwd=how["folder"], env={**os.environ, **how["env"]},
                        stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            time.sleep(1)
    except FileNotFoundError:
        if settings.exists():  # Python itself is gone; otherwise it was turned off at this very moment
            raise
    finally:
        if process and process.poll() is None:
            _stop(process)
        mine.close()


def main() -> None:
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # signing out must stop the worker too
    keep(Path(sys.argv[1]))


if __name__ == "__main__":
    main()
