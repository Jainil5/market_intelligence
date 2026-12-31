"""One company looked at from every side: the strongest facts for it and against it, and what could go wrong.

Facts are sorted into the two sides by fixed rules, written down here. Nothing adds them up to a score or a verdict,
because that would be advice. A number we do not have is named in `missing`, never guessed.
"""

import json
import math
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, timedelta
from statistics import mean, median

from engine import config, database, filings, market, outside, portfolio, redflags, screener
from engine.text import money, moved

FOR, AGAINST = "for", "against"
PEERS, FEWEST_PEERS = 8, 4
FLAG_DAYS = 90
YEARS = 10  # how long the growth lasts in "what the price assumes"
# (return a year an owner wants, growth for ever after), in percent. Starting points that the user can change.
ASSUMED = {"INR": (12.0, 5.0), "USD": (9.0, 3.0)}
INDEX = {"IN": "NIFTY50", "US": "SP500"}
FINANCE = "Financial Services"
NOTES = [
    "Each fact is put on a side by a fixed rule, such as profit up or down by 10%. The rules do not know the business, "
    "and a fact can matter more or less than it looks.",
    "The number of points on a side means nothing. One serious problem can outweigh all the rest.",
    "Similar companies are those of the same sector and the nearest size that you follow. Some may do quite different "
    "work.",
]


@dataclass
class Point:
    key: str  # what the point is about; the same key on another day is the same point
    side: str
    text: str
    source: str
    time: str | None = None
    url: str | None = None
    weight: int = 1  # 3 is shown first


def _series(symbol: str) -> dict[str, list[tuple[str, float]]]:
    found: dict[str, list[tuple[str, float]]] = {}
    for r in database.rows("SELECT field, period_end, value FROM fundamentals WHERE symbol = ? ORDER BY period_end",
                           (symbol,)):
        found.setdefault(r["field"], []).append((r["period_end"], r["value"]))
    return found


def facts(symbol: str) -> tuple[dict[str, list[tuple[str, float]]], set[str], dict | None]:
    """(numbers from its reports with the gaps in the quarters filled, the quarters that were worked out, a newer filing
    that cannot be compared with them)."""
    known = _series(symbol)
    quarters, worked_out, alone = filings.quarters(symbol, known)
    return {**known, **quarters}, worked_out, alone


def big(value: float, currency: str) -> str:
    size, unit = (1e7, "crore") if currency == "INR" else (1e9, "billion")
    return f"{money(value / size, currency, 0 if abs(value / size) >= 100 else 1)} {unit}"


def _apart(end: str, later: str) -> int:
    return (date.fromisoformat(later) - date.fromisoformat(end)).days


def year_before(points: list[tuple[str, float]], end: str) -> float | None:
    day = date.fromisoformat(end)
    return next((v for e, v in points if 350 <= (day - date.fromisoformat(e)).days <= 380), None)


def _change(points: list[tuple[str, float]]) -> tuple[str, float, float, float | None] | None:
    """(end of the newest period, its value, the same a year before, change in percent if that means something)."""
    if not points:
        return None
    end, value = points[-1]
    before = year_before(points, end)
    if before is None:
        return None
    return end, value, before, (value / before - 1) * 100 if before > 0 else None


def _growth(points: list[tuple[str, float]]) -> tuple[float, int] | None:
    """(growth a year in percent, over how many years) between the oldest and the newest yearly report."""
    if len(points) < 3 or points[0][1] <= 0 or points[-1][1] <= 0:
        return None
    years = round((date.fromisoformat(points[-1][0]) - date.fromisoformat(points[0][0])).days / 365.25)
    return ((points[-1][1] / points[0][1]) ** (1 / years) - 1) * 100, years


