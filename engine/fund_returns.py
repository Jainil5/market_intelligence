"""Return a year on the user's mutual funds, against the same money in the Nifty 50.

The same method as for shares, in `returns`: each instalment also goes into the index that day, and comes out when those
units are sold. The money put in comes from the fund statement.
"""

from collections import defaultdict
from datetime import date
from decimal import Decimal

from engine import funds, market, returns, wealth
from engine.portfolio import ZERO

FREE = {"bonus", "dividend_reinvest", "segregation"}  # units that took no new money from the user
CLOSE = Decimal("0.01")  # units may differ this much from the statement's total, from rounding
NOTES = [
    "A fund's own fee is already in its price. Stamp duty, taxes and an adviser's separate fee are left out.",
    "Payouts that were put back into a fund count as its profit, and payouts to your bank count as cash.",
    "A switch counts as selling one fund and buying the other.",
    "A debt, liquid or gold fund is not meant to move like the Nifty 50, so for those the difference says little.",
]
PLAIN_INDEX = "The Nifty 50's dividends are not known as far back as your first instalment, so they are left out. " \
              "Your funds keep theirs, which makes the Nifty 50 look worse here than it was."
FROM_START = "Units you had before your statement begins count from its first day, at their value on that day."


class _LeftOut(Exception):
    pass


def _pieces(h: dict, start: tuple[str, Decimal] | None) -> tuple[list[dict], list[tuple[str, Decimal]], bool]:
    """(each part of the money with its buy and sale, payouts to the bank, were there units from before `start`)."""
    lots, done, paid, older = [], [], [], False
    for e in h["entries"]:
        units, amount, day = e["units"], abs(e["amount"] or ZERO), e["date"]
        if units > 0:
            if not day:
                if not start:
                    raise _LeftOut("The buy date is not known. A detailed statement has it")
                day, amount, older = start[0], units * start[1], True
            elif e["kind"] in FREE:
                amount = ZERO
            elif not amount:
                raise _LeftOut("What was paid for some units is not known")
            lots.append({"bought": day, "units": units, "cost": amount})
        elif units < 0:
            bounced, left = e["kind"] == "reversal", -units
            if not amount and not bounced:
                raise _LeftOut("What some units were sold for is not known")
            while left > 0 and lots:
                lot = lots[-1 if bounced else 0]  # a payment that bounced takes back the newest units
                part = min(left, lot["units"])
                cost = lot["cost"] * part / lot["units"]
                if not bounced:
                    done.append({"bought": lot["bought"], "sold": day, "cost": cost, "worth": amount * part / -units})
                lot["units"] -= part
                lot["cost"] -= cost
                left -= part
                if not lot["units"]:
                    lots.remove(lot)
            if left > CLOSE:
                raise _LeftOut("More units were sold than the statement shows")
        elif e["kind"] == "dividend_payout" and amount:
            paid.append((day, amount))
    if abs(sum((lot["units"] for lot in lots), ZERO) - h["units"]) > CLOSE:
        raise _LeftOut("The units in the statement do not add up")
    return done + [{**lot, "sold": None} for lot in lots], paid, older


def against_nifty() -> dict:
    """Totals in rupees, then each fund. A fund with anything missing is left out whole, with the reason."""
    left_out, ready, older = [], [], False
    for h in funds.holdings():
        fund = funds.find(h["isin"], h["code"])
        name = fund["name"] if fund else h["name"]
        try:
            if fund and fund["kind"] == "ETF":
                raise _LeftOut(wealth.ETF_REASON)
            pieces, paid, some_older = _pieces(h, funds.start_price(h, fund))
            nav, day = (Decimal(fund["nav"]), fund["date"]) if fund else (h["nav"], h["nav_date"])
            if h["units"] and not nav:
                raise _LeftOut("No price yet")
        except _LeftOut as e:
            left_out.append({"name": name, "reason": str(e)})
            continue
        if pieces:
            older |= some_older
            ready.append({"key": fund["code"] if fund else name, "name": name, "kind": fund["kind"] if fund else "",
                          "held": h["units"] > 0, "nav": nav, "day": day, "pieces": pieces, "paid": paid})
    result = {"currency": "INR", "funds": [], "left_out": left_out, "notes": NOTES, "with_dividends": False,
              "until": None}
    if not ready:
        return result
    first = min(p["bought"] for f in ready for p in f["pieces"])
    market.history_since(first, False)
    index, with_dividends = returns.nifty(first)
    # Everything is compared up to the newest fund price: today's index has moved on, and the funds have not yet.
    until = max([f["day"] for f in ready if f["held"]]
                or [p["sold"] for f in ready for p in f["pieces"] if p["sold"]])
    until = max(until, *(p["bought"] for f in ready for p in f["pieces"]))
    today, total, sums, about = date.fromisoformat(until), returns._Sum(), defaultdict(returns._Sum), {}
    for f in ready:
        priced = []
        for p in f["pieces"]:
            begin, end = index.on(p["bought"]), index.on(p["sold"] or until)
            if begin and end:
                priced.append({**p, "worth": p["worth"] if p["sold"] else p["units"] * f["nav"],
                               "index_worth": p["cost"] * end / begin})
        if len(priced) < len(f["pieces"]):
            left_out.append({"name": f["name"], "reason": "No Nifty 50 price for the day of an instalment"})
            continue
        known = about.setdefault(f["key"], {"name": f["name"], "kind": f["kind"], "held": False})
        known["held"] |= f["held"]
        for one in (sums[f["key"]], total):
            for p in priced:
                one.add(p, today)
            for day, amount in f["paid"]:
                one.pay(day, amount)
    if not sums:
        return result
    rows = [{**about[key], **one.result(today)} for key, one in sums.items()]
    return {**result, "funds": sorted(rows, key=lambda r: -r["ahead_by"]), "until": until,
            "with_dividends": with_dividends,
            "notes": [*([] if with_dividends else [PLAIN_INDEX]), *([FROM_START] if older else []), *NOTES],
            **total.result(today)}
