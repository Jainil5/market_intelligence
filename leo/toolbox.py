"""What Leo can look up during an investigation. Every lookup only reads, and returns facts with their source.

A fact can carry a key. It is the same each time the same thing is found, so that a task that runs every day can tell
what is new. Prices and other numbers that change daily have no key: they are always different and never news.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from engine import (
    checkup,
    config,
    database,
    events,
    habits,
    holdings_research,
    market,
    outside,
    portfolio,
    redflags,
    research,
    results_day,
    screener,
)
from engine.evidence import Evidence
from engine.text import money
from leo import mywhy, worry
from leo.agents import DataAgent, NewsAgent, ResearchAgent
from sources import news as news_source

STOCK, COMPANY, MARKET, NOTHING = "a stock", "a company", "a market", "nothing"
MOST = 6  # facts from one lookup, so that the local AI can still read them all


@dataclass
class Found:
    evidence: Evidence
    key: str | None = None


@dataclass(frozen=True)
class Tool:
    name: str
    about: str  # what it needs: STOCK, COMPANY, MARKET or NOTHING
    what: str  # said to the AI, and to the user when the AI gives no reason of its own
    look: Callable[[str], list[Found]]


def _plain(items: list[Evidence]) -> list[Found]:
    return [Found(e) for e in items]


def _named(symbol: str, items: list[Evidence]) -> list[Found]:
    """With the name in front, because an investigation can hold the facts of several stocks."""
    name = database.instrument(symbol)["name"]
    for e in items:
        e.text = f"{name.rstrip('.')}. {e.text}"
    return _plain(items)


def _key(symbol: str, key: str, side: str, time: str | None) -> str:
    if key.startswith("flag:"):  # the same notice is found by the lookup for warning signs
        return f"{symbol}:{key}"
    return f"{symbol}:{key}:{side}:{time if key.startswith(('quarter', 'year')) else ''}"


def _price(symbol: str) -> list[Found]:
    return [*_plain(DataAgent().price(symbol)), *_named(symbol, DataAgent().chart(symbol))]


def _numbers(symbol: str) -> list[Found]:
    return _named(symbol, DataAgent().fundamentals(symbol))


def _sides(symbol: str) -> list[Found]:
    info = database.instrument(symbol)
    market.fundamentals(symbol)  # fetches them if they are a day old
    today = datetime.now(UTC).date()
    _, points, _, _ = research.weigh(info, today, screener.table(info["market"]))
    found = []
    for side in (research.FOR, research.AGAINST):
        found += [Found(Evidence("fundamental", f"{info['name']}, {side} it: {p.text}", p.source, p.time, p.url,
                                 symbol), _key(symbol, p.key, side, p.time))
                  for p in [p for p in points if p.side == side][:4]]
    return found


def _results(symbol: str) -> list[Found]:
    r = results_day.build(symbol)
    if not r:
        return []
    day = r["announced"]["day"] if r["announced"] else r["end"]
    say = lambda text, key: Found(Evidence("fundamental", text, r["source"], day, r["url"], symbol),  # noqa: E731
                                  f"{symbol}:results:{r['end']}:{key}")
    found = [say(f"{r['name']}, quarter to {r['end']}: {results_day.summary(r)}", "sum")]
    for word, points in (("New", (r["changed"] or {}).get("new", [])),
                         ("No longer true", (r["changed"] or {}).get("gone", []))):
        found += [say(f"{r['name']}: {word} with these results, {p['side']} the company: {p['text']}",
                      f"{word}:{p['key']}") for p in points[:3]]
    return found + _plain([Evidence("fundamental", f"{r['name']}: {n}", r["source"], day, symbol=symbol)
                           for n in r["notes"] if n.startswith("These are old")])


def _similar(symbol: str) -> list[Found]:
    info = database.instrument(symbol)
    p = research.peers(symbol, screener.table(info["market"]))
    if not p:
        return []
    names = {"pe_ratio": ("price to yearly profit", ""), "profit_margin_pct": ("profit margin", "%"),
             "return_on_equity_pct": ("return on equity", "%"), "revenue_growth_pct": ("revenue growth in a year", "%"),
             "change_1y_pct": ("price change in a year", "%")}
    texts = [f"{info['name']}, {word}: {p['me'][k]:.1f}{unit}. For similar companies it is typically "
             f"{p['typical'][k]:.1f}{unit}." for k, (word, unit) in names.items()
             if p["me"][k] is not None and p["typical"][k] is not None]
    others = ", ".join(o["name"] for o in p["others"][:5])
    return _plain([Evidence("fundamental", t, "Calculated from company reports and prices", symbol=symbol)
                   for t in [*texts, f"{info['name']} is compared with companies of its sector and nearest size, such "
                             f"as {others.rstrip('.')}."]])


def _news(symbol: str) -> list[Found]:
    since = NewsAgent._utc(datetime.now(UTC) - timedelta(days=14))
    items = news_source.important(news_source.latest([symbol], since, limit=60))[:MOST]
    return [Found(e, n["url"]) for e, n in zip(NewsAgent._evidence(items, symbol), items, strict=True)]


def _flags(symbols: list[str]) -> list[Found]:
    found = [Found(Evidence("filing", f"{f['name']}: {f['label'].lower()}. {f['meaning']} The notice says: "
                            f"{f['title']}", f["source"], f["date"], f["url"], f["symbol"]),
                   f"{f['symbol']}:flag:{f['kind']}:{f['date']}") for f in redflags.find(symbols, 90)[:MOST]]
    if not found and (read := redflags.checked(symbols, 90)):
        found = _plain([Evidence("filing", f"No warning sign was found in the titles of {read} company notices of the "
                                 "past 90 days.", "Saved notices")])
    return found


def _dates(symbols: list[str], days: int) -> list[Found]:
    return [Found(Evidence("event", f"{e['name']}: {e['what']} on {e['date']}"
                           f"{' or around then' if e['kind'] == 'expected' else ''}.", e["source"], e["announced"],
                           e["url"], e["symbol"]), f"{e['symbol']}:{e['kind']}:{e['date']}")
            for e in events.upcoming(symbols, days)[:MOST]]


def _habits(symbol: str) -> list[Found]:
    return _plain([Evidence("price", t, "Calculated from daily prices", symbol=symbol)
                   for t in habits.lines(habits.build(symbol))])


def _forecast(symbol: str) -> list[Found]:
    return _plain(DataAgent().forecast(symbol))


def _market(code: str) -> list[Found]:
    return _plain([*ResearchAgent().market(code)[:MOST], *NewsAgent().about_markets([code], limit=3)])


def _economy(_: str) -> list[Found]:
    found = outside.economy()
    rows = []
    for n in found["numbers"]:
        ago = "" if n["month"] is None else f", against {outside.show(n, n['month'])} a month before"
        rows.append(Evidence("market", f"{n['name']}: {outside.show(n, n['now'])}{ago}. {n['meaning']}",
                             "Yahoo Finance", n["date"]))
    return _plain([*rows[:5], *(Evidence("odds", outside.bet_line(b), "Polymarket", b["at"]) for b in found["bets"])])


def _owned(_: str) -> list[Found]:
    summary = portfolio.summary()
    held = sorted((h for h in summary["holdings"] if h["value_inr"]), key=lambda h: -h["value_inr"])
    if not held:
        return []
    total = summary["total"]["value"]
    rows = [f"{h['name']} is {h['value_inr'] / total * 100:.0f}% of the user's shares, worth "
            f"{money(h['value_inr'], 'INR', 0)}." for h in held[:MOST]]
    c = checkup.build()
    if c["alike"]:
        rows.append(f"The {c['alike']['holdings']} holdings swing like about {c['alike']['like_separate']:.1f} "
                    "unrelated ones of equal size.")
    return _plain([Evidence("portfolio", t, "Your holdings and saved prices") for t in rows])


def _moved(_: str) -> list[Found]:
    found = mywhy.build()
    if not found["holdings"]:
        return []
    return _plain([Evidence("portfolio", mywhy.line(found), "Your holdings", found["date"]),
                   *(Evidence("portfolio", f"{h['name']} changed by {float(h['change_pct']):+.1f}%. {h['reason']}",
                              "Your holdings", h["date"], symbol=h["symbol"])
                     for h in found["holdings"] if h["reason"])][:MOST])


def _companies(_: str) -> list[Found]:
    """What the user's companies share, and the weightiest fact on each side of the largest."""
    found, rows = holdings_research.build(), []
    for t in found["shared"][:3]:
        who = sorted(c["symbol"] for c in t["companies"])
        rows.append(Found(Evidence("fundamental", f"{t['label']} at {len(who)} of the companies owned: "
                                   f"{', '.join(c['name'] for c in t['companies']).rstrip('.')}.",
                                   "Company reports, prices and notices", found["day"]),
                          f"shared:{t['label']}:{','.join(who)}"))
    for c in found["companies"][:5]:
        rows += [Found(Evidence("fundamental", f"{c['name']}, {side} it: {p['text']}", p["source"], p["time"], p["url"],
                                c["symbol"]),
                       _key(c["symbol"], p["key"], side, p["time"]))
                 for side in ("against", "for") for p in c[side][:1]]
    return rows