def results(facts: dict) -> dict:
    """The newest quarter and the newest year, each next to the same period a year earlier. If the source lacks the
    quarter of a year ago, the quarter before the newest is used, and `skipped` names the newest."""
    found = {}
    for name, fields in {"quarter": ("quarter_revenue", "quarter_profit"), "year": ("revenue", "net_income")}.items():
        series = [facts.get(f, []) for f in fields]
        newest = max((s[-1][0] for s in series if s), default=None)
        for back in range(2 if name == "quarter" else 1):
            revenue, profit = (_change(s[:len(s) - back]) for s in series)
            if revenue or profit:
                break
        ends = {c[0] for c in (revenue, profit) if c}
        if len(ends) != 1:  # never put two periods side by side
            continue
        end = ends.pop()
        found[name] = {"end": end, "skipped": newest if newest != end else None, **{
            word: {"now": c[1], "before": c[2], "change_pct": c[3]} if c else None
            for word, c in (("revenue", revenue), ("profit", profit))}}
    return found


def one_time(info: dict, facts: dict) -> str | None:
    """Why the newest yearly profit may hold a gain that will not come again, or None."""
    profit, sales = (dict(facts.get(f, [])[-2:]) for f in ("net_income", "revenue"))
    ends = sorted(set(profit) & set(sales))
    if info["sector"] == FINANCE or not ends or profit[ends[-1]] <= 0:
        return None
    end = ends[-1]
    if 0 < dict(facts.get("operating_profit", [])).get(end, 0) < profit[end]:
        return "Its net profit is higher than its profit from operations, so part of it came from something else."
    if len(ends) == 2 and all(sales[e] > 0 for e in ends):
        before, now = (profit[e] / sales[e] * 100 for e in ends)
        if now - before >= 25:
            was = f"a loss of {-before:.0f}%" if before < 0 else f"{before:.0f}%"
            return (f"Its net profit went from {was} to {now:.0f}% of its revenue in one year. A one-time gain often "
                    "does that, so this profit may not come again.")
    return None


def peers(symbol: str, table: list[dict]) -> dict | None:
    """The company next to those of its sector that are nearest in size."""
    me = next((r for r in table if r["symbol"] == symbol), None)
    if not me or not me["market_cap"]:
        return None
    others = [r for r in table if r["sector"] == me["sector"] and r["symbol"] != symbol and r["market_cap"]]
    others.sort(key=lambda r: abs(math.log(r["market_cap"] / me["market_cap"])))
    others = others[:PEERS]
    if len(others) < FEWEST_PEERS:
        return None
    fields = ["pe_ratio", "price_to_book", "profit_margin_pct", "return_on_equity_pct", "revenue_growth_pct",
              "debt_to_equity", "usual_daily_move_pct", "change_1y_pct"]
    typical = {}
    for f in fields:
        values = [r[f] for r in others if r[f] is not None]
        typical[f] = round(median(values), 2) if len(values) >= FEWEST_PEERS else None
    keep = lambda r: {k: r[k] for k in ("symbol", "name", "market_cap", *fields)}  # noqa: E731
    return {"sector": me["sector"], "me": keep(me), "typical": typical, "others": [keep(r) for r in others]}


def risk(symbol: str, code: str) -> dict | None:
    """How the price behaved over the past year, from daily closes."""
    bars = market.candles(symbol)
    if bars.empty:
        return None
    since = (date.fromisoformat(bars["date"].iloc[-1]) - timedelta(days=365)).isoformat()
    close = bars[bars["date"] >= since].set_index("date")["close"]
    daily = close.pct_change().dropna()
    if len(daily) < 100:
        return None
    fall = close / close.cummax() - 1
    low = fall.idxmin()
    high = close[:low].idxmax()
    back = close[low:][close[low:] >= close[high]]
    worst = daily.nsmallest(math.ceil(len(daily) * .05))  # the worst 1 day in 20
    found = {"since": close.index[0], "until": close.index[-1], "bad_day_pct": float(worst.iloc[-1] * 100),
             "worst_day_pct": float(daily.min() * 100), "worst_day": daily.idxmin(),
             "fall_pct": float(fall.min() * 100), "fall_from": high, "fall_to": low,
             "recovered": back.index[0] if len(back) else None, "index": None, "with_index": None}
    if index := INDEX.get(code):
        both = daily.to_frame("one").join(
            market.candles(index).set_index("date")["close"].reindex(close.index).pct_change(fill_method=None)
            .rename("index"), how="inner").dropna()
        if len(both) >= 60 and both["index"].var():
            found["index"] = database.instrument(index)["name"]
            found["with_index"] = float(both["one"].cov(both["index"]) / both["index"].var())
    return found


