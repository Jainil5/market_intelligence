"""Evidence: the only things Leo is allowed to talk about."""

from dataclasses import asdict, dataclass


@dataclass
class Evidence:
    kind: str  # price, indicator, fundamental, filing, news, market, forecast, portfolio
    text: str
    source: str
    time: str | None = None
    url: str | None = None
    symbol: str | None = None
    id: str = ""


def number(items: list[Evidence]) -> list[Evidence]:
    """Give each item the label Leo cites: E1, E2, ..."""
    for i, item in enumerate(items, 1):
        item.id = f"E{i}"
    return items


def as_dicts(items: list[Evidence]) -> list[dict]:
    return [asdict(i) for i in items]
