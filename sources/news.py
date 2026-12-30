"""News and company filings, matched to the stocks they mention.

Only the headline, its time and a link are saved. Never the article.
"""

import calendar
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

import feedparser

from engine import config, database
from sources import sec_edgar
from sources.base import Item, SourceError, get

INDIA = ZoneInfo("Asia/Kolkata")
# BSE's separate results and board-meeting feeds carry no publication time, so they cannot be evidence.
# The announcements feed includes both kinds of filing, with times.
FEEDS = [  # name, kind, address
    ("BSE announcements", "filing", "https://beta.bseindia.com/data/xml/announcements.xml"),
    ("BSE notices", "filing", "https://www.bseindia.com/data/xml/notices.xml"),
    ("Economic Times Markets", "news", "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms"),
    ("Mint Markets", "news", "https://www.livemint.com/rss/markets"),
    ("Wall Street Journal Markets", "news", "https://feeds.content.dowjones.io/public/rss/RSSMarketsMain"),
    ("CoinDesk", "news", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
]
YAHOO_NEWS = "https://feeds.finance.yahoo.com/rss/2.0/headline"  # one feed per US stock

# Short names that headlines use. A name can also be listed as "not this stock" (None).
ALIASES = {
    "Reliance": "RELIANCE", "Reliance Power": "RPOWER", "Reliance Infra": None, "Reliance Infrastructure": None,
    "Reliance Communications": None, "HUL": "HINDUNILVR", "L&T": "LT", "M&M": "M&M", "SBI": "SBIN",
    "SBI Card": "SBICARD", "SBI Cards": "SBICARD", "SBI Mutual Fund": None,
    "Airtel": "BHARTIARTL", "Kotak": "KOTAKBANK",
    "Maruti": "MARUTI", "Zomato": "ETERNAL", "IndiGo": "INDIGO", "Dr Reddy's": "DRREDDY", "Jio Financial": "JIOFIN",
    "Google": "GOOGL", "Alphabet": "GOOGL", "Amazon": "AMZN", "Facebook": "META", "JPMorgan": "JPM",
    "Disney": "DIS", "Coca-Cola": "KO", "Coca-Cola Consolidated": None, "Coca-Cola HBC": None,
    "Nvidia": "NVDA", "Meta": "META", "UnitedHealth": "UNH", "Exxon": "XOM", "ExxonMobil": "XOM",
    "Lilly": "LLY", "P&G": "PG", "Ether": "ETH", "Nifty": "NIFTY50", "Nifty 50": "NIFTY50",
    "NTPC Green": "NTPCGREEN", "LT Foods": "LTFOODS", "L&T Finance": "LTF", "L&T Technology": "LTTS",
    "Mahindra Finance": "M&MFIN",
    "Mahindra & Mahindra Financial": "M&MFIN", "Reliance Industrial Infrastructure": None, "SBI Funds": None,
    "Nifty Next 50": None, "Nifty Midcap": None, "Nifty Smallcap": None, "Nifty Metal": None, "Nifty Auto": None,
    "Nifty Pharma": None, "Nifty FMCG": None, "Nifty Realty": None, "Nifty Bank": None, "Nifty IT": None,
    "Bank Nifty": None,
    "S&P 500": "SP500", "Trent Boult": None,
}
# Symbols or names that are ordinary words, or far more often mean something else.
NOT_ALONE = {"BSE", "IDEA", "COST", "MA", "V", "HD", "PG", "BEL", "HAL", "DIS", "Eternal",
             "ACE", "AMBER", "ATUL", "Atul", "AZAD", "BLS", "CAMS", "CLEAN", "CUB", "CUPID", "Cupid", "DOMS",
             "FACT", "IEX", "IRB", "ITI", "MCX", "Minda", "NAVA", "NH", "REC", "RITES", "SCI", "Trident",
             "Trent", "Titan", "Visa"}
_SUFFIX = re.compile(
    r"[,.]?\s+(Ltd|Limited|Inc|Incorporated|Corporation|and Company|Company|& Co|Co|Index|\.com Inc)\.?$")


def _short(name: str) -> str:
    if name.startswith("Urban Company"):  # "Urban" alone is an ordinary word
        return "Urban Company"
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
    # A name of a stock that is not followed still has to be known, or "SBI Card" would be read as "SBI".
    names |= {alias: symbol if symbol in known else None for alias, symbol in ALIASES.items()}
    # Longest first, so "SBI Life Insurance" is never read as "SBI".
    choices = "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True))
    return re.compile(rf"(?<![\w&])(?:{choices})(?![\w&])"), names


def _listed() -> tuple[tuple[str, str], ...]:
    return tuple((r["symbol"], r["name"]) for r in database.rows("SELECT symbol, name FROM tracked"))


def match(text: str, listed: tuple[tuple[str, str], ...] | None = None) -> set[str]:
    """Symbols a headline mentions. Case matters: 'apple' the fruit is not Apple."""
    pattern, names = _matcher(listed or _listed())
    return {names[m.group()] for m in pattern.finditer(text)} - {None}


def _company_key(name: str) -> str:
    """The same for "Dr. Reddy's Laboratories Ltd." and "Dr.Reddy's Laboratories Ltd"."""
    return re.sub(r"[^a-z0-9]", "", _short(name.strip().rstrip(".")).lower().replace("&", "and"))


def filed_by(about: str, companies: dict[str, str]) -> set[str]:
    """The company a BSE filing belongs to. The whole name must agree: NTPC Green Energy is not NTPC."""
    name = re.sub(r"\s*\(\d+\)\s*$", "", about)
    name = re.sub(r"^Listing of .*? of ", "", name)
    return {companies[key]} if (key := _company_key(name)) in companies else set()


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
    indian = {_company_key(r["name"]): r["symbol"] for r in database.rows(
        "SELECT symbol, name FROM tracked WHERE market = 'IN' AND sector != 'Index'")}
    matched = [(item, set(item.symbols) or (match(item.title, listed) if item.kind == "news"
                                            else filed_by(item.about or item.title, indian))) for item in items]
    matched = [(item, symbols) for item, symbols in matched if symbols or item.kind == "news"]
    with database.connect() as db:
        for item, symbols in matched:
            cursor = db.execute("INSERT OR IGNORE INTO news_items (source,kind,title,url,published_at) "
                                "VALUES (?,?,?,?,?)", (item.source, item.kind, item.title, item.url, item.published_at))
            new += cursor.rowcount
            # The same story can arrive in several stocks' feeds, so links are added even if it is saved already.
            db.executemany("INSERT OR IGNORE INTO news_links SELECT id, ? FROM news_items WHERE url = ?",
                           [(s, item.url) for s in symbols])
    return new


def drop_wrong_links() -> int:
    """Early versions linked some BSE filings to a sister company. Returns how many such links were removed."""
    companies = {_company_key(r["name"]): r["symbol"] for r in database.rows(
        "SELECT symbol, name FROM instruments WHERE market = 'IN'")}
    saved = database.rows("SELECT l.news_id, l.symbol, n.title FROM news_links l JOIN news_items n ON n.id = l.news_id "
                          "WHERE n.source LIKE 'BSE %'")
    wrong = [(r["news_id"], r["symbol"]) for r in saved
             if r["symbol"] not in filed_by(r["title"].split(": ")[0], companies)]
    with database.connect() as db:
        db.executemany("DELETE FROM news_links WHERE news_id = ? AND symbol = ?", wrong)
    return len(wrong)


def _stock_news(symbol: str, name: str, ticker: str) -> list[Item]:
    """Yahoo's headlines for one US stock, without the many that never mention the company."""
    body = get(YAHOO_NEWS, {"s": ticker, "region": "US", "lang": "en-US"}).content
    # In a stock's own feed even a short name such as Visa is safe to trust.
    own = [re.escape(n) for n in (symbol, _short(name)) if len(n) > 1]
    names_it = re.compile(rf"(?<![\w&])(?:{'|'.join(own)})(?![\w&])")
    listed, found = _listed(), []
    for item in parse("Yahoo Finance", "news", body):
        about = match(item.title, listed) | ({symbol} if names_it.search(item.title) else set())
        if symbol in about:
            found.append(replace(item, symbols=tuple(sorted(about))))
    return found


def _per_stock(source: str, read: Callable[[str, str, str], list[Item]],
               stocks: list[dict]) -> tuple[int, list[str]]:
    """Read one source stock by stock. Two failures in a row mean the source is down, so stop asking it."""
    new, failures, in_a_row = 0, [], 0
    for s in stocks:
        try:
            new += save(read(s["symbol"], s["name"], s["yahoo"]))
            in_a_row = 0
        except SourceError as e:
            failures.append(f"{source}, {s['symbol']}: {e}")
            in_a_row += 1
            if in_a_row == 2:
                failures.append(f"{source}: skipped the rest for now")
                break
    return new, failures


def refresh() -> tuple[int, list[str]]:
    """Read every feed. Returns how many items were new, and one line per feed that failed."""
    if config.is_demo():
        return 0, []
    drop_wrong_links()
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
    us = database.rows("SELECT * FROM tracked WHERE market = 'US' AND sector != 'Index' ORDER BY symbol")
    for source, read in ((sec_edgar.NAME, sec_edgar.filings), ("Yahoo Finance news", _stock_news)):
        more, problems = _per_stock(source, read, us)
        new += more
        failures += problems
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
    r"trading window|special window|demateriali[sz]ation|newspaper|clipping|share certificate|duplicate certificate|"
    r"loss of (?:share )?certificate|clarification|spurt in volume|movement in price|declaration of nav|"
    r"^(?:general )?updates?(?:: general updates?)?$|commercial paper|postal ballot|daily buy-?\s?back|regulation 57|"
    r"esg rating|allotment of (?:securities|non-convertible|ncd)|issuance of securities|independent director|"
    r"shareholders meeting|record date for (?:payment|maturity|redemption|interest)|"
    r"compliance certificate|regulation 74|esop|esos|employee stock|investor (?:meet|presentation|conference)|"
    r"analysts?\b.*\bmeet|schedule of|reconciliation of share capital|\biepf\b|kyc|"
    r"\(8-K(?:/A)?\): shareholder vote results$", re.I)
