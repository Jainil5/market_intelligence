"""How numbers are written in sentences."""

import re
from decimal import Decimal


def moved(pct: float) -> str:
    """'rose 1.2%', 'fell 0.4%' or 'was flat (0.0%)'."""
    pct = round(float(pct), 1)
    return f"rose {pct}%" if pct > 0 else f"fell {-pct}%" if pct < 0 else "was flat (0.0%)"


def money(value, currency: str, places: int = 2) -> str:
    """$1,482,248.15, or ₹14,82,248.15 with Indian commas."""
    value = Decimal(str(value))
    sign, number = "-" if value < 0 else "", f"{abs(value):.{places}f}"
    if currency == "points":  # an index
        return f"{sign}{Decimal(number):,}"
    if currency != "INR":
        return f"{sign}${Decimal(number):,}"
    whole, dot, part = number.partition(".")
    head, tail = whole[:-3], whole[-3:]
    pairs = re.sub(r"(?<=\d)(?=(?:\d\d)+$)", ",", head)
    return f"{sign}₹{pairs + ',' if head else ''}{tail}{dot}{part}"
