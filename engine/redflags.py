"""Warning signs in company filings, found by the words in the title of each notice.

A title is all we save, so this can miss things, and a flag is a reason to open the notice, not proof of trouble.
"""

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from engine import config, database, market, notify, portfolio
from engine.text import money
from sources import nse_calendar, nse_deals
from sources.base import SourceError

SERIOUS, LOOK = "serious", "look"
LEVELS = {SERIOUS: "Serious", LOOK: "Worth knowing"}
SAME = 4  # days within which two notices of one kind are one story: NSE and BSE both carry it


@dataclass(frozen=True)
class Rule:
    key: str
    level: str
    label: str
    words: str
    meaning: str
    unless: str = ""


_LEFT = r"(?:resign\w*|cessation|casual vacancy|removal|step(?:s|ped|ping)? down)"
_TOP = (r"(?:chief executive officer|chief financial officer|\bC[EF]O\b|managing director)(?! designate)")
RULES = [  # the first that fits is used
    Rule("asked", LOOK, "The exchange asked about a news report", r"\bsought clarification\b.{0,120}\bmedia\b",
         "A newspaper reported something, and the exchange wants to know if it is true. The reply is a separate "
         "notice."),
    Rule("auditor", SERIOUS, "The auditor left", rf"{_LEFT}.{{0,120}}\bauditors?\b|\bauditors?\b.{{0,60}}{_LEFT}|"
         r"\(8-K(?:/A)?\):.*change of auditor",
         "The firm that checks the accounts is going before its term ended. The notice should give the reason.",
         r"(?:secretarial|internal|cost) auditor|completion of (?:the |its |their )?(?:term|tenure)"),
    Rule("accounts", SERIOUS, "Doubt about the accounts",
         r"\b(?:qualified|adverse|disclaimer of|modified) (?:audit )?opinion|past accounts cannot be relied on|"
         r"restate(?:d|ment) of (?:the )?(?:audited )?(?:accounts|financial)",
         "The auditor or the company says that some reported numbers cannot be fully relied on."),
    Rule("default", SERIOUS, "A missed payment",
         r"\bdefault(?:ed|s)?\b.{0,80}\b(?:loans?|interest|principal|repayment|debentures?|NCDs?|borrowings?|banks?)\b|"
         r"\b(?:loans?|interest|principal|repayment|debentures?|NCDs?)\b.{0,60}\bdefault(?:ed)?\b|debt due early",
         "The company did not pay a lender on time, or a lender wants its money early.",
         r"\b(?:no|not|without|nil)\b.{0,30}default|fines/penalties|promoters?.{0,40}not .{0,20}default"),
    Rule("insolvency", SERIOUS, "Insolvency", r"\binsolvency\b|\bCIRP\b|\bwinding[- ]up\b|\bbankruptcy\b",
         "Someone asked a court to take over or close the company, or it asked for this itself. Many requests are "
         "settled or thrown out.", r"subsidiar|dismiss|withdrawn|set aside|resolution applicant|\bstay(?:s|ed)?\b"),
    Rule("fraud", SERIOUS, "Fraud or an investigation",
         r"\bfrauds?\b|forensic audit|search and seizure|\b(?:search|survey) (?:operations?|proceedings?)\b|"
         r"\bincome[- ]tax (?:search|raid)|enforcement directorate|\barrest(?:ed)?\b",
         "The company told the exchange about a fraud, a search or an investigation."),
    Rule("pledge", SERIOUS, "The owners' shares are pledged",
         r"\bpledged?\b|\bpledging\b|encumbrance|invocation of",
         "The main owners used their shares as security for a loan. If the price falls far, the lender can sell them.",
         r"\brelease[sd]?\b|\brevo(?:ked|cation)\b|bank guarantee"),
    Rule("downgrade", SERIOUS, "Credit rating cut",
         r"\bdowngrad\w*|\brat(?:ing|ed)\b.{0,120}\b(?:negative (?:implications|outlook)|issuer not cooperating)|"
         r"outlook.{0,60}\bto '?negative",
         "A rating agency now sees a higher chance that the company cannot repay what it owes.", r"\bESG\b"),
    Rule("late_results", SERIOUS, "Results are late",
         r"(?:delay\w*|non-?\s?submission|not submitted).{0,60}financial results",
         "The company did not publish its results on time."),
    Rule("delisting", SERIOUS, "May leave the exchange", r"\bdelisting\b",
         "The shares may stop trading on the exchange. Sometimes the owners are buying everyone out.",
         r"(?:NCD|debenture|commercial paper|bond|calcutta stock|securities? of the subsidiary)"),
    Rule("top_left", LOOK, "A top manager left", rf"{_LEFT}.{{0,120}}{_TOP}|{_TOP}.{{0,60}}{_LEFT}",
         "The person who runs the company or its money is leaving. This is common, and the notice often says why.",
         r"independent director|subsidiar|\b(?:joint|deputy|assistant)\b"),
    Rule("director_left", LOOK, "A director left",
         rf"{_LEFT}.{{0,60}}\b(?:independent |non-executive )?director\b",
         "Very common. Several leaving in a short time would be less usual.",
         r"completion of (?:the |his |her |their )?(?:\w+ )?(?:term|tenure)"),
    Rule("regulator", LOOK, "An order, fine or notice",
         r"\badjudication order|show cause notice|notice of penalty|"
         r"\bpenalt(?:y|ies) (?:of|by|from|impos|levied|received)"
         r"|\bfines? (?:of|levied|imposed)|(?:imposed|levied) (?:a )?(?:penalty|fine)|"
         r"(?:delay|default) in the payment of fines",
         "A regulator, court or tax office acted against the company. Most are small. The notice gives the amount.",
         r"set aside|\bstays?\b|clarif|\bquashed\b|\bdropped\b|in favou?r of the company"),
    Rule("rating_changed", LOOK, "Credit rating changed",
         r"credit rating.{0,4}revision", "The title does not say if it went up or down. Open the notice to see.",
         r"\bESG\b|upgrad|reaffirm|sustainab"),
    Rule("owner_sold", LOOK, "A main owner sold shares",
         r"\b(?:sale|sell\w*|sold|offload\w*|disposal|offer for sale)\b.{0,100}\bpromoters?\b",
         "Someone who controls the company sold part of it. There are many ordinary reasons for this.",
         r"inter-?\s?se|promoters? group company"),
    Rule("accident", LOOK, "An accident or a stop in work",
         r"\bfire (?:incident|accident|at|broke|in)\b|\bexplosion\b|\bstrikes?\b(?! off)|\block-?\s?outs?\b|"
         r"(?:suspension|stoppage|shut-?\s?down) of (?:operations|production|work)|cyber.{0,12}(?:incident|attack)",
         "Work stopped or may stop somewhere. The notice should say how much it matters."),
    Rule("written_down", LOOK, "Value written down", r"\(8-K(?:/A)?\):.*write-down",
         "The company says that something it owns is worth less than it thought."),
]
_COMPILED = [(r, re.compile(r.words, re.I), re.compile(r.unless, re.I) if r.unless else None) for r in RULES]
# Names of categories, which list everything a notice of that kind could be about. They say nothing on their own.
_CATEGORY = re.compile(
    r"change in directors/ ?key managerial personnel/ ?auditor/ ?compliance officer/ ?share transfer agent|"
    r"change in directors/kmp/smp/auditor/rta|resignation of director/kmp/smp|"
    r"granting/withdrawal/surrender/cancellation/suspension of key licenses/ ?regulatory approvals|"
    r"strikes/lockouts/disturbances(?=\s*$)|"
    r"fraud/ ?defaults? by promoter[^:]*|prohibition of fraudulent[^,.;]*", re.I)
