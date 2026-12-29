"""Capital gains on Indian shares by financial year, for checking a tax return. It does not work out the tax owed.

Rules were checked on RULES_CHECKED against the pages in SOURCES. Rates depend on the day of the sale.
"""

import csv
import io
import json
import logging
import time
from collections import defaultdict, deque
from datetime import date, datetime
from decimal import Decimal

from openpyxl import Workbook
from openpyxl.styles import Font

from engine import config, database, portfolio, returns
from engine.portfolio import ZERO
from sources import bse_prices, nse
from sources.base import SourceError

log = logging.getLogger(__name__)
_last_try = float("-inf")

RULES_CHECKED = "2026-12-29"
SOURCES = {
    "Long-term gains, section 198": "https://wm.incometaxindia.gov.in/w/section-198-78",
    "Rates, including section 196": "https://wm.incometaxindia.gov.in/w/determination-of-tax-in-certain-special-cases",
    "Bonus shares, first in first out, shares from before February 2018":
        "https://www.incometaxindia.gov.in/w/tax-on-long-term-capital-gains%E2%80%8B",
    "Using losses": "https://wm.incometaxindia.gov.in/web/guest/w/"
                    "set-off-and-carry-forward-of-losses-under-the-income-tax-law%E2%80%8B",
}
NEW_RATES = "2024-07-23"
FIRST_YEAR = "2018-19"  # before this, long-term gains on shares sold on an exchange were tax-free
GRANDFATHERED = "2018-01-31"
NOTES = [
    "Brokerage and other charges are not taken off, so your real gain is a little lower. STT can never be taken off.",
    "Losses brought forward from earlier years are not used here.",
    "The rates are for shares and equity funds sold on an exchange, where STT is paid.",
    "Dividends are listed by ex-dividend date. One from late March may be paid, and taxed, in the next year.",
    "If a company you held was broken up or merged, correct the cost yourself.",
    "Bonus shares count from the day the price changed. The allotment date in your statement can be a few days later.",
]


def year_of(day: str) -> str:
    """The Indian financial year, April to March: 2025-04-01 is in 2025-26."""
    first = int(day[:4]) - (day[5:7] < "04")
    return f"{first}-{(first + 1) % 100:02d}"


def is_long(bought: str, sold: str) -> bool:
    """Held for more than 12 months. Sold on the same date a year later is still short-term."""
    start = date.fromisoformat(bought)
    try:
        after = start.replace(year=start.year + 1)
    except ValueError:  # 29 February
        after = date(start.year + 1, 2, 28)
    return date.fromisoformat(sold) > after


def rate(kind: str, sold: str) -> Decimal:
    old, new = {"short": ("15", "20"), "long": ("10", "12.5")}[kind]
    return Decimal(new if sold >= NEW_RATES else old)


def tax_free_limit(year: str) -> Decimal:
    return Decimal(125000 if year >= "2024-25" else 100000)


# --- Bonus or split? ---

def answers() -> dict[tuple[str, str], str]:
    found = database.rows("SELECT key, value FROM settings WHERE key LIKE 'share_change:%'")
    return {tuple(r["key"].split(":")[1:]): r["value"] for r in found}


def answer(symbol: str, day: str, kind: str) -> None:
    """The user says whether extra shares were a bonus or a split. Kept apart from the trades, so an import keeps it."""
    if kind not in ("bonus", "split"):
        raise ValueError("Choose bonus or split")
    symbol = symbol.strip().upper()
    if not any(t["type"] == "split" and t["date"] == day for t in portfolio.transactions(symbol)):
        raise database.NotFound(f"{symbol} has no share change on {day}")
    with database.connect() as db:
        db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (f"share_change:{symbol}:{day}", kind))


def _unsure(t: dict) -> bool:
    """Yahoo lists a 1 for 1 bonus and a 1 into 2 split the same way, and the tradebook lists neither."""
    ratio = Decimal(t["quantity"])
    return t["type"] == "split" and t["source"] == "tradebook" and ratio > 1 and ratio == ratio.to_integral_value()


# --- Matching sales to purchases ---

