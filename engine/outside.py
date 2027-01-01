"""What lies outside a company: the economy, what people bet will happen, and the mood of those who write about a share.

None of it says what a price will do. It is shown as background, never as a point for or against a company.
"""

import json
import re
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta

from engine import config, database
from sources import polymarket, stocktwits, yahoo
from sources.base import SourceError

KEEP = timedelta(hours=1)
REST = 600  # seconds before a site that failed is tried again
_failed: dict[tuple[str, str], tuple[float, str]] = {}
MOOD_DAYS, FEWEST_MARKS = 7, 8
LEAST_BET = 20_000  # US dollars. With less, one person can move the odds.

# key: (Yahoo's symbol, name, unit, what it can mean)
NUMBERS = {
    "usdinr": ("INR=X", "One US dollar in rupees", "₹", "A weaker rupee helps companies that sell abroad, such as "
               "software and medicine makers. It makes oil and other imports cost more."),
    "oil": ("BZ=F", "Brent oil, a barrel", "$", "India buys most of its oil abroad. Dearer oil can raise prices and "
            "hurt airlines, paint and tyre makers."),
    "us10y": ("^TNX", "Interest on 10-year US bonds", "%", "When safe US bonds pay more, foreign "
              "investors have less reason to own shares in India."),
    "indiavix": ("^INDIAVIX", "India VIX", "", "How much movement traders expect in the Nifty 50. Higher means more "
                 "nervous."),
    "vix": ("^VIX", "US VIX", "", "How much movement traders expect in US shares."),
    "gold": ("GC=F", "Gold, an ounce", "$", "Often bought when people are worried."),
    "dollar": ("DX-Y.NYB", "US dollar against other rich countries' money", "", "A stronger dollar often goes with "
               "money leaving countries such as India."),
}
# (what to search for, what the title must look like). Of those that fit, the one that ends first is shown.
BETS = [
    ("Reserve Bank of India Decision", r"^Reserve Bank of India Decision"),
    ("Fed Decision in", r"^Fed Decision in"),
    ("US recession by end of", r"^US recession by end of"),
]
# Bets on a price or a company's value are guesses about prices, which this app does not pass on.
_PRICE = re.compile(r"\b(?:price|hit|above|below|close|market cap|largest|up or down|ipo|worth)\b", re.I)
_ENDINGS = re.compile(r"\b(?:ltd|limited|inc|corporation|corp|company|co|plc|class [a-c]|holdings?|the|industries|"
                      r"platforms|\.com)\b\.?", re.I)


def _kept(key: str, fetch: Callable[[], object],
          keep: timedelta = KEEP) -> tuple[object | None, str | None, str | None]:
    """(value, when it was fetched, what went wrong). Asks at most once in `keep`; an old value beats none."""
    saved = next(iter(database.rows("SELECT value, at FROM outside WHERE key = ?", (key,))), None)
    old = saved and json.loads(saved["value"])
    if saved and datetime.now(UTC) - datetime.fromisoformat(saved["at"]) < keep:
        return old, saved["at"], None
    mine = (str(database.path()), key)
    if mine in _failed and time.monotonic() - _failed[mine][0] < REST:
        return old, saved and saved["at"], _failed[mine][1]
    try:
        value = fetch()
    except SourceError as e:
        _failed[mine] = (time.monotonic(), str(e))
        return old, saved and saved["at"], str(e)
    at = database.now()
    with database.connect() as db:
        db.execute("INSERT OR REPLACE INTO outside VALUES (?,?,?)", (key, json.dumps(value), at))
    return value, at, None


def _number(symbol: str) -> dict:
    bars = yahoo.history(symbol, 400)[0].dropna(subset=["close"])
    if bars.empty:
        raise SourceError(f"{yahoo.NAME} sent no numbers for {symbol}")
    end = date.fromisoformat(bars["date"].iloc[-1])

    def before(days: int) -> float | None:
        earlier = bars[bars["date"] <= (end - timedelta(days=days)).isoformat()]
        return None if earlier.empty else float(earlier["close"].iloc[-1])
    return {"now": float(bars["close"].iloc[-1]), "date": end.isoformat(), "month": before(30), "year": before(365)}


