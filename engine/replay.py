"""Chart replay: an old chart is shown up to one day, the user guesses what came next, then sees it."""

import random

import pandas as pd

from engine import database, market

AHEAD = 5  # trading days a guess is about
SHOWN = 120  # days on the chart at the start
FEW = 20  # guesses below which a score says little


def last_start(bars: pd.DataFrame) -> int:
    """The last row a replay may begin on, with room for ten guesses."""
    return len(bars) - 1 - 10 * AHEAD


def surprise(rng: random.Random | None = None) -> tuple[str, int]:
    """A random followed stock and a random row of its prices to begin on."""
    rng = rng or random.Random()
    enough = database.rows("SELECT symbol FROM candles JOIN tracked USING (symbol) WHERE sector != 'Index' "
                           "GROUP BY symbol HAVING COUNT(*) > ? ORDER BY symbol", (SHOWN + 10 * AHEAD,))
    if not enough:
        raise ValueError("Not enough saved prices. Open the Data tab and press “Download data”")
    symbol = rng.choice(enough)["symbol"]
    return symbol, rng.randint(SHOWN, last_start(market.candles(symbol)))


def result(bars: pd.DataFrame, at: int, up: bool) -> dict:
    """What happened in the days after row `at`, and whether the guess was right."""
    before, after = bars["close"].iloc[at], bars["close"].iloc[at + AHEAD]
    return {"up": up, "rose": bool(after > before), "right": bool(after > before) == up,
            "change_pct": float((after / before - 1) * 100)}


def score(guesses: list[dict]) -> dict:
    """The user's score next to someone who says "higher" every time."""
    return {"guesses": len(guesses), "right": sum(g["right"] for g in guesses),
            "always_higher": sum(g["rose"] for g in guesses), "too_few": len(guesses) < FEW}