def _look(_: str) -> list[Found]:
    """What needs a look today, as on the What matters page."""
    if not portfolio.owned_symbols():
        return []
    found = worry.build()
    return [Found(Evidence("portfolio", worry.headline(found), "Your holdings, their notices and prices")),
            *(Found(Evidence("news", f"{i['title']}. {i['text']}", i["source"], url=i["url"], symbol=i["symbol"]),
                    f"look:{i['key']}") for i in found["look"][:MOST - 1])]


TOOLS = {t.name: t for t in (
    Tool("price", STOCK, "The latest move, trend, momentum and risk of the price", _price),
    Tool("company_numbers", COMPANY, "Market value, revenue, profit, debt and cash flow", _numbers),
    Tool("both_sides", COMPANY, "The strongest facts for and against the company", _sides),
    Tool("results", COMPANY, "The newest quarterly results and what they changed", _results),
    Tool("similar_companies", COMPANY, "Its numbers next to those of similar companies", _similar),
    Tool("news", STOCK, "Headlines and filings of the past two weeks", _news),
    Tool("warning_signs", COMPANY, "Warning signs in company notices of the past 90 days", lambda s: _flags([s])),
    Tool("dates", COMPANY, "The dates of results, dividends and meetings coming up", lambda s: _dates([s], 90)),
    Tool("price_habits", STOCK, "Past deep falls, how long they lasted, and what holding it brought", _habits),
    Tool("forecast", STOCK, "The experimental model's estimate and how reliable it has been", _forecast),
    Tool("market", MARKET, "How a whole market, its sectors and leaders did", _market),
    Tool("economy", NOTHING, "The rupee, oil, gold, interest and the odds on central banks", _economy),
    Tool("my_holdings", NOTHING, "What the user owns, how large each holding is and how alike they are", _owned),
    Tool("my_move", NOTHING, "Why the user's holdings moved in the latest session", _moved),
    Tool("my_companies", NOTHING, "Facts about the companies the user owns and the problems they share", _companies),
    Tool("needs_a_look", NOTHING, "What needs a look today among what the user owns", _look),
    Tool("my_dates", NOTHING, "Results and dividends coming up at what the user owns",
         lambda _: _dates(portfolio.owned_symbols(), 30)),
)}


def target(tool: Tool, about: str) -> str:
    """The symbol or market this lookup is for. Raises ValueError with what is wrong with it."""
    about = str(about or "").strip()
    if tool.about == NOTHING:
        return ""
    if tool.about == MARKET:
        if about.upper() not in config.MARKETS:
            raise ValueError(f"{tool.name} needs one of {', '.join(config.MARKETS)}")
        return about.upper()
    try:
        info = database.instrument(about)
    except database.NotFound as e:
        raise ValueError(f"{about or 'nothing'} is not a symbol") from e
    if tool.about == COMPANY and not research.is_company(info):
        raise ValueError(f"{info['name']} is not a company, so {tool.name} has nothing on it")
    return info["symbol"]