def _worth(base: float, growth: float, wanted: float, after: float) -> float:
    """Today's value of cash that grows for YEARS and then at `after` for ever, for an owner who wants `wanted`."""
    total, cash = 0.0, base
    for year in range(1, YEARS + 1):
        cash *= 1 + growth / 100
        total += cash / (1 + wanted / 100) ** year
    return total + cash * (1 + after / 100) / ((wanted - after) / 100) / (1 + wanted / 100) ** YEARS


def assumed_growth(cash: float, price_of_all: float, wanted: float, after: float) -> float | None:
    """The growth a year that makes the cash flow worth today's price. None if it is outside -50% to 100%."""
    if cash <= 0 or price_of_all <= 0:
        return None
    if after >= wanted:
        raise ValueError("The return you want must be higher than the growth for ever after")
    low, high = -50.0, 100.0
    if not _worth(cash, low, wanted, after) <= price_of_all <= _worth(cash, high, wanted, after):
        return None
    for _ in range(60):
        middle = (low + high) / 2
        low, high = (middle, high) if _worth(cash, middle, wanted, after) < price_of_all else (low, middle)
    return (low + high) / 2


def price_assumes(info: dict, facts: dict, market_cap: float | None, wanted: float | None = None,
                  after: float | None = None) -> dict:
    """What today's price takes for granted about the company's cash. It is not a value and not a target."""
    usual = ASSUMED.get(info["currency"], ASSUMED["USD"])
    wanted, after = usual[0] if wanted is None else wanted, usual[1] if after is None else after
    found = {"wanted_pct": wanted, "after_pct": after, "years": YEARS, "growth_pct": None, "reason": None}
    flows = facts.get("free_cash_flow", [])[-3:]
    if info["sector"] == FINANCE:
        return {**found, "reason": "For banks and other finance companies, cash flow does not measure what they earn"}
    if not market_cap or len(flows) < 3:
        return {**found, "reason": "Three years of free cash flow are not available"}
    cash = mean(v for _, v in flows)
    if cash <= 0:
        return {**found, "cash": cash, "reason": "Over the last three years, the business used more cash than it made"}
    debt = facts.get("total_debt", [(None, 0.0)])[-1][1]
    whole = market_cap + debt - facts.get("cash", [(None, 0.0)])[-1][1]
    growth = assumed_growth(cash, whole, wanted, after)
    past = _growth(facts.get("revenue", []))
    return {**found, "cash": cash, "growth_pct": growth, "price_of_all": whole,
            "past_growth_pct": past and past[0], "past_years": past and past[1],
            "reason": None if growth is not None else "No growth between -50% and 100% a year fits this price",
            "if_wanted": [{"wanted_pct": w, "growth_pct": assumed_growth(cash, whole, w, after)}
                          for w in (wanted - 2, wanted, wanted + 2) if w > after]}


def company_points(info: dict, facts: dict, found: dict) -> list[Point]:
    points, currency = [], info["currency"]
    add = lambda *a, **k: points.append(Point(*a, **k))  # noqa: E731
    yahoo = "Yahoo Finance, company reports"
    in_words = lambda v: big(v, currency)  # noqa: E731
    for name, label in (("quarter", "in the quarter to"), ("year", "in the year to")):
        if not (r := found["results"].get(name)):
            continue
        for what, weight in (("profit", 3 if name == "quarter" else 2), ("revenue", 1)):
            if not (c := r[what]):
                continue
            end, now, before, change = r["end"], c["now"], c["before"], c["change_pct"]
            word = "Net profit" if what == "profit" else "Revenue"
            if now < 0 and what == "profit":
                add(f"{name}_profit", AGAINST, f"It made a loss of {in_words(-now)} {label} {end}"
                    + (f", after a profit of {in_words(before)} a year before." if before > 0 else
                       f". A year before, the loss was {in_words(-before)}."), yahoo, end, weight=3)
            elif before < 0 and what == "profit":
                add(f"{name}_profit", FOR, f"It made a profit of {in_words(now)} {label} {end}, after a loss of "
                    f"{in_words(-before)} a year before.", yahoo, end, weight=3)
            elif change is not None and abs(change) >= 10:
                add(f"{name}_{what}", FOR if change > 0 else AGAINST, f"{word} {moved(change)} {label} {end}, to "
                    f"{in_words(now)}.", yahoo, end, weight=weight)
    if (g := _growth(facts.get("revenue", []))) and (g[0] >= 10 or g[0] <= 0):
        end = facts["revenue"][-1][0]
        add("growth", FOR if g[0] > 0 else AGAINST, f"Revenue {'grew' if g[0] > 0 else 'shrank'} {abs(g[0]):.0f}% a "
            f"year over the {g[1]} years to {end}.", yahoo, end, weight=2)
    if info["sector"] != FINANCE:
        points += _cash_and_debt(facts, yahoo, in_words)
    return points


