"""What the user's mutual funds cost without being noticed, in rupees. It never says to switch, sell or buy.

The main cost is worked out from prices alone. A fund's direct and regular plans hold the same things, so any
difference in how fast their prices grow is what the regular plan costs more.
"""

import math
import re
import statistics
from bisect import bisect_right
from collections import defaultdict, deque
from datetime import date, timedelta
from decimal import Decimal

from engine import database, funds, sheets, tax, taxwatch
from engine.portfolio import ZERO

FULL_YEAR = 330  # days; a yearly gap is never worked out from less
ODD_GAP = 2.5  # percent a year; two plans of one fund never differ by this much, so the match must be wrong
SMALL = Decimal(5000)
QUIET_DAYS = 730
SIP_DAYS = 45  # an instalment this close to the end of the statement means the SIP is still running
LAGS_BY = 1.0  # percent a year behind the typical fund of its kind, in both periods
PEERS = 8
LOCKED_YEARS = 3
SOURCES = {
    "Fund prices, AMFI": "https://www.amfiindia.com/net-asset-value/nav-download",
    "No exit load on a switch to the direct plan of the same fund":
        "https://www.valueresearchonline.com/stories/224818/"
        "sebi-directs-mutual-funds-to-not-levy-exit-load-on-switching-from-regular-to-direct-plans/",
}
NOTES = [
    "A regular plan pays a distributor or adviser out of the fund. If that person gives you help you use, this is what "
    "the help costs. In a direct plan you choose and follow the funds yourself.",
    "Past costs are worked out from both plans' real prices twice a year. The yearly cost uses today's value and the "
    "newest gap, and changes with both.",
    "Moving to a direct plan counts as a sale for tax. Units bought in the past three years cannot be moved out of an "
    "ELSS fund.",
    "Tax is at the plain rates for equity funds, without surcharge and cess. Other funds are taxed in other ways, so "
    "no amount is given for them.",
]
NOT_CHECKED = [
    "Which shares your funds have in common. Each fund house publishes its list in its own way, so there is no one "
    "official place to read them.",
    "Money lying idle in your bank account. The app cannot see it.",
]
MIXED = {  # kinds whose funds are too different from each other to compare
    "ETF", "Fund of funds", "Fund of funds, overseas", "Sector or theme", "Debt, one sector", "Retirement", "Children",
    "Life cycle", "Fixed Term Plan", "Income", "Growth", ""}
_INDEXES = ("nifty next 50", "nifty 500", "nifty 100", "nifty 50", "sensex", "midcap 150", "smallcap 250",
            "nasdaq 100", "s p 500")


# --- The gap between two plans ---

class Gap:
    """How far a direct plan has pulled ahead of its regular plan, on any day."""

    def __init__(self, regular: dict, direct: dict, old: dict[str, dict[str, float]]):
        points = {day: math.log(navs[direct["code"]] / navs[regular["code"]]) for day, navs in old.items()
                  if direct["code"] in navs and regular["code"] in navs}
        newest = min(regular["date"], direct["date"])
        points[newest] = math.log(float(direct["nav"]) / float(regular["nav"]))
        self.days = sorted(points)
        self.values = [points[d] for d in self.days]
        self.direct = direct
        begin = next((i for i in range(len(self.days) - 1, -1, -1) if self._days(self.days[i], newest) >= FULL_YEAR),
                     None)
        self.since = self.days[begin] if begin is not None else None
        self.yearly = None
        if begin is not None:
            years = self._days(self.since, newest) / 365.25
            pct = (math.exp((self.values[-1] - self.values[begin]) / years) - 1) * 100
            # A jump between two prices means that the two are not the same fund, or were not for part of the time.
            steady = all(-.01 < b - a < .02 for a, b in zip(self.values, self.values[1:], strict=False))
            self.yearly = max(pct, 0.0) if steady and -0.1 <= pct <= ODD_GAP else None

    @staticmethod
    def _days(a: str, b: str) -> int:
        return (date.fromisoformat(b) - date.fromisoformat(a)).days

    def at(self, day: str) -> float:
        if day <= self.days[0]:
            return self.values[0]
        if day >= self.days[-1]:
            return self.values[-1]
        i = bisect_right(self.days, day)
        a, b = self.days[i - 1], self.days[i]
        part = self._days(a, day) / self._days(a, b)
        return self.values[i - 1] + part * (self.values[i] - self.values[i - 1])

    def cost(self, worth: Decimal, start: str, end: str) -> Decimal:
        """How much more `worth` would have been on `end`, had the units been bought in the direct plan on `start`."""
        return worth * Decimal(str(math.exp(self.at(end) - self.at(start)) - 1))


