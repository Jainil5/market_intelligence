"""Tax dates and what they would change, for the Indian shares the user still owns.

It works out what the published rates would do to a sale on one day or another. It never says to sell. Every amount is
an estimate at the plain rate: no surcharge, no cess, and no losses from earlier years.
"""

from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from engine import database, market, portfolio, tax
from engine.portfolio import ZERO, Sale
from engine.text import money

SOON = 60  # days ahead in which shares that turn long-term are listed
SMALL = Decimal(500)  # rupees; less than this is not worth a message
ADVANCE = [(6, 15, 15), (9, 15, 45), (12, 15, 75), (3, 15, 100)]  # month, day, percent of the year's tax due by then
SOURCE = "https://www.incometaxindia.gov.in/w/section-408-6"
NOTES = [
    "Amounts use the plain rates: 20% up to 12 months and 12.5% after that, above the yearly tax-free limit. Surcharge "
    "and cess are not added, and losses brought forward from earlier years are not known here.",
    "The oldest shares are always sold first, so newer ones cannot be sold before older ones in the same account.",
    "Buying the same shares back costs charges and starts a new 12 months. Ask a tax adviser before you sell only "
    "for tax.",
    "Tax is one part of a decision. A price can move more in a day than the tax you would save.",
]


def long_from(bought: str) -> str:
    """The first day on which a sale counts as long-term."""
    day = date.fromisoformat(bought) + timedelta(days=364)
    while not tax.is_long(bought, day.isoformat()):
        day += timedelta(days=1)
    return day.isoformat()


def _lots(today: date) -> tuple[list[dict], dict[str, str]]:
    """Open lots of Indian shares, oldest first in each account, with what a sale today would count as."""
    info = {i["symbol"]: i for i in database.rows(
        "SELECT * FROM instruments WHERE market = 'IN' AND symbol IN (SELECT symbol FROM transactions)")}
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for t in portfolio.transactions():
        if t["symbol"] in info:
            groups[(t["symbol"], t["account"])].append(t)
    known, found, left_out, now = tax.answers(), [], {}, today.isoformat()
    for (symbol, account), history in groups.items():
        _, _, unanswered, splits, lots = tax._match(history, known)
        if not lots:
            continue
        quote = market.quote(symbol)
        if not quote:
            left_out[symbol] = "No price yet"
        elif any(not lot.date for lot in lots):
            left_out[symbol] = "Loaded from Zerodha without a buy date. Import your tradebook"
        elif unanswered:
            left_out[symbol] = "Say first if its extra shares were a bonus or a split, on the Tax tab"
        else:
            for lot in lots:
                worth, paid = lot.quantity * quote["price"], lot.quantity * lot.price
                turns = long_from(lot.date)
                long = turns <= now
                sale = Sale(lot.date, now, lot.quantity, paid, worth)
                cost = tax._cost(sale, symbol, splits)[0] if long else paid
                found.append({"symbol": symbol, "name": info[symbol]["name"], "account": account,
                              "units": lot.quantity, "bought": lot.date, "long_from": turns,
                              "kind": "long" if long else "short", "worth": worth, "gain": worth - cost})
    return found, left_out


def _tax(short: Decimal, long: Decimal, limit: Decimal, day: str) -> Decimal:
    """Tax at the plain rates on a year's gains, after losses are used the way the law says."""
    if short < 0 < long:
        short, long = ZERO, max(long + short, ZERO)
    return (max(short, ZERO) * tax.rate("short", day) + max(long - limit, ZERO) * tax.rate("long", day)) / 100


def _turning(lots: list[dict], today: date) -> list[dict]:
    """Shares with a gain that become long-term soon, and the difference that makes."""
    now, until = today.isoformat(), (today + timedelta(days=SOON)).isoformat()
    together: dict[tuple, dict] = {}
    for lot in lots:
        if lot["kind"] == "short" and lot["gain"] > 0 and lot["long_from"] <= until:
            one = together.setdefault((lot["symbol"], lot["long_from"]), {
                **{k: lot[k] for k in ("symbol", "name", "long_from")}, "units": ZERO, "gain": ZERO})
            one["units"] += lot["units"]
            one["gain"] += lot["gain"]
    for one in together.values():
        one["tax_before"] = one["gain"] * tax.rate("short", now) / 100
        one["tax_from_then"] = one["gain"] * tax.rate("long", now) / 100
        one["difference"] = one["tax_before"] - one["tax_from_then"]
        one["days"] = (date.fromisoformat(one["long_from"]) - today).days
    return sorted(together.values(), key=lambda t: t["long_from"])


def _losses(lots: list[dict], short: Decimal, long: Decimal, limit: Decimal, now: str) -> list[dict]:
    """Paper losses that would lower this year's tax if they were real, largest effect first.

    Sales start with the oldest shares, so each stock is tried from its oldest lot onwards.
    """
    groups: dict[tuple, list[dict]] = defaultdict(list)
    for lot in lots:
        groups[(lot["symbol"], lot["account"])].append(lot)
    base, found = _tax(short, long, limit, now), []
    for (symbol, _), mine in groups.items():
        best, units, s, g = None, ZERO, ZERO, ZERO
        for lot in mine:
            units += lot["units"]
            s, g = (s + lot["gain"], g) if lot["kind"] == "short" else (s, g + lot["gain"])
            less = base - _tax(short + s, long + g, limit, now)
            if s + g < 0 and less > 0 and (best is None or less > best["less_tax"]):
                best = {"symbol": symbol, "name": lot["name"], "units": units, "short": s, "long": g, "less_tax": less}
        if best:
            found.append(best)
    return sorted(found, key=lambda x: -x["less_tax"])


