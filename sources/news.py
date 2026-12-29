"""News and company filings from public RSS feeds, matched to the stocks they mention.

Only the headline, its time and a link are saved. Never the article.
"""

import calendar
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import feedparser

from engine import config, database
from sources.base import SourceError, get

INDIA = ZoneInfo("Asia/Kolkata")
# BSE's separate results and board-meeting feeds carry no publication time, so they cannot be evidence.
# The announcements feed includes both kinds of filing, with times.
FEEDS = [  # name, kind, address
    ("BSE announcements", "filing", "https://beta.bseindia.com/data/xml/announcements.xml"),
    ("BSE notices", "filing", "https://www.bseindia.com/data/xml/notices.xml"),
    ("Economic Times Markets", "news", "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms"),
    ("Mint Markets", "news", "https://www.livemint.com/rss/markets"),
    ("CoinDesk", "news", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
]

# Short names that headlines use. A name can also be listed as "not this stock" (None).
ALIASES = {
    "Reliance": "RELIANCE", "Reliance Power": None, "Reliance Infra": None, "Reliance Infrastructure": None,
    "Reliance Communications": None, "HUL": "HINDUNILVR", "L&T": "LT", "M&M": "M&M", "SBI": "SBIN",
    "SBI Card": None, "SBI Cards": None, "SBI Mutual Fund": None, "Airtel": "BHARTIARTL", "Kotak": "KOTAKBANK",
    "Maruti": "MARUTI", "Zomato": "ETERNAL", "IndiGo": "INDIGO", "Dr Reddy's": "DRREDDY", "Jio Financial": "JIOFIN",
    "Google": "GOOGL", "Alphabet": "GOOGL", "Amazon": "AMZN", "Facebook": "META", "JPMorgan": "JPM",
    "Disney": "DIS", "Coca-Cola": "KO", "Ether": "ETH", "Nifty": "NIFTY50", "Nifty 50": "NIFTY50",
    "Nifty Bank": None, "Nifty IT": None, "Bank Nifty": None, "S&P 500": "SP500", "Trent Boult": None,
}
# Symbols or names that are ordinary words, or far more often mean something else.
NOT_ALONE = {"BSE", "IDEA", "COST", "MA", "V", "HD", "PG", "BEL", "HAL", "DIS", "Eternal", "Trent", "Titan", "Visa"}
_SUFFIX = re.compile(r"[,.]?\s+(Ltd|Limited|Inc|Incorporated|Corporation|Company|Co|& Co|Index|\.com Inc)\.?$")


@dataclass(frozen=True)
class Item:
    source: str
    kind: str
    title: str
    url: str
    published_at: str
    about: str = ""  # the part that names the company, if that is not the whole title


def _short(name: str) -> str:
    while (shorter := _SUFFIX.sub("", name)) != name:
        name = shorter
    return name.removesuffix(".com")


@lru_cache(maxsize=4)
def _matcher(instruments: tuple[tuple[str, str], ...]) -> tuple[re.Pattern, dict[str, str | None]]:
    names: dict[str, str | None] = {}
    for symbol, name in instruments:
        for alias in (symbol, name.rstrip("."), _short(name)):
            if alias not in NOT_ALONE:
                names[alias] = symbol
    known = {symbol for symbol, _ in instruments}
    names |= {alias: symbol for alias, symbol in ALIASES.items() if symbol is None or symbol in known}
    # Longest first, so "SBI Life Insurance" is never read as "SBI".
    choices = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    return re.compile(rf"(?<![\w&])(?:{choices})(?![\w&])"), names


def _listed() -> tuple[tuple[str, str], ...]:
    return tuple((r["symbol"], r["name"]) for r in database.rows("SELECT symbol, name FROM instruments"))


def match(text: str, listed: tuple[tuple[str, str], ...] | None = None) -> set[str]:
    """Symbols a headline mentions. Case matters: 'apple' the fruit is not Apple."""
    pattern, names = _matcher(listed or _listed())
    return {names[m.group()] for m in pattern.finditer(text)} - {None}


def _when(entry) -> datetime | None:
    if parsed := entry.get("published_parsed") or entry.get("updated_parsed"):
        return datetime.fromtimestamp(calendar.timegm(parsed), UTC)
    try:  # BSE writes "29-Dec-2026 17:22:59", in Indian time
        return datetime.strptime(entry.get("published", ""), "%d-%b-%Y %H:%M:%S").replace(tzinfo=INDIA).astimezone(UTC)
    except ValueError:
        return None


def _clean(text: str) -> str:
    return " ".join(re.sub(r"<[^>]+>", " ", text).split())


def parse(source: str, kind: str, body: bytes) -> list[Item]:
    """Items with a title, a link and a time. A BSE filing is titled with the company; its subject is added."""
    items = []
    for entry in feedparser.parse(body).entries:
        title = _clean(entry.get("title", ""))
        about = title
        if kind == "filing" and title and (subject := _clean(entry.get("summary", ""))):
            title = f"{title}: {subject}"
        url = entry.get("link", "").strip()
        published = _when(entry)
        # Without a time we cannot say whether it came before or after a move, so it is not evidence.
        if not title or not published or urlsplit(url).scheme not in ("http", "https"):
            continue
        if published > datetime.now(UTC) + timedelta(hours=1):
            continue
        items.append(Item(source, kind, title[:300], url, published.isoformat(timespec="seconds"), about))
    return items


def save(items: list[Item]) -> int:
    """Save new items. BSE publishes thousands of filings a day, so only those for listed instruments are kept."""
    new = 0
    listed = _listed()
    matched = [(item, match(item.about or item.title, listed)) for item in items]
    # BSE's "Procter & Gamble Hygiene" is not the US company.
    indian = {r["symbol"] for r in database.rows("SELECT symbol FROM instruments WHERE market = 'IN'")}
    matched = [(item, symbols if item.kind == "news" else symbols & indian) for item, symbols in matched]
    matched = [(item, symbols) for item, symbols in matched if symbols or item.kind == "news"]
    with database.connect() as db:
        for item, symbols in matched:
            cursor = db.execute("INSERT OR IGNORE INTO news_items (source,kind,title,url,published_at) "
                                "VALUES (?,?,?,?,?)", (item.source, item.kind, item.title, item.url, item.published_at))
            if cursor.rowcount:
                new += 1
                db.executemany("INSERT INTO news_links VALUES (?,?)", [(cursor.lastrowid, s) for s in symbols])
    return new


def refresh() -> tuple[int, list[str]]:
    """Read every feed. Returns how many items were new, and one line per feed that failed."""
    if config.is_demo():
        return 0, []
    new, failures = 0, []
    for source, kind, url in FEEDS:
        try:
            items = parse(source, kind, get(url).content)
        except SourceError as e:
            failures.append(f"{source}: {e}")
            continue
        if not items:
            failures.append(f"{source}: no readable items, the feed may have changed")
        new += save(items)
    return new, failures


def latest(symbols: list[str] | None = None, since: str | None = None, until: str | None = None,
           limit: int = 50) -> list[dict]:
    """Newest first. `symbols=None` means all news; an empty list means nothing matches."""
    marks = ",".join("?" * len(symbols or []))
    wanted = "" if symbols is None else f"AND n.id IN (SELECT news_id FROM news_links WHERE symbol IN ({marks}))"
    found = database.rows(
        f"""SELECT n.*, (SELECT group_concat(symbol) FROM news_links WHERE news_id = n.id) AS symbols
            FROM news_items n WHERE (? IS NULL OR published_at >= ?) AND (? IS NULL OR published_at <= ?) {wanted}
            ORDER BY published_at DESC, id DESC LIMIT ?""",
        (since, since, until, until, *(symbols or []), limit))
    return [{**n, "symbols": sorted(n["symbols"].split(",")) if n["symbols"] else []} for n in found]


# Paperwork that companies must file but that does not move a price.
ROUTINE = re.compile(
    r"trading window|newspaper|clipping|share certificate|duplicate certificate|loss of (?:share )?certificate|"
    r"compliance certificate|regulation 74|esop|esos|employee stock|investor (?:meet|presentation|conference)|"
    r"analysts?\b.*\bmeet|schedule of|reconciliation of share capital|\biepf\b|kyc", re.I)


def important(items: list[dict]) -> list[dict]:
    return [n for n in items if n["kind"] == "news" or not ROUTINE.search(n["title"])]