def _cash_and_debt(facts: dict, source: str, big) -> list[Point]:
    points = []
    last = lambda f: facts[f][-1] if facts.get(f) else (None, None)  # noqa: E731
    end, profit = last("net_income")
    if end is None:
        return []
    same = lambda f: last(f)[1] if last(f)[0] == end else None  # noqa: E731  never mix two years
    paid = dict(facts.get("operating_cash_flow", []))
    both = [(paid[e], p) for e, p in facts["net_income"][-3:] if e in paid]
    if len(both) == 3 and (earned := sum(p for _, p in both)) > 0:
        share = sum(c for c, _ in both) / earned * 100
        if share < 70:
            points.append(Point("cash", AGAINST, f"Over three years, only {share:.0f}% of its reported profit came in "
                                "as cash from the business." if share >= 0 else "Over three years it reported a "
                                "profit, but the business used up cash.", source, end, weight=2))
        elif share >= 100:
            points.append(Point("cash", FOR, "Over three years, the business brought in at least as much cash as the "
                                f"profit it reported ({share:.0f}%).", source, end, weight=1))
    debt, worth, interest, earned = (same(f) for f in ("total_debt", "equity", "interest", "operating_profit"))
    if worth is not None and worth <= 0:
        points.append(Point("debt", AGAINST, "It owes more than it owns.", source, end, weight=3))
    elif debt is not None and worth:
        ratio = debt / worth
        if ratio >= 1.5:
            points.append(Point("debt", AGAINST, f"Its debt of {big(debt)} is {ratio:.1f} times its net worth.", source,
                                end, weight=2))
        elif ratio <= .3:
            points.append(Point("debt", FOR, f"It has little debt: {ratio * 100:.0f}% of its net worth.", source, end))
    if interest and interest > 0 and earned is not None and earned / interest < 2:
        points.append(Point("interest", AGAINST, "Its profit before interest and tax does not cover its interest."
                            if earned < interest else "Its profit before interest and tax is only "
                            f"{earned / interest:.1f} times its interest.", source, end, weight=3))
    return points


def _peer_points(p: dict | None) -> list[Point]:
    if not p:
        return []
    points, me, typical = [], p["me"], p["typical"]
    source = f"Calculated from prices and reports of {len(p['others'])} similar companies"
    pe, usual = me["pe_ratio"], typical["pe_ratio"]
    if pe and usual and (pe >= usual * 1.4 or pe <= usual * .7):
        points.append(Point("price", AGAINST if pe > usual else FOR, f"Its shares cost {pe:.1f} times yearly profit. "
                            f"For similar companies it is typically {usual:.1f}.", source, weight=2))
    for field, name, gap in (("profit_margin_pct", "profit margin", 4),
                             ("return_on_equity_pct", "return on equity", 5)):
        mine, usual = me[field], typical[field]
        if mine is not None and usual is not None and abs(mine - usual) >= gap:
            points.append(Point(field, FOR if mine > usual else AGAINST, f"Its {name} is {mine:.1f}%. For similar "
                                f"companies it is typically {usual:.1f}%.", source, weight=2 if mine > usual else 1))
    return points


