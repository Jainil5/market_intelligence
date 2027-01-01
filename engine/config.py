"""Settings, read from environment variables each time so tests and the CLI can change them."""

import os
from functools import cache
from pathlib import Path

# PowerShell already uses "mi" for moving files, and runs that instead of this program.
POWERSHELL = "In PowerShell, type mi.exe wherever it says mi."
ROOT = Path(__file__).resolve().parent.parent
MARKETS = {"IN": "India", "US": "United States", "CRYPTO": "Crypto"}


def mode() -> str:
    """'live' uses real sources. 'demo' uses made-up prices and never touches the network."""
    value = os.environ.get("MI_MODE", "live").lower()
    if value not in ("live", "demo"):
        raise ValueError("MI_MODE must be 'live' or 'demo'")
    return value


def is_demo() -> bool:
    return mode() == "demo"


def data_dir() -> Path:
    """Demo and live data live in separate folders, so made-up prices can never mix with real ones."""
    return _made(os.environ.get("MI_DATA_DIR", ROOT / "data"), mode())


@cache
def _made(folder: str | Path, name: str) -> Path:
    """Asked for before every read of the database, so the folder is made and looked for only once."""
    path = Path(folder) / name
    path.mkdir(parents=True, exist_ok=True)
    return path


def api_key() -> str:
    return os.environ.get("MI_API_KEY", "")


def ollama_url() -> str:
    return os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")


def ollama_model() -> str:
    return os.environ.get("MI_MODEL", "nemotron-3.5-bolt:e2b")