DEAL = "big_seller"
BIG_DEAL = Decimal(10_000_000)  # one crore rupees


def classify(title: str) -> Rule | None:
    """The first rule a title matches. Serious ones come first in the list."""
    said = _CATEGORY.sub(" ", re.sub(r"https?://\S*", " ", title))  # words in an address are not the company's
    return next((r for r, words, unless in _COMPILED if words.search(said) and not (unless and unless.search(said))),
                None)


def _notices(symbols: list[str] | None, since: str) -> list[dict]:
    marks = ",".join("?" * len(symbols or []))
    wanted = lambda column: ("" if symbols is None else f"AND {column} IN ({marks})")  # noqa: E731
    exchange = [{**r, "source": "NSE", "url": nse_calendar.NEWS_PAGE} for r in database.rows(
        f"SELECT symbol, date, title FROM announcements WHERE date >= ? {wanted('symbol')}", (since, *(symbols or [])))]
    direct = database.rows(
        f"""SELECT l.symbol, n.title, n.source, n.url, n.published_at FROM news_items n
            JOIN news_links l ON l.news_id = n.id
            WHERE n.kind = 'filing' AND n.published_at >= ? {wanted('l.symbol')}""",
        (since, *(symbols or [])))
    for n in direct:
        at = datetime.fromisoformat(n.pop("published_at"))
        n["date"] = (at if at.tzinfo else at.replace(tzinfo=UTC)).astimezone(market.ZONES["IN"]).date().isoformat()
    return direct + exchange  # one with a link to the notice itself comes first


