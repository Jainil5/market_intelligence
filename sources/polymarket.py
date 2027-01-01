"""Polymarket: how likely people who bet money think an event is. Reading needs no key. This app never places a bet."""

import json
from dataclasses import dataclass

from sources.base import SourceError, get_json

NAME = "Polymarket"
URL = "https://gamma-api.polymarket.com/public-search"


@dataclass(frozen=True)
class Question:
    title: str
    ends: str
    volume: float  # US dollars bet so far
    answers: tuple[tuple[str, float], ...]  # (answer, chance in percent), likeliest first


def search(words: str) -> list[Question]:
    data = get_json(URL, {"q": words, "limit_per_type": 10, "events_status": "active"})
    try:
        return [q for e in data.get("events") or [] if not e.get("closed") and (q := _question(e)).answers]
    except (KeyError, TypeError, ValueError, AttributeError, IndexError) as e:
        raise SourceError(f"{NAME} sent something in a new format") from e


def _question(event: dict) -> Question:
    answers = []
    for m in event["markets"]:
        if m.get("closed") or not m.get("outcomePrices"):
            continue
        prices = dict(zip(json.loads(m["outcomes"]), map(float, json.loads(m["outcomePrices"])), strict=True))
        if "Yes" in prices:  # each answer to a question with many answers is its own yes-or-no
            answers.append((m.get("groupItemTitle") or "Yes", prices["Yes"] * 100))
    return Question(event["title"], (event.get("endDate") or "")[:10], float(event.get("volume") or 0),
                    tuple(sorted(answers, key=lambda a: -a[1])))
