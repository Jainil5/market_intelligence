"""Shared HTTP for all sources: one polite client, a pause between calls to the same site, clear errors."""

import threading
import time
from urllib.parse import urlsplit

import httpx

PAUSE_SECONDS = 0.3
MAX_BYTES = 10_000_000
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; market-intelligence/0.1; personal use)"}

_lock = threading.Lock()
_next_call: dict[str, float] = {}


class SourceError(RuntimeError):
    """A source is unreachable, blocked, or sent something we do not understand."""


def get(url: str, params: dict | None = None, timeout: float = 15) -> httpx.Response:
    host = urlsplit(url).netloc
    with _lock:
        start = max(time.monotonic(), _next_call.get(host, 0))
        _next_call[host] = start + PAUSE_SECONDS
    time.sleep(max(0, start - time.monotonic()))
    try:
        response = httpx.get(url, params=params, headers=HEADERS, timeout=timeout, follow_redirects=True)
        response.raise_for_status()
    except httpx.HTTPStatusError as e:
        raise SourceError(f"{host} answered {e.response.status_code}") from e
    except httpx.HTTPError as e:
        raise SourceError(f"{host} could not be reached ({type(e).__name__})") from e
    if len(response.content) > MAX_BYTES:
        raise SourceError(f"{host} sent too much data")
    return response


def get_json(url: str, params: dict | None = None):
    response = get(url, params)
    try:
        return response.json()
    except ValueError as e:
        raise SourceError(f"{urlsplit(url).netloc} did not send JSON") from e