def _match(history: list[dict], known: dict[tuple[str, str], str]) -> tuple[list, list, list, list]:
    """Sales of one stock in one account: (delivery sales, same-day trades, unanswered share changes, real splits).

    Shares bought and sold on the same day are matched with each other first. Only the rest uses up older shares.
    """
    entries: list[dict] = []
    same_day, open_questions, splits = [], [], []

    def put(t: dict, **changes) -> None:
        entries.append({**t, **changes, "id": len(entries)})

    def change(t: dict) -> None:
        kind = known.get((t["symbol"], t["date"])) if _unsure(t) else t["type"]
        if kind is None:
            open_questions.append(t)
        if kind == "bonus" and t["type"] == "split":
            held = sum((lot.quantity for lot in portfolio.replay(entries)[0]), ZERO)
            put(t, type="bonus", quantity=held * (Decimal(t["quantity"]) - 1))
        else:
            put(t)
            if t["type"] == "split":
                splits.append((t["date"], Decimal(t["quantity"])))

    days: dict[str, list[dict]] = defaultdict(list)
    for t in sorted(history, key=lambda t: (t["date"], t["id"])):
        days[t["date"]].append(t)
    for day, todays in days.items():
        # A holding loaded from Zerodha is saved on the day it was loaded, which is not when it was bought.
        trades = [t for t in todays if t["type"] in ("buy", "sell") and t["source"] != "zerodha"]
        changes = [t for t in todays if t["type"] in ("bonus", "split")]
        first = trades[0]["id"] if trades else 0
        for t in todays:
            if t["source"] == "zerodha":
                put(t)
        for t in changes:
            if t["id"] < first or not trades:
                change(t)
        left = {k: deque([t, Decimal(t["quantity"])] for t in trades if t["type"] == k) for k in ("buy", "sell")}
        while left["buy"] and left["sell"]:
            buy, sell = left["buy"][0], left["sell"][0]
            units = min(buy[1], sell[1])
            same_day.append(portfolio.Sale(day, day, units, units * Decimal(buy[0]["price"]),
                                           units * Decimal(sell[0]["price"])))
            for side, item in (("buy", buy), ("sell", sell)):
                item[1] -= units
                if not item[1]:
                    left[side].popleft()
        for t, units in [*left["buy"], *left["sell"]]:
            put(t, quantity=units)
        for t in changes:
            if trades and t["id"] > first:
                change(t)
    sales: list[portfolio.Sale] = []
    portfolio.replay(entries, sales)
    return sales, same_day, open_questions, splits


def _price_2018(symbol: str) -> Decimal | None:
    """The highest price on 31 January 2018, as it was that day. BSE's list is fetched once, then kept."""
    global _last_try
    with nse.FILE.open(encoding="utf-8") as f:
        isin = next((r["isin"][:9] for r in csv.DictReader(f) if r["symbol"] == symbol), None)
    if not isin or config.is_demo():
        return None
    saved = database.rows("SELECT value FROM settings WHERE key = 'highs_2018'")
    if saved:
        highs = json.loads(saved[0]["value"])
    elif time.monotonic() - _last_try < 600:
        return None
    else:
        _last_try = time.monotonic()
        try:
            highs = bse_prices.highs_2018()
        except SourceError as e:
            log.warning("No prices from January 2018: %s", e)
            return None
        with database.connect() as db:
            db.execute("INSERT OR REPLACE INTO settings VALUES ('highs_2018',?)", (json.dumps(highs),))
    return Decimal(highs[isin]) if isin in highs else None


def _cost(s: portfolio.Sale, symbol: str, splits: list[tuple[str, Decimal]]) -> tuple[Decimal, str]:
    """What the shares count as having cost, and a remark.

    For shares from before February 2018 it is the higher of the real cost, and the lower of the price then and the
    sale price.
    """
    if s.bought > GRANDFATHERED or year_of(s.sold) < FIRST_YEAR:
        return s.cost, "Bonus shares, which cost nothing" if not s.cost else ""
    price = _price_2018(symbol)
    if price is None:
        return s.cost, "Bought before February 2018, but the price then is not known. Your taxable gain may be lower"
    for day, ratio in splits:
        if GRANDFATHERED < day <= s.sold:
            price /= ratio
    cost = max(s.cost, min(price * s.quantity, s.proceeds))
    return cost, "Cost raised to the price on 31 January 2018" if cost > s.cost else ""


# --- The summary ---

def _net(sales: list[dict]) -> dict:
    gains = [s["gain"] for s in sales]
    return {"net": sum(gains, ZERO), "profits": sum((g for g in gains if g > 0), ZERO),
            "losses": sum((g for g in gains if g < 0), ZERO), "sales": len(sales)}