def later(yearly_pct: float, value: Decimal, years: int, growth_pct: float) -> Decimal:
    """What the gap adds up to if it stays the same and the fund grows by `growth_pct` a year. An assumption, not a
    forecast."""
    grown = (1 + growth_pct / 100) ** years
    return value * Decimal(str(grown * ((1 + yearly_pct / 100) ** years - 1)))


# --- Units still held, and what sold ones cost ---

def _lots(h: dict, gap: Gap | None) -> tuple[list[list], Decimal, bool]:
    """(open lots as [day, units, paid], what sold units had cost by then, are there units of unknown age)."""
    lots: deque[list] = deque()
    sold, unknown = ZERO, False
    for e in h["entries"]:
        units = e["units"]
        if units > 0:
            unknown |= not e["date"]
            free = e["kind"] == "bonus"
            lots.append([e["date"], units, ZERO if free else abs(e["amount"]) if e["amount"] else None])
        elif units < 0:
            left = -units
            while left > 0 and lots:
                # A payment that bounced takes back the newest units. A sale takes the oldest.
                lot = lots[-1] if e["kind"] == "reversal" else lots[0]
                part = min(left, lot[1])
                if gap and lot[0] and e["amount"] and e["kind"] != "reversal":
                    sold += gap.cost(abs(e["amount"]) * part / -units, lot[0], e["date"])
                if lot[2] is not None:
                    lot[2] -= lot[2] * part / lot[1]
                lot[1] -= part
                left -= part
                if not lot[1]:
                    lots.remove(lot)
    return list(lots), sold, unknown


def _gains(lots: list[list], nav: Decimal, isin: str, locked: bool, today: date) -> dict:
    """Gains on paper by kind, for a fund taxed like shares. `unknown` is True when a cost is missing."""
    found = {"short": ZERO, "long": ZERO, "locked_units": ZERO, "unknown": False}
    now, free_since = today.isoformat(), (today - timedelta(days=LOCKED_YEARS * 365 + 1)).isoformat()
    for day, units, paid in lots:
        if not day or paid is None:
            found["unknown"] = True
            continue
        if locked and day > free_since:
            found["locked_units"] += units
            continue
        worth = units * nav
        long = tax.is_long(day, now)
        if long and day <= tax.GRANDFATHERED and (then := funds.nav_2018(isin)):
            paid = max(paid, min(then * units, worth))
        found["long" if long else "short"] += worth - paid
    return found


# --- Other things worth knowing ---

def _sips(h: dict, until: str) -> dict | None:
    """The last instalment, if there was a SIP in the last year of the statement."""
    paid = []
    for e in h["entries"]:
        if e["kind"] == "purchase_sip" and e["amount"]:
            paid.append(e)
        elif e["kind"] == "reversal" and e["units"] < 0 and paid and paid[-1]["units"] == -e["units"]:
            paid.pop()
    if not paid or not until:
        return None
    ago = (date.fromisoformat(until) - date.fromisoformat(paid[-1]["date"])).days
    if ago > 365:
        return None
    return {"amount": paid[-1]["amount"], "last": paid[-1]["date"], "running": ago <= SIP_DAYS, "times": len(paid)}


def _index_of(name: str) -> str | None:
    words = " ".join(re.findall(r"[a-z0-9]+", name.lower())).replace("nifty50", "nifty 50")
    if re.search(r"equal weight|momentum|quality|value|low vol|alpha", words):
        return None
    return next((i for i in _INDEXES if re.search(rf"\b{i}\b", words)), None)


def _same_kind(mine: list[dict]) -> list[dict]:
    """Groups of two or more funds that are meant to do the same job."""
    groups: dict[str, dict[tuple, dict]] = defaultdict(dict)
    for h in mine:
        kind = h["kind"]
        if kind == "Index":
            index = _index_of(h["name"])
            kind = f"Index funds on the {index.title()}" if index else ""
        elif kind in MIXED or kind in ("Liquid", "Overnight"):
            kind = ""  # these can differ a lot, or are used to park money
        if kind:
            one = groups[kind].setdefault(h["pair"], {"name": h["name"], "value": ZERO})
            one["value"] += h["value"]
    return sorted(({"kind": kind, "funds": sorted(g.values(), key=lambda f: -f["value"]),
                    "value": sum((f["value"] for f in g.values()), ZERO)}
                   for kind, g in groups.items() if len(g) > 1), key=lambda g: -g["value"])


