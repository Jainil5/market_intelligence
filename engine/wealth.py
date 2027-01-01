"""Everything the user owns in one total: shares and crypto from the portfolio, and mutual funds.

The two are kept apart below this. Comparisons with the Nifty 50, the check-up and the reviews are about trades in
shares; funds have one price a day, published at night.
"""

from collections import Counter
from decimal import Decimal

from engine import funds, leaks, portfolio
from engine.portfolio import ZERO

OLD_DAYS = 10  # a fund price older than this, next to the newest one, is pointed out
ETF_REASON = "It trades like a share, so it belongs with your shares. Add it there if it is missing"


def mutual_funds() -> dict | None:
    """The user's funds with value, cost and change. None when there are none.

    A fund without a price is not in the value. One without a buy price is in the value, but not in the profit.
    """
    held = [h for h in funds.holdings() if h["units"] > 0]
    if not held:
        return None
    rows, missing, before = [], [], funds.day_before()
    for h in held:
        fund = funds.find(h["isin"], h["code"])
        name, nav = (fund["name"], Decimal(fund["nav"])) if fund else (h["name"], h["nav"])
        if fund and fund["kind"] == "ETF":
            missing.append({"name": name, "reason": ETF_REASON})
            continue
        if not nav:
            missing.append({"name": name, "reason": "No price yet"})
            continue
        lots, _, _ = leaks._lots(h, None)
        known = lots and all(paid is not None for _, _, paid in lots)
        value, day = h["units"] * nav, fund["date"] if fund else h["nav_date"]
        cost = sum((paid for _, _, paid in lots), ZERO) if known else None
        old = before.get(fund["code"]) if fund else None
        # Units bought on the newest day have not moved yet.
        moved = h["units"] - sum((units for bought, units, _ in lots if bought and bought >= day), ZERO)
        rows.append({
            "id": h["id"], "name": name, "kind": fund["kind"] if fund else "", "units": h["units"], "nav": nav,
            "nav_date": day, "value": value, "cost": cost, "paper_profit": value - cost if known else None,
            "paper_profit_pct": (value - cost) / cost * 100 if cost else None,
            "change": moved * (nav - old["nav"]) if old and old["day"] < day else None,
            "change_pct": (nav / old["nav"] - 1) * 100 if old and old["day"] < day else None})
    rows.sort(key=lambda r: -r["value"])
    total = lambda key: sum((r[key] for r in rows if r[key] is not None), ZERO)  # noqa: E731
    days = Counter(r["nav_date"] for r in rows if r["change"] is not None)
    cost = total("cost")
    return {
        "value": total("value"), "cost": cost, "paper_profit": total("paper_profit"),
        "paper_profit_pct": total("paper_profit") / cost * 100 if cost else None,
        "change": total("change") if days else None, "change_date": days.most_common(1)[0][0] if days else None,
        "date": max((r["nav_date"] for r in rows), default=""), "funds": rows, "not_in_total": missing,
        "no_cost": [r["name"] for r in rows if r["cost"] is None],
        "no_change": [r["name"] for r in rows if r["change"] is None]}


def build(shares: dict | None = None) -> dict:
    """`shares` is portfolio.summary(), if it is already known."""
    shares = shares or portfolio.summary()
    s, f = shares["total"], mutual_funds()
    if not f:
        return {"currency": "INR", "total": s, "shares": s, "mutual_funds": None}
    both = {k: s[k] + f[k] for k in ("value", "cost", "paper_profit")}
    return {"currency": "INR", "shares": s, "mutual_funds": f, "total": {
        **both, "paper_profit_pct": both["paper_profit"] / both["cost"] * 100 if both["cost"] else None,
        "booked_profit": s["booked_profit"], "today_change": s["today_change"] + (f["change"] or ZERO)}}