def _price_points(symbol: str, r: dict | None) -> list[Point]:
    points, source = [], "Calculated from daily prices"
    bars = market.candles(symbol)
    if len(bars) >= 200:
        last, average = float(bars["close"].iloc[-1]), float(bars["close"].tail(200).mean())
        gap = (last / average - 1) * 100
        if abs(gap) >= 5:
            points.append(Point("trend", FOR if gap > 0 else AGAINST, f"The price is {abs(gap):.0f}% "
                                f"{'above' if gap > 0 else 'below'} its 200-day average.", source,
                                bars["date"].iloc[-1]))
    if r and r["fall_pct"] <= -30:
        points.append(Point("fall", AGAINST, f"It fell {-r['fall_pct']:.0f}% between {r['fall_from']} and "
                            f"{r['fall_to']}" + (f", and was back by {r['recovered']}." if r["recovered"] else
                                                 ", and is not back yet."), source, r["fall_to"], weight=2))
    if r and r["with_index"] is not None and r["with_index"] >= 1.3:
        points.append(Point("swings", AGAINST, f"It swings more than the market: about {r['with_index']:.1f}% for each "
                            f"1% of the {r['index']}.", source, r["until"]))
    return points


def _flag_points(symbol: str, today: date) -> list[Point]:
    return [Point(f"flag:{f['kind']}:{f['date']}", AGAINST, f"{f['label']}: {f['title']}", f["source"], f["date"],
                  f["url"], 3 if f["level"] == redflags.SERIOUS else 2)
            for f in redflags.find([symbol], FLAG_DAYS, today)[:4]]


def reason(symbol: str) -> str:
    """Why the user owns or watches it, in their own words. Until they write it here, the notes on their trades."""
    if saved := database.rows("SELECT text FROM reasons WHERE symbol = ?", (symbol,)):
        return saved[0]["text"]
    held = next((p for p in portfolio.positions() if p["symbol"] == symbol and p["quantity"]), None)
    return "\n".join(dict.fromkeys(held["notes"])) if held else ""


def save_reason(symbol: str, text: str) -> None:
    symbol, text = database.instrument(symbol)["symbol"], text.strip()
    if len(text) > 2000:
        raise ValueError("Keep it under 2,000 characters")
    with database.connect() as db:
        db.execute("INSERT OR REPLACE INTO reasons VALUES (?,?,?)", (symbol, text, database.now()))


def _since_bought(symbol: str, facts: dict) -> dict | None:
    """What the reports said when the user first bought what they still own, and what they say now."""
    held = next((p for p in portfolio.positions() if p["symbol"] == symbol and p["quantity"]), None)
    days = [lot.date for lot in held["lots"] if lot.date] if held else []
    if not days:
        return None
    bought, changes = min(days), []
    for field, label in (("revenue", "Yearly revenue"), ("net_income", "Yearly net profit"),
                         ("total_debt", "Total debt")):
        rows = facts.get(field, [])
        before = [r for r in rows if r[0] <= bought]
        if before and rows[-1][0] > before[-1][0]:
            changes.append({"what": label, "then": before[-1][1], "then_end": before[-1][0], "now": rows[-1][1],
                            "now_end": rows[-1][0]})
    return {"bought": bought, "average_price": held["average_price"], "changes": changes}


def compare_with_last(symbol: str, points: list[Point], today: str, keep: bool = True) -> dict | None:
    """What is new and what is gone since the last day the user looked. `keep` saves today's list for the next time."""
    now = {p.key: {"side": p.side, "text": p.text} for p in points}
    with database.connect() as db:
        last = db.execute("SELECT day, points FROM research_seen WHERE symbol = ? AND day < ? "
                          "ORDER BY day DESC LIMIT 1", (symbol, today)).fetchone()
        if keep:
            db.execute("INSERT OR REPLACE INTO research_seen VALUES (?,?,?)", (symbol, today, json.dumps(now)))
            # Only the last look before today is ever needed.
            db.execute("DELETE FROM research_seen WHERE symbol = ? AND day < ?",
                       (symbol, last["day"] if last else today))
    if not last:
        return None
    before = json.loads(last["points"])
    now, before = ({k: {"key": k, **v} for k, v in points.items()} for points in (now, before))
    turned = lambda key: key in before and key in now and before[key]["side"] != now[key]["side"]  # noqa: E731
    return {"day": last["day"], "new": [v for k, v in now.items() if k not in before or turned(k)],
            # A notice leaves the list because it is old, not because it stopped being true.
            "gone": [v for k, v in before.items() if turned(k) or k not in now and not k.startswith("flag:")]}