def _behind(mine: list[dict], everyone: list[dict], old: dict[str, dict[str, float]]) -> list[dict]:
    """Funds that grew less than the typical fund of their kind over both three and five years, same plan."""
    today, periods = max((f["date"] for f in everyone), default=""), {}
    for years in (3, 5):
        near = [d for d in old if abs(Gap._days(d, today) / 365.25 - years) <= .3] if today else []
        if near:
            periods[years] = min(near, key=lambda d: abs(Gap._days(d, today) / 365.25 - years))
    if len(periods) < 2:
        return []
    recent = (date.fromisoformat(today) - timedelta(days=10)).isoformat()

    def grew(fund: dict, day: str) -> float | None:
        start = old[day].get(fund["code"])
        years = Gap._days(day, fund["date"]) / 365.25
        return ((float(fund["nav"]) / start) ** (1 / years) - 1) * 100 if start and fund["date"] >= recent else None

    by_code, found, seen = {f["code"]: f for f in everyone}, [], set()
    for h in mine:
        direct = h["plan"] == "direct"
        code = h["pair"][1 if direct else 0]
        if not code or code in seen or h["kind"] in MIXED or h["kind"] == "Index":
            continue
        seen.add(code)
        peers = [f for f in everyone if f["kind"] == h["kind"] and f["code"] == f["direct" if direct else
                                                                                       "regular"]]
        lines = []
        for years, day in periods.items():
            own = grew(by_code[code], day)
            others = [g for f in peers if (g := grew(f, day)) is not None]
            if own is None or len(others) < PEERS:
                break
            lines.append({"years": years, "since": day, "own": own, "typical": statistics.median(others),
                          "funds": len(others)})
        if len(lines) == 2 and all(x["own"] <= x["typical"] - LAGS_BY for x in lines):
            found.append({"name": h["name"], "kind": h["kind"], "value": h["value"],
                          "periods": lines})
    return found


# --- The whole report ---

def build(today: date | None = None) -> dict | None:
    """None when the user has not added any funds."""
    owned = funds.holdings()
    if not owned:
        return None
    today, statement = today or date.today(), funds.statement()
    until = statement["to"] if statement else ""
    everyone = database.rows("SELECT * FROM funds")
    by_code = {f["code"]: f for f in everyone}
    old: dict[str, dict[str, float]] = defaultdict(dict)
    for r in database.rows("SELECT * FROM fund_navs"):
        old[r["day"]][r["code"]] = float(r["nav"])

    mine, sold_cost, before = [], ZERO, False
    charges: dict[str, Decimal] = defaultdict(lambda: ZERO)
    year_ago = (date.fromisoformat(until) - timedelta(days=365)).isoformat() if until else "9999"
    for h in owned:
        fund = funds.find(h["isin"], h["code"])
        regular, direct = (by_code.get(fund[k] or "") for k in ("regular", "direct")) if fund else (None, None)
        in_direct = fund["plan"] == "direct" if fund else funds.is_direct(h["name"])
        gap = Gap(regular, direct, old) if regular and direct and not in_direct else None
        if gap and gap.yearly is None:
            gap = None
        lots, sold, unknown = _lots(h, gap)
        sold_cost += sold
        before |= unknown and not in_direct
        for e in h["entries"]:
            if e["date"] > year_ago and e["amount"] and e["kind"] in ("stt_tax", "stamp_duty_tax", "tds_tax",
                                                                      "dividend_payout"):
                charges[e["kind"]] += abs(e["amount"])
        if h["units"] <= 0:
            continue
        # A fund AMFI no longer lists has stopped. Its last price in the statement is all there is.
        nav = Decimal(fund["nav"]) if fund else h["nav"]
        kind = fund["kind"] if fund else ""
        one = {
            "id": h["id"], "name": fund["name"] if fund else h["name"], "folio": h["folio"], "source": h["source"],
            "kind": kind, "units": h["units"], "nav": nav, "nav_date": fund["date"] if fund else h["nav_date"],
            "value": h["units"] * nav if nav else ZERO, "sip": _sips(h, until),
            "pair": (fund["regular"], fund["direct"]) if fund else (h["name"], h["name"]),
            "last": max((e["date"] for e in h["entries"]), default=""), "yearly_pct": None, "yearly": None,
            "so_far": None, "direct_name": None, "gains": None, "older_units": unknown}
        if one["pair"] == (None, None):
            one["pair"] = (fund["code"], fund["code"])
        if kind == "ETF":
            one["plan"] = "exchange"
        elif in_direct:
            one["plan"] = "direct"
        elif not gap:
            one["plan"] = "unknown"
        else:
            one["plan"] = "regular"
            one["yearly_pct"], one["direct_name"], one["since"] = gap.yearly, direct["name"], gap.since
            one["yearly"] = one["value"] * Decimal(str(gap.yearly)) / 100
            one["so_far"] = sum((gap.cost(units * nav, day, gap.days[-1]) for day, units, _ in lots if day), ZERO)
            if funds.taxed_like_shares(h["isin"] or fund["isin"], kind):
                one["gains"] = _gains(lots, nav, h["isin"] or fund["isin"], kind == "ELSS", today)
        mine.append(one)
    mine.sort(key=lambda h: (-(h["yearly"] or ZERO), -h["value"]))
    regular = [h for h in mine if h["plan"] == "regular"]
    return {
        "currency": "INR", "statement": statement, "holdings": mine,
        "value": sum((h["value"] for h in mine), ZERO), "regular_value": sum((h["value"] for h in regular), ZERO),
        "yearly": sum((h["yearly"] for h in regular), ZERO),
        "so_far": sum((h["so_far"] for h in regular), ZERO) + sold_cost, "on_sold": sold_cost,
        "older_units": before, "moving": _moving(regular, today), "same_kind": _same_kind(mine),
        "behind": _behind(mine, everyone, old),
        "small": [h for h in mine if h["value"] < SMALL and h["last"] and until and
                  Gap._days(h["last"], until) >= QUIET_DAYS],
        "sips": [{**h["sip"], "name": h["name"], "plan": h["plan"]} for h in mine if h["sip"]],
        "charges": {k: charges[k] for k in ("stamp_duty_tax", "stt_tax", "tds_tax", "dividend_payout")},
        "prices_from": max((h["nav_date"] for h in mine), default=""), "has_prices": bool(everyone),
        "notes": NOTES, "not_checked": NOT_CHECKED, "sources": SOURCES}