def history(key: str, days: int = 800) -> tuple[list[list], str | None]:
    """([day, closing value] of one of NUMBERS, what went wrong). Fetched at most once a day."""
    if config.is_demo():
        return [], "Demo mode has no figures about the economy"

    def fetch() -> list[list]:
        bars = yahoo.history(NUMBERS[key][0], days)[0].dropna(subset=["close"])
        return [[d, float(v)] for d, v in zip(bars["date"], bars["close"], strict=True)]
    value, _, problem = _kept(f"history:{key}", fetch, timedelta(days=1))
    return value or [], problem


def _bet(words: str, title: str) -> dict | None:
    soon = (datetime.now(UTC).date() + timedelta(days=3)).isoformat()
    fits = [q for q in polymarket.search(words) if re.search(title, q.title) and q.volume >= LEAST_BET
            and q.ends > soon]  # one about to end is as good as decided
    q = min(fits, key=lambda q: q.ends, default=None)
    return q and _shown(q)


def _shown(q: polymarket.Question) -> dict:
    return {"title": q.title, "ends": q.ends, "volume": q.volume, "answers": [list(a) for a in q.answers[:4]]}


def economy() -> dict:
    """The numbers outside companies that move share prices, and the odds on what central banks do next."""
    if config.is_demo():
        return {"numbers": [], "bets": [], "problems": ["Demo mode has no figures about the economy"]}
    numbers, bets, problems = [], [], []
    for key, (symbol, name, unit, meaning) in NUMBERS.items():
        value, _, problem = _kept(f"number:{key}", lambda s=symbol: _number(s))
        if value:
            numbers.append({"key": key, "name": name, "unit": unit, "meaning": meaning, **value})
        if problem:
            problems.append(f"{name}: {problem}")
    for words, title in BETS:
        value, at, problem = _kept(f"bet:{words}", lambda w=words, t=title: _bet(w, t))
        if value:
            bets.append({**value, "at": at})
        if problem:
            problems.append(f"{polymarket.NAME}: {problem}")
            break  # the rest would fail the same way
    return {"numbers": numbers, "bets": bets, "problems": problems}


def show(number: dict, value: float) -> str:
    """A number with its unit."""
    before, after = ("", "%") if number["unit"] == "%" else (number["unit"], "")
    return f"{before}{value:,.2f}{after}"


def _mood(symbol: str, code: str) -> dict:
    since = (datetime.now(UTC) - timedelta(days=MOOD_DAYS)).isoformat()
    said = {}
    for m in stocktwits.marks(symbol, code):  # newest first, and each person counts once
        if m.bullish is not None and m.at.replace("Z", "+00:00") >= since:
            said.setdefault(m.who, m)
    marks = list(said.values())
    return {"people": len(marks), "bullish": sum(m.bullish for m in marks),
            "since": min((m.at for m in marks), default=None)}


def _company_bets(name: str) -> list[dict]:
    short = " ".join(_ENDINGS.sub(" ", name).replace("(India)", " ").split()).strip(" .,")
    if len(short) < 3:
        return []
    found = [q for q in polymarket.search(short) if re.search(rf"\b{re.escape(short)}\b", q.title, re.I)
             and not _PRICE.search(q.title) and q.volume >= LEAST_BET]
    return [_shown(q) for q in sorted(found, key=lambda q: -q.volume)[:3]]


def about(symbol: str) -> dict:
    """The mood around one share or coin, and bets on events at the company."""
    info = database.instrument(symbol)
    empty = {"mood": None, "bets": [], "problems": []}
    if config.is_demo() or info["sector"] == "Index":
        return empty
    mood, _, sad = _kept(f"mood:{info['symbol']}", lambda: _mood(info["symbol"], info["market"]))
    bets, _, bad = _kept(f"company:{info['symbol']}", lambda: _company_bets(info["name"]))
    if mood:
        mood["enough"] = mood["people"] >= FEWEST_MARKS
    return {"mood": mood, "bets": bets or [], "problems": [p for p in (sad, bad) if p]}


def mood_line(mood: dict | None) -> str | None:
    """One sentence, or None if too few people said anything to mean something."""
    if not mood or not mood["enough"]:
        return None
    return (f"Of the last {mood['people']} people on StockTwits who marked their message, {mood['bullish']} expect the "
            f"price to rise and {mood['people'] - mood['bullish']} expect it to fall.")


def chance(percent: float) -> str:
    return "under 1%" if percent < 1 else "over 99%" if percent > 99 else f"{percent:.0f}%"


def bet_line(bet: dict) -> str:
    said = ", ".join(f"{answer} {chance(p)}" for answer, p in bet["answers"])
    return f"People betting on “{bet['title']}” put the chances at: {said}."
