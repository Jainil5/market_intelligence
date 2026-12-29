from datetime import UTC, datetime, timedelta

import httpx
import pandas as pd
import pytest

from engine import database, market


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    """Each test gets its own empty database, and the internet is off."""
    monkeypatch.setenv("MI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("MI_MODE", "live")
    monkeypatch.delenv("MI_API_KEY", raising=False)
    monkeypatch.setenv("OLLAMA_URL", "http://127.0.0.1:9")
    market._last_try.clear()

    def offline(url, **_):
        if "127.0.0.1" not in url:
            raise httpx.ConnectError("offline")
        return real(url, **_)
    real = httpx.get
    monkeypatch.setattr(httpx, "get", offline)


def day(ago: int) -> str:
    return (datetime.now(UTC).date() - timedelta(days=ago)).isoformat()


@pytest.fixture
def give_prices():
    """Save closes ending two days ago, one per calendar day, and stop the app looking for newer ones."""
    def give(symbol: str, closes: list[float], volume: list[float] | None = None):
        n = len(closes)
        frame = pd.DataFrame({"date": [day(n + 1 - i) for i in range(n)], "open": closes, "high": closes,
                              "low": closes, "close": closes, "volume": volume or [1000.0] * n})
        market.save_candles(symbol, frame, "test")
        market._last_try[symbol] = float("inf")
        assert database.instrument(symbol)
    return give