def _year(year: str, sales: list[dict], paid: list[dict], waiting: list[dict]) -> dict:
    of = {kind: [s for s in sales if s["kind"] == kind] for kind in ("short", "long", "same_day")}
    result = {kind: _net(found) for kind, found in of.items()}
    short, long = result["short"]["net"], result["long"]["net"]
    # A short-term loss can lower a long-term gain. A long-term loss can only lower long-term gains.
    moved = min(-short, long) if short < 0 < long else ZERO
    after, known = max(long, ZERO) - moved, year >= FIRST_YEAR
    limit = tax_free_limit(year) if known else None
    by_rate: dict[tuple, Decimal] = defaultdict(lambda: ZERO)
    for s in sales:
        if s["rate"] is not None:
            by_rate[(s["kind"], s["rate"])] += s["gain"]
    first = int(year[:4])
    return {
        "year": year, "from": f"{first}-04-01", "to": f"{first + 1}-03-31",
        "finished": date.today().isoformat() > f"{first + 1}-03-31", **result,
        "short_loss_used_on_long": moved, "short_after_losses": max(short, ZERO), "long_after_losses": after,
        "limit": limit, "limit_used": min(after, limit) if known else None,
        "long_above_limit": max(after - limit, ZERO) if known else None,
        "short_loss_left": max(-short - moved, ZERO), "long_loss_left": max(-long, ZERO),
        "by_rate": [{"kind": k, "rate_pct": r, "net": net} for (k, r), net in sorted(by_rate.items(), reverse=True)],
        "dividends": sum((p["amount"] for p in paid), ZERO), "dividends_taxed": year >= "2020-21",
        "sales": sorted(sales, key=lambda s: (s["sold"], s["symbol"], s["bought"]), reverse=True),
        "payments": paid, "waiting": sorted({q["symbol"] for q in waiting}),
    }


def summary() -> dict:
    """Every year with a sale or a dividend, newest first, and this year. Indian shares only."""
    info = {i["symbol"]: i for i in database.rows(
        "SELECT * FROM instruments WHERE symbol IN (SELECT symbol FROM transactions)")}
    listed = {r["symbol"] for r in database.rows("SELECT symbol FROM index_members")} | {"NIFTYBEES"}
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for t in portfolio.transactions():
        groups[(t["symbol"], t["account"])].append(t)
    known, rows, questions, left_out, waiting = answers(), [], {}, {}, defaultdict(list)
    for (symbol, account), history in groups.items():
        if info[symbol]["market"] != "IN" or not any(t["type"] == "sell" for t in history):
            continue
        sales, same_day, unanswered, splits = _match(history, known)
        for s, intraday in [*((s, True) for s in same_day), *((s, False) for s in sales)]:
            year = year_of(s.sold)
            if not s.bought:
                left_out[symbol] = "Sold shares that were loaded from Zerodha without a buy date. Import your tradebook"
                waiting[year].append({"symbol": symbol})
                continue
            open_now = [] if intraday else [q for q in unanswered if q["date"] <= s.sold]
            if open_now:
                for q in open_now:
                    questions[(symbol, q["date"])] = {
                        "symbol": symbol, "name": info[symbol]["name"], "date": q["date"],
                        "new_for_each_old": int(Decimal(q["quantity"]))}
                waiting[year].append({"symbol": symbol})
                continue
            kind = "same_day" if intraday else "long" if is_long(s.bought, s.sold) else "short"
            cost, remark = _cost(s, symbol, splits) if kind == "long" else (
                s.cost, "" if s.cost or kind == "same_day" else "Bonus shares, which cost nothing")
            rows.append({
                "symbol": symbol, "name": info[symbol]["name"], "account": account, "kind": kind, "units": s.quantity,
                "bought": s.bought, "sold": s.sold,
                "days": (date.fromisoformat(s.sold) - date.fromisoformat(s.bought)).days,
                "cost": cost, "paid": s.cost, "received": s.proceeds, "gain": s.proceeds - cost, "remark": remark,
                "rate": None if kind == "same_day" or year < FIRST_YEAR else rate(kind, s.sold)})
    d = returns.dividends()
    paid: dict[str, list[dict]] = defaultdict(list)
    for p in d["payments"]:
        if info[p["symbol"]]["market"] == "IN":
            paid[year_of(p["date"])].append(p)
    by_year: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_year[year_of(r["sold"])].append(r)
    names = sorted({*by_year, *paid, *waiting, year_of(date.today().isoformat())}, reverse=True)
    others = sorted({s for (s, _), h in groups.items()
                     if info[s]["market"] != "IN" and any(t["type"] == "sell" for t in h)})
    return {
        "currency": "INR", "rules_checked": RULES_CHECKED, "sources": SOURCES, "notes": NOTES,
        "years": [_year(y, by_year[y], paid[y], waiting[y]) for y in names],
        "questions": sorted(questions.values(), key=lambda q: (q["symbol"], q["date"])),
        "left_out": [{"symbol": s, "reason": why} for s, why in sorted(left_out.items())],
        "not_covered": others, "check_type": sorted({r["symbol"] for r in rows} - listed),
        "dividends_unknown": sorted({*d["unknown"], *(x["symbol"] for x in d["left_out"]
                                                      if info[x["symbol"]]["market"] == "IN")}),
    }


