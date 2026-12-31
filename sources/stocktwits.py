"""StockTwits: whether people who write about a share marked their own message as bullish or bearish. No key needed.

Only those marks are read. The messages themselves are never kept or shown."""

from dataclasses import dataclass

from sources.base import SourceError, get_json

NAME = "StockTwits"
URL = "https://api.stocktwits.com/api/2/streams/symbol/{}.json"
ENDING = {"IN": ".NSE", "US": "", "CRYPTO": ".X"}


@dataclass(frozen=True)
class Mark:
    who: int
    at: str
    bullish: bool | None  # None if the writer did not say


def marks(symbol: str, market: str) -> list[Mark]:
    """The newest messages, at most 30, newest first."""
    data = get_json(URL.format(symbol.replace("-", ".") + ENDING[market]))
    try:
        said = [(m["user"]["id"], m["created_at"], ((m.get("entities") or {}).get("sentiment") or {}).get("basic"))
                for m in data["messages"]]
    except (KeyError, TypeError, AttributeError) as e:
        raise SourceError(f"{NAME} sent something in a new format") from e
    return [Mark(who, at, {"Bullish": True, "Bearish": False}.get(word)) for who, at, word in said]
