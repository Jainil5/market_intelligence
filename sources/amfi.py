"""Mutual fund prices (NAV) from AMFI, the funds' own association. It publishes every fund's price as one text file."""

import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from sources.base import SourceError, get

NAME = "AMFI"
PAGE = "https://www.amfiindia.com/net-asset-value/nav-download"
LATEST = "https://portal.amfiindia.com/spages/NAVAll.txt"
HISTORY = "https://portal.amfiindia.com/DownloadNAVHistoryReport_Po.aspx"
_BLOCK = re.compile(r"^(?:open|close|interval)[^(;]*\((.+)\)\s*$", re.I)


@dataclass(frozen=True)
class Fund:
    code: str
    name: str
    plan: str  # "Direct Plan", "Regular Plan", or empty for a fund that has none
    option: str  # such as "Growth" or "Monthly IDCW"
    isins: tuple[str, ...]
    house: str
    category: str  # AMFI's own words. Old and new names of the same category are both in use
    nav: Decimal
    date: str


def parse(text: str) -> list[Fund]:
    """Both files: a heading, then blocks that start with the kind of fund and the fund house on lines of their own."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines or not lines[0].lower().startswith("scheme code"):
        raise SourceError(f"{NAME} came in a new format")
    heads = [h.strip().lower() for h in lines[0].split(";")]

    def at(*words: str) -> int:
        found = next((i for i, h in enumerate(heads) if all(w in h for w in words)), None)
        if found is None:
            raise SourceError(f"{NAME} came in a new format")
        return found
    code, name, plan, option = at("scheme code"), at("scheme name"), at("plan"), at("option")
    nav, day = at("net asset value"), at("date")
    isins = [i for i, h in enumerate(heads) if "isin" in h]
    house = category = ""
    found = []
    for line in lines[1:]:
        cells = [c.strip() for c in line.split(";")]
        if len(cells) == 1:
            if kind := _BLOCK.match(line):
                category = kind.group(1).strip()
            else:
                house = line
            continue
        try:
            price = Decimal(cells[nav].replace(",", ""))
            on = datetime.strptime(cells[day], "%d-%b-%Y").date().isoformat()
        except (IndexError, ValueError, InvalidOperation):
            continue  # "N.A." for a fund without a price
        if price.is_finite() and price > 0:
            found.append(Fund(cells[code], " ".join(cells[name].split()), cells[plan], cells[option],
                              tuple(cells[i] for i in isins if cells[i].startswith("INF")), house, category, price, on))
    return found


def latest() -> list[Fund]:
    return parse(get(LATEST, timeout=60).text)


def on(day: date) -> dict[str, Decimal]:
    """Every fund's price on one day. Few funds have one on a weekend or a holiday."""
    asked = f"{day:%d-%b-%Y}"
    text = get(HISTORY, {"frmdt": asked, "todt": asked}, timeout=90).text
    return {f.code: f.nav for f in parse(text)} if ";" in text else {}