KINDS = {"short": "Short-term", "long": "Long-term", "same_day": "Same day"}


def warnings(found: dict, year: dict) -> list[str]:
    """What is missing or needs a look, in words. Shown on the screen and written into the Excel file."""
    lines = []
    if year["waiting"]:
        lines.append(f"Not complete. These sales are not counted yet: {', '.join(year['waiting'])}.")
    if found["dividends_unknown"]:
        lines.append(f"Dividends could not be worked out for {', '.join(found['dividends_unknown'])}.")
    check = [s for s in found["check_type"] if s in {r["symbol"] for r in year["sales"]}]
    if check:
        lines.append(f"Check what these are: {', '.join(check)}. They are counted as shares, but gold, silver and debt "
                     "funds and bonds are taxed in other ways.")
    if found["not_covered"]:
        lines.append("US shares and crypto are taxed in other ways and are not here: "
                     f"{', '.join(found['not_covered'])}.")
    return lines


def excel(name: str) -> bytes:
    """One year as an Excel file, with every sale."""
    found = summary()
    year = next((y for y in found["years"] if y["year"] == name), None)
    if not year:
        raise database.NotFound(f"Nothing for {name}")
    book = Workbook()

    def sheet(title: str, rows: list[list], widths: list[int], heading: bool = True) -> None:
        page = book.create_sheet(title)
        for row in rows:
            page.append([round(float(v), 2) if isinstance(v, Decimal) else v for v in row])
        for cells in page.iter_rows():
            for cell in cells:
                if isinstance(cell.value, float):
                    cell.number_format = "#,##0.00"
                elif isinstance(cell.value, str):
                    cell.data_type = "s"  # never a formula
        for letter, width in zip("ABCDEFGHIJKLM", widths, strict=False):
            page.column_dimensions[letter].width = width
        if heading:
            page.freeze_panes = "A2"
            for cell in page[1]:
                cell.font = Font(bold=True)
    book.remove(book.active)
    lines = [["Financial year", year["year"]], ["Made on", datetime.now().date().isoformat()], [],
             ["", "Profits", "Losses", "Net, ₹"]]
    lines += [[f"{KINDS[k]} gains" if k != "same_day" else "Same-day trades",
               year[k]["profits"], year[k]["losses"], year[k]["net"]] for k in KINDS]
    lines += [["Dividends, before tax", "", "", year["dividends"]], [],
              ["Short-term loss used on long-term gains", "", "", year["short_loss_used_on_long"]],
              ["Short-term gains after losses", "", "", year["short_after_losses"]],
              ["Long-term gains after losses", "", "", year["long_after_losses"]]]
    if year["limit"] is not None:
        lines += [["Tax-free limit for long-term gains", "", "", year["limit"]],
                  ["Long-term gains above the limit", "", "", year["long_above_limit"]]]
    lines += [["Short-term loss left", "", "", year["short_loss_left"]],
              ["Long-term loss left", "", "", year["long_loss_left"]], []]
    lines += [[f"{KINDS[r['kind']]} at {r['rate_pct'].normalize():f}%, before using losses", "", "", r["net"]]
              for r in year["by_rate"]]
    lines += [[], *[[w] for w in warnings(found, year)], *[[n] for n in found["notes"]],
              [f"Rules checked on {found['rules_checked']}. A summary to check against your broker's tax report, "
               "not a tax return."]]
    sheet("Summary", lines, [46, 16, 16, 16], heading=False)
    sheet("Sales", [["Kind", "Symbol", "Name", "Account", "Units", "Bought", "Sold", "Days held", "Cost, ₹",
                     "Received, ₹", "Gain, ₹", "Rate, %", "Remark"]] +
          [[KINDS[s["kind"]], s["symbol"], s["name"], s["account"], s["units"], s["bought"], s["sold"], s["days"],
            s["cost"], s["received"], s["gain"], s["rate"], s["remark"]] for s in year["sales"]],
          [12, 14, 32, 12, 10, 12, 12, 10, 14, 14, 14, 9, 50])
    sheet("Dividends", [["Ex-dividend date", "Symbol", "Name", "Units", "Paid on one, ₹", "You got, ₹"]] +
          [[p["date"], p["symbol"], p["name"], p["units"], p["per_share"], p["amount"]] for p in year["payments"]],
          [17, 14, 32, 10, 15, 14])
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()

