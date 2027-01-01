"""Stands in for the worker in the tests of automatic start: it holds the worker's lock and says that it lives."""

import os
import time
from pathlib import Path

from engine import config, lock

mine = lock.take(config.data_dir() / "worker.lock")
if mine is None:
    raise SystemExit("taken")
Path(config.data_dir() / "alive.txt").write_text(str(os.getpid()))
while True:
    time.sleep(.2)