# Opinion pieces that name a company but report nothing that happened.
OPINION = re.compile(
    r"stocks? to (?:buy|own|hold|watch|avoid)|\b(?:buy|sell),? (?:or|now)\b|should (?:you|i|investors)|better buy|"
    r"price prediction|if you(?:'d| had)? invested|\bis .* a (?:good |great |better )?(?:buy|sell)\b|where will .* be|"
    r"\bin \d+ years|millionaire|\bvs\.?\s|could (?:soar|double|triple)|reasons? (?:to|why)|top (?:stock )?picks?|"
    r"^\$[\d,]+ in\b|\$[\d,]+ (?:between|became|turned)\b|^opinion\b|time to (?:buy|sell)|how i'd|\?['’\"]?$|"
    r"\bmy \w+ stock|warren buffett|jim cramer", re.I)


def important(items: list[dict]) -> list[dict]:
    """Leaves out routine paperwork and opinion pieces: neither can be the reason for a move."""
    return [n for n in items if not (OPINION if n["kind"] == "news" else ROUTINE).search(n["title"])]


def announced(symbol: str, day: str) -> list[dict]:
    """What NSE listed for a company on one day, without the paperwork. The hour is not known."""
    found = {}
    for r in database.rows("SELECT title FROM announcements WHERE symbol = ? AND date = ?", (symbol, day)):
        found.setdefault(r["title"].split(": ")[-1].lower(), {"kind": "filing", "title": r["title"]})
    return important(list(found.values()))  # one text is often filed under two subjects
