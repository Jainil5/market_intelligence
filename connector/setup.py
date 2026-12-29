"""What Claude needs to know to start the connector."""

import os
import sys

from engine import config


def server() -> dict:
    found = {"command": sys.executable, "args": ["-m", "connector.main"], "env": {"MI_MODE": config.mode()}}
    if folder := os.environ.get("MI_DATA_DIR"):
        found["env"]["MI_DATA_DIR"] = os.path.abspath(folder)
    return found
