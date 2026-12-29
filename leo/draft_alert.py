"""Turns a sentence into an alert. It is only a draft: the user confirms it before it is saved."""

import json
import re

from engine import alerts, database
from leo import client, leo

_AMOUNT = re.compile(r"(?<![\w.])(\d[\d,]*(?:\.\d+)?)\s*(%|percent\b|k\b|lakhs?\b|crores?\b)?", re.I)
_UNITS = {"k": 1_000, "lakh": 100_000, "crore": 10_000_000}
_UP = re.compile(r"\b(?:above|over|rises?|gains?|up|exceeds?|more than|higher)\b", re.I)
_DOWN = re.compile(r"\b(?:below|under|falls?|drops?|down|loses?|dips?|less than|lower)\b", re.I)
_BUY_PRICE = re.compile(r"\b(?:buy(?:ing)?|bought|purchase|average|avg|cost) ?(?:price|cost|at)?\b", re.I)
HELP = "I could not read that. Try “Tell me when Reliance goes above 3000” or “TCS RSI below 30”."

PROMPT = """Turn the request into JSON with keys symbol, condition and value. Reply with JSON only.
condition is one of: price_above, price_below, rsi_above, rsi_below, up_from_buy_price, down_from_buy_price.
The last two are a percentage from the user's own buy price. symbol must be one of: {symbols}.
If the request does not fit, reply {{}}."""


def _amounts(text: str) -> list[tuple[str, bool]]:
    """(plain number, is a percentage) for each number in the text."""
    found = []
    for digits, unit in _AMOUNT.findall(text):
        unit = unit.lower().rstrip("s")
        number = digits.replace(",", "")
        if unit in _UNITS:
            number = f"{float(number) * _UNITS[unit]:.2f}".rstrip("0").rstrip(".")
        found.append((number, unit in ("%", "percent")))
    return found


def draft(text: str) -> dict:
    """A checked alert to show the user. Rules first; the local AI only if they do not fit."""
    symbols = leo.find_symbols(text)
    if not symbols:
        raise ValueError("I could not tell which stock or coin you mean.")
    if len(symbols) > 1:
        raise ValueError(f"One at a time, please. I found {', '.join(symbols)}.")
    # "Nifty 50" and "S&P 500" have numbers in their names.
    rest = re.sub(r"\bnifty ?50\b|\bs&p ?500\b|\bsp500\b", " ", text, flags=re.I)
    amounts = _amounts(rest)
    up, down = bool(_UP.search(rest)), bool(_DOWN.search(rest))
    is_rsi, is_percent = bool(re.search(r"\brsi\b", rest, re.I)), any(p for _, p in amounts)
    if len(amounts) == 1 and up != down:
        side = "above" if up else "below"
        if is_rsi and not is_percent:
            return alerts.validate(symbols[0], f"rsi_{side}", amounts[0][0])
        if is_percent and _BUY_PRICE.search(rest):
            return alerts.validate(symbols[0], f"{'up' if up else 'down'}_from_buy_price", amounts[0][0])
        if not is_percent and not is_rsi and not _BUY_PRICE.search(rest):
            return alerts.validate(symbols[0], f"price_{side}", amounts[0][0])
    return _ask_ai(text, symbols, amounts)


def _ask_ai(text: str, symbols: list[str], amounts: list[tuple[str, bool]]) -> dict:
    answer = client.write(PROMPT.format(symbols=", ".join(symbols)), text) if amounts else None
    try:
        found = json.loads(re.search(r"\{.*\}", answer or "", re.S).group())
        symbol, condition, value = found["symbol"], found["condition"], str(found["value"])
        # The AI may only choose among what the user wrote; it may not bring its own numbers.
        if symbol in symbols and any(float(value) == float(number) for number, _ in amounts):
            return alerts.validate(symbol, condition, value)
    except (AttributeError, KeyError, TypeError, ValueError, database.NotFound):
        pass
    raise ValueError(HELP)