def _deals(symbols: list[str] | None, since: str) -> list[dict]:
    """Large net sales by one buyer or seller. Those who bought as much as they sold that day are left out."""
    wanted = "" if symbols is None else f"AND symbol IN ({','.join('?' * len(symbols))})"
    net: dict[tuple, Decimal] = defaultdict(Decimal)
    sold: dict[tuple, Decimal] = {}
    for d in database.rows(f"SELECT * FROM deals WHERE date >= ? {wanted}", (since, *(symbols or []))):
        key = (d["symbol"], d["date"], d["who"])
        net[key] += Decimal(d["quantity"]) * (1 if d["side"] == "buy" else -1)
        if d["side"] == "sell":
            sold[key] = Decimal(d["price"])
    return [{"symbol": s, "date": day, "kind": DEAL, "level": LOOK, "label": "A large seller",
             "title": f"{who} sold {-units.normalize():,f} shares at about {money(sold[s, day, who], 'INR')}, "
                      f"worth {money(-units * sold[s, day, who] / 10_000_000, 'INR', 1)} crore",
             "meaning": "Someone else bought the same shares that day. It shows who sold, not why.",
             "source": nse_deals.NAME, "url": nse_deals.PAGE, "notices": 1}
            for (s, day, who), units in net.items() if units < 0 and -units * sold[s, day, who] >= BIG_DEAL]


def find(symbols: list[str] | None = None, days: int = 30, today: date | None = None) -> list[dict]:
    """Flags, serious ones first, then the newest. `symbols=None` means every company with saved notices."""
    if symbols == []:
        return []
    today = today or datetime.now(UTC).date()
    since = (today - timedelta(days=days)).isoformat()
    found: list[dict] = []
    stories: dict[tuple, list[dict]] = defaultdict(list)
    until = today.isoformat()
    notices = [n for n in _notices(symbols, since) if n["date"] <= until]
    for n in sorted(notices, key=lambda n: n["date"]):  # stable: links first within a day
        rule = classify(n["title"])
        if not rule:
            continue
        known = stories[n["symbol"], rule.key]
        if known and (date.fromisoformat(n["date"]) - date.fromisoformat(known[-1]["last"])).days <= SAME:
            one = known[-1]
            one["last"], one["notices"] = n["date"], one["notices"] + 1
            if one["source"] == "NSE" and n["source"] != "NSE":
                one.update(title=n["title"], source=n["source"], url=n["url"])
            continue
        known.append({**n, "kind": rule.key, "level": rule.level, "label": rule.label, "meaning": rule.meaning,
                      "notices": 1, "last": n["date"]})
        found.append(known[-1])
    # A manager who is also a director leaves with two notices.
    left = {(f["symbol"], f["date"]) for f in found if f["kind"] == "top_left"}
    found = [f for f in found if f["kind"] != "director_left" or (f["symbol"], f["date"]) not in left]
    found += [d for d in _deals(symbols, since) if d["date"] <= until]
    names = {r["symbol"]: r["name"] for r in database.rows("SELECT symbol, name FROM instruments")}
    for f in found:
        f["name"] = names[f["symbol"]]
        f.pop("last", None)
    found.sort(key=lambda f: f["date"], reverse=True)
    return sorted(found, key=lambda f: f["level"] != SERIOUS)


def checked(symbols: list[str], days: int = 30, today: date | None = None) -> int:
    """How many notices were looked at, so that "nothing found" means something."""
    today = today or datetime.now(UTC).date()
    return len({(n["symbol"], n["title"].lower()) for n in
                _notices(symbols, (today - timedelta(days=days)).isoformat())}) if symbols else 0


def refresh() -> list[str]:
    """Save today's large deals. Returns one line if NSE could not be read."""
    if config.is_demo():
        return []
    try:
        deals = nse_deals.latest()
    except SourceError as e:
        return [f"{nse_deals.NAME}: {e}"]
    known = {r["symbol"] for r in database.rows("SELECT symbol FROM instruments WHERE market = 'IN'")}
    days = {d.date for d in deals}
    with database.connect() as db:
        for day in days:  # the file is the whole day, so it replaces what an earlier read saved
            db.execute("DELETE FROM deals WHERE date = ?", (day,))
        db.executemany("INSERT INTO deals VALUES (?,?,?,?,?,?)",
                       [(d.symbol, d.date, d.who, d.side, str(d.quantity), str(d.price))
                        for d in deals if d.symbol in known])
    return []


def warn(today: date | None = None) -> int:
    """One message for each new serious flag on something the user owns. The rest waits for the evening message."""
    new = 0
    for f in find(portfolio.owned_symbols(), 3, today):
        if f["level"] == SERIOUS:
            with database.connect() as db:
                # Told once a month for each kind, because later notices on the same matter have other words.
                key = f"flag:{f['symbol']}:{f['kind']}:"
                since = ((today or datetime.now(UTC).date()) - timedelta(days=30)).isoformat()
                if db.execute("SELECT 1 FROM notifications WHERE key LIKE ? AND created_at >= ?",
                              (key + "%", since)).fetchone():
                    continue
                new += notify.queue(db, "flag", f"{f['name']}: {f['label'].lower()}",
                                    f"{f['title']}\n{f['meaning']}\n{f['source']}, {f['date']}: {f['url']}",
                                    key=key + f["date"])
    return new