def dates(today: date) -> list[dict]:
    """The next tax dates, soonest first."""
    found = []
    for y in (today.year, today.year + 1):
        for month, day, part in ADVANCE:
            on = date(y, month, day).isoformat()
            what = f"Advance tax: {part}% of the tax for {tax.year_of(on)} is due by this day"
            found.append({"date": on, "kind": "advance", "what": what})
        end = date(y, 3, 31).isoformat()
        found.append({"date": end, "kind": "year_end", "what": f"The year {tax.year_of(end)} ends. Its tax-free limit "
                                                               "cannot be carried over"})
    return sorted((f for f in found if f["date"] >= today.isoformat()), key=lambda f: f["date"])[:5]


def build(today: date | None = None) -> dict:
    today = today or date.today()
    now, name = today.isoformat(), tax.year_of(today.isoformat())
    summary = tax.summary()
    year = next((y for y in summary["years"] if y["year"] == name), None)
    short, long = (year["short"]["net"], year["long"]["net"]) if year else (ZERO, ZERO)
    limit = tax.tax_free_limit(name)
    lots, left_out = _lots(today)
    # A loss on either side leaves more of the limit free.
    counted = long + min(short, ZERO) if long > 0 else long
    room = max(limit - max(counted, ZERO), ZERO)
    waiting = ZERO  # paper gains that are long-term now
    for lot in lots:
        if lot["kind"] == "long" and lot["gain"] > 0:
            waiting += lot["gain"]
    listed = {r["symbol"] for r in database.rows("SELECT symbol FROM index_members")} | {"NIFTYBEES"}
    ends = date(int(name[:4]) + 1, 3, 31)
    return {
        "currency": "INR", "year": name, "today": now, "year_ends": ends.isoformat(), "days_left": (ends - today).days,
        "short_so_far": short, "long_so_far": long, "tax_so_far": _tax(short, long, limit, now),
        "limit": limit, "limit_left": room, "long_on_paper": waiting,
        "limit_worth": min(room, waiting) * tax.rate("long", now) / 100,
        "turning_long": _turning(lots, today), "losses": _losses(lots, short, long, limit, now),
        "dates": dates(today), "waiting_sales": year["waiting"] if year else [],
        "check_type": sorted({lot["symbol"] for lot in lots} - listed),
        "left_out": [{"symbol": s, "reason": why} for s, why in sorted(left_out.items())],
        "owns_shares": bool(lots or left_out), "notes": NOTES, "source": SOURCE, "rules_checked": tax.RULES_CHECKED}


def due(found: dict) -> list[dict]:
    """What is close enough, and large enough, to say today. Each is {key, symbol, title, text, amount}."""
    inr = lambda amount: money(amount, "INR", 0)  # noqa: E731
    today, ends, says = date.fromisoformat(found["today"]), found["year_ends"], []

    def say(key: str, amount: Decimal, title: str, text: str, symbol: str | None = None) -> None:
        if amount >= SMALL:
            says.append({"key": key, "symbol": symbol, "amount": amount, "title": title, "text": text})

    for t in found["turning_long"]:
        if t["days"] <= 14:
            say(f"long:{t['symbol']}:{t['long_from']}", t["difference"],
                f"{t['name']} turns long-term in {t['days']} day{'' if t['days'] == 1 else 's'}",
                f"{t['units'].normalize():f} shares have a gain of {inr(t['gain'])}. Tax on a sale would be about "
                f"{inr(t['tax_before'])} before {t['long_from']}, and at most {inr(t['tax_from_then'])} from that day.",
                t["symbol"])
    if found["days_left"] <= 45:
        say(f"limit:{found['year']}", found["limit_worth"],
            f"{inr(found['limit_left'])} of this year's tax-free limit is unused",
            f"It ends on {ends}. You have {inr(found['long_on_paper'])} of long-term gains on paper. The limit covers "
            f"tax of up to {inr(found['limit_worth'])}.")
        for x in found["losses"][:1]:
            say(f"loss:{found['year']}", x["less_tax"], "A loss on paper could lower this year's tax",
                f"It only lowers this year's tax if it is booked by {ends}. The largest effect would be "
                f"{inr(x['less_tax'])}, from {x['name']}.", x["symbol"])
    for d in found["dates"]:
        if d["kind"] == "advance" and (date.fromisoformat(d["date"]) - today).days <= 10:
            say(f"advance:{d['date']}", found["tax_so_far"], f"Advance tax is due on {d['date']}",
                f"{d['what']}. It applies if your tax for the year, after TDS, is ₹10,000 or more. Your share sales so "
                f"far come to about {inr(found['tax_so_far'])}, before other income.")
    return says