def _moving(regular: list[dict], today: date) -> dict | None:
    """What tax a move to the direct plans would bring, and how long the saved cost takes to make up for it."""
    counted = [h for h in regular if h["gains"] and not h["gains"]["unknown"]]
    if not counted:
        return {"funds": 0, "left_out": [h["name"] for h in regular]} if regular else None
    short, long = (sum((h["gains"][k] for h in counted), ZERO) for k in ("short", "long"))
    shares = taxwatch.build(today)
    sales = {"short": shares["short_so_far"], "long": shares["long_so_far"]}
    due = lambda s, g: taxwatch._tax(s, g, shares["limit"], today.isoformat())  # noqa: E731
    more = max(due(sales["short"] + short, sales["long"] + long) - due(sales["short"], sales["long"]), ZERO)
    yearly = sum((h["yearly"] for h in counted), ZERO)
    return {"funds": len(counted), "short": short, "long": long, "tax": more, "limit_left": shares["limit_left"],
            "yearly": yearly, "months": math.ceil(more / yearly * 12) if yearly > 0 else None,
            "locked": [h["name"] for h in counted if h["gains"]["locked_units"]],
            "left_out": [h["name"] for h in regular if h not in counted]}


PLANS = {"regular": "Regular", "direct": "Direct", "exchange": "Traded like a share", "unknown": "Not compared"}


def excel(found: dict) -> bytes:
    """The whole report as an Excel file."""
    lines = [["Money leaks in your mutual funds"], ["Made on", date.today().isoformat()],
             ["Fund prices from", found["prices_from"]], [],
             ["Extra cost of regular plans, a year", found["yearly"]], ["Extra cost so far", found["so_far"]],
             ["Value of all funds", found["value"]], ["Of that in regular plans", found["regular_value"]], []]
    if (m := found["moving"]) and m["funds"]:
        lines += [["Tax if the regular plans were moved today", m["tax"]],
                  ["Months until the saved cost makes up for that tax", m["months"]], []]
    for g in found["same_kind"]:
        lines.append([f"Same kind: {g['kind']}", g["value"], ", ".join(f["name"] for f in g["funds"])])
    lines += [[], *[[n] for n in found["notes"]], *[["Not checked: " + n] for n in found["not_checked"]],
              ["This explains costs. It is not advice to buy, sell or switch."]]
    return sheets.book({
        "Summary": (lines, [52, 16, 60]),
        "Funds": ([["Fund", "Folio", "Plan", "Kind", "Units", "Value, ₹", "Extra cost, % a year", "Extra a year, ₹",
                    "Extra so far, ₹"],
                   *[[h["name"], h["folio"], PLANS[h["plan"]], h["kind"], float(h["units"]), h["value"],
                      None if h["yearly_pct"] is None else round(h["yearly_pct"], 2), h["yearly"], h["so_far"]]
                     for h in found["holdings"]]], [62, 12, 14, 44, 12, 14, 18, 16, 16])}, plain=("Summary",))