def is_company(info: dict) -> bool:
    return info["market"] != "CRYPTO" and info["sector"] != "Index"


def weigh(info: dict, today: date, table: list[dict]) -> tuple[dict, list[Point], dict, set[str]]:
    """(what was worked out, every point with the weightiest first, the numbers used, the quarters worked out), from
    saved data only. `table` is the screener's, for the market of this company."""
    symbol = info["symbol"]
    known, worked_out, _ = facts(symbol)
    me = next((r for r in table if r["symbol"] == symbol), None)
    report = me and me["report"]
    if not report:  # too old to say anything about the company now
        known = {}
    found = {"symbol": symbol, "name": info["name"], "currency": info["currency"], "sector": info["sector"],
             "day": today.isoformat(), "report": report, "results": results(known), "peers": peers(symbol, table),
             "risk": risk(symbol, info["market"]), "one_time": one_time(info, known),
             "market_cap": me and me["market_cap"]}
    points = [*_flag_points(symbol, today), *company_points(info, known, found), *_peer_points(found["peers"]),
              *_price_points(symbol, found["risk"])]
    if me and (me["dividend_yield_pct"] or 0) >= 3:
        points.append(Point("dividend", FOR, f"It paid {me['dividend_yield_pct']:.1f}% of its price in dividends over "
                            "the past year.", "Yahoo Finance", me["date"]))
    if found["one_time"]:  # then nothing good may rest on that profit
        points = [p for p in points if p.side == AGAINST or p.key not in
                  ("year_profit", "price", "profit_margin_pct", "return_on_equity_pct", "cash")]
        points.append(Point("one_time", AGAINST, found["one_time"], "Yahoo Finance, company reports", report, weight=3))
    points.sort(key=lambda p: -p.weight)
    return found, points, known, worked_out


def build(symbol: str, today: date | None = None, remember: bool = False) -> dict:
    """Everything on the Research tab. `remember` keeps today's points, to show what is new next time."""
    info = database.instrument(symbol)
    if not is_company(info):
        raise ValueError(f"{info['name']} is not a company, so there is no company research for it")
    symbol, today = info["symbol"], today or datetime.now(UTC).date()
    market.fundamentals(symbol)  # fetches them if they are a day old
    found, points, known, worked_out = weigh(info, today, screener.table(info["market"]))
    found |= {"outside": outside.about(symbol), "price_assumes": price_assumes(info, known, found.pop("market_cap"))}
    missing = []
    if not known:
        missing.append("No yearly report from the past two years is available, or it is in another currency")
    elif "quarter" not in found["results"]:
        missing.append("The newest quarter could not be compared with a year ago")
    elif skipped := found["results"]["quarter"]["skipped"]:
        missing.append(f"The quarter to {skipped}, because its source has no numbers for the same quarter "
                       "a year before")
    if (q := found["results"].get("quarter")) and any(350 <= _apart(e, q["end"]) <= 380 for e in worked_out):
        found["notes"] = [f"The quarter a year before the one to {q['end']} is worked out: the whole year less the "
                          "other three quarters."]
    if not found["peers"]:
        missing.append("There are too few followed companies of its sector to compare with")
    if not found["risk"]:
        missing.append("There are too few prices to measure its risk")
    if info["market"] != "IN":
        missing.append("Red flags are looked for in notices on Indian exchanges only")
    return {**found, "for": [asdict(p) for p in points if p.side == FOR],
            "against": [asdict(p) for p in points if p.side == AGAINST], "missing": missing,
            "notes": [*NOTES, *found.get("notes", [])],
            "reason": reason(symbol), "since_bought": _since_bought(symbol, known),
            "since_last": compare_with_last(symbol, points, found["day"]) if remember else None,
            "market": config.MARKETS[info["market"]]}
