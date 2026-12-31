"""The portfolio check-up: how the user's money is spread, what moves together, and what bad markets would have done.

It describes and never says what to do about it. These are estimates from past prices, so they use ordinary numbers;
amounts of money come from the portfolio and are only multiplied here.
"""

import json
from decimal import Decimal, InvalidOperation

import pandas as pd

from engine import database, funds, market, notify, portfolio
from engine.text import money

FALLS = 3  # how many of the Nifty 50's worst falls to show
WEEKS = 104  # weekly moves are measured over two years
FEWEST = 40  # weeks of prices a holding needs before its moves are compared
ALIKE = 0.6  # correlation from which two holdings are listed as moving together
LIMIT, TOLD = "largest_share", "largest_share_told"
NOTES = [
    "Weekly moves are from the past two years, for what you own now. They can change, and most stocks move together "
    "more when markets fall hard.",
    "The falls show what today's holdings would have done over the same days. The next fall can be worse.",
]


def _held(summary: dict) -> list[dict]:
    return sorted((h for h in summary["holdings"] if h["value_inr"]), key=lambda h: -h["value_inr"])


def _prices(held: list[dict]) -> tuple[pd.DataFrame, pd.Series, bool]:
    """Closing prices in rupees on each day of the Nifty 50, the index itself, and whether dollar moves are in them."""
    dollars = any(h["currency"] == "USD" for h in held)
    since = market.days_ago(market.HISTORY_DAYS)
    market.history_since(since, dollars)
    symbols = ["NIFTY50", *(h["symbol"] for h in held)]
    marks = ",".join("?" * len(symbols))
    rows = database.rows(f"SELECT symbol, date, close FROM candles WHERE symbol IN ({marks}) AND date >= ?",
                         (*symbols, since))
    if not any(r["symbol"] == "NIFTY50" for r in rows):
        return pd.DataFrame(), pd.Series(dtype=float), False
    closes = pd.DataFrame(rows).pivot(index="date", columns="symbol", values="close").sort_index()
    days = closes["NIFTY50"].dropna().index
    closes = closes.ffill(limit=10).loc[days].reindex(columns=dict.fromkeys(symbols))
    with_rate = False
    if dollars:
        rate = pd.Series({r["date"]: float(r["rate"]) for r in
                          database.rows("SELECT date, rate FROM fx_rates WHERE pair = 'USDINR'")}).sort_index()
        rate = rate.reindex(rate.index.union(days)).ffill().loc[days]
        if with_rate := bool(rate.notna().all()):
            for h in held:
                if h["currency"] == "USD":
                    closes[h["symbol"]] *= rate
    return closes.drop(columns="NIFTY50"), closes["NIFTY50"], with_rate


def _falls(line: pd.Series, count: int) -> list[tuple[str, str]]:
    """(highest day, lowest day) of the deepest falls. One fall lasts until the old high is reached again."""
    spells = (line >= line.cummax()).cumsum()  # a new number at every new high
    deepest = (line / line.cummax()).groupby(spells).agg(["min", "idxmin"]).sort_values("min")
    first = line.groupby(spells).apply(lambda part: part.index[0])
    return [(first[n], row["idxmin"]) for n, row in deepest.head(count).iterrows() if row["min"] < 0.95]


def _shares(held: list[dict], summary: dict) -> dict:
    total = summary["total"]["value"]
    share = lambda h: h["value_inr"] / total * 100  # noqa: E731
    return {
        "total": total,
        "holdings": [{"symbol": h["symbol"], "name": h["name"], "sector": h["sector"], "value": h["value_inr"],
                      "share_pct": share(h)} for h in held],
        "sectors": summary["split_pct"]["sector"], "top_three_pct": sum((share(h) for h in held[:3]), Decimal(0))}


def build() -> dict:
    """Everything on the Check-up tab. Parts that cannot be worked out are None, with the reason in `notes`."""
    summary = portfolio.summary()
    held, notes = _held(summary), []
    result = {"currency": "INR", "limit_pct": limit(), "holdings": [], "swing": None, "alike": None, "falls": [],
              "worst": None, "not_counted": summary["not_in_total"], "notes": notes}
    if not held:
        return result
    result |= _shares(held, summary)
    closes, nifty, with_rate = _prices(held)
    if len(nifty) < 5 * FEWEST:
        notes.append("Download the Nifty 50's prices to see how your holdings move and what bad markets would have "
                     "done.")
        return result
    if any(h["currency"] == "USD" for h in held):
        notes.append("Moves of the dollar against the rupee are counted." if with_rate else
                     "Moves of the dollar against the rupee are not counted.")
    value = pd.Series({h["symbol"]: float(h["value_inr"]) for h in held})
    names = {h["symbol"]: h["name"] for h in held}
    result |= _moves(closes, value, names, notes)
    result |= _bad_markets(closes, nifty, value, names)
    notes += NOTES
    return result


def _moves(closes: pd.DataFrame, value: pd.Series, names: dict[str, str], notes: list[str]) -> dict:
    """How much the portfolio swings in a week, which holdings cause it, and which move together."""
    weekly = closes.set_index(pd.to_datetime(closes.index)).resample("W-FRI").last().pct_change(fill_method=None)
    weekly = weekly.iloc[1:-1].tail(WEEKS)  # the newest week may not be over
    known = [s for s in value.index if weekly[s].count() >= FEWEST]
    if left := [names[s] for s in value.index if s not in known]:
        notes.append(f"Too little price history to measure the weekly moves of {', '.join(left)}, so they are not in "
                     "that part.")
    weekly = weekly[known].dropna()
    if not known or len(weekly) < FEWEST:
        return {}
    amounts = weekly * value[known]  # rupees gained or lost by each holding in each week
    total = amounts.sum(axis=1)
    if not total.var():
        return {}
    cause = amounts.apply(lambda one: one.cov(total)) / total.var() * 100
    whole, usual = value[known].sum(), total.abs().median()
    swing = {"usual_week": float(usual), "usual_week_pct": float(usual / whole * 100),
             "worst_week": float(total.min()), "worst_week_pct": float(total.min() / whole * 100),
             "weeks": len(weekly), "caused_pct": {s: float(cause[s]) for s in known}}
    if len(known) < 2:
        return {"swing": swing}
    match = weekly.corr()
    pairs = sorted(((float(match.loc[a, b]), a, b) for i, a in enumerate(known) for b in known[i + 1:]), reverse=True)
    # If nothing moved together this would be the number of equal holdings; if all moved as one it would be 1.
    unlike = float((amounts.std().sum() / total.std()) ** 2)
    return {"swing": swing, "alike": {
        "holdings": len(known), "like_separate": min(unlike, len(known)),
        "pairs": [{"a": a, "b": b, "a_name": names[a], "b_name": names[b], "match": round(m, 2)}
                  for m, a, b in pairs if m >= ALIKE][:8]}}


def _bad_markets(closes: pd.DataFrame, nifty: pd.Series, value: pd.Series, names: dict[str, str]) -> dict:
    """What today's holdings would have done in the Nifty 50's worst falls, and in their own worst fall."""
    filled, first = closes.copy(), {}
    for s in value.index:
        first[s] = closes[s].first_valid_index()
        if first[s] is None:
            filled[s] = nifty
        elif first[s] > nifty.index[0]:  # not listed yet, or no prices: move it with the index
            early = nifty.index < first[s]
            filled.loc[early, s] = nifty[early] / nifty[first[s]] * closes.loc[first[s], s]
    filled = filled.ffill()

    def fall(start: str, end: str) -> dict:
        change = filled.loc[end] / filled.loc[start] - 1
        lost = change[value.index] * value
        by = lost.sort_values()
        return {"from": start, "to": end, "nifty_pct": float((nifty[end] / nifty[start] - 1) * 100),
                "pct": float(lost.sum() / value.sum() * 100), "amount": float(lost.sum()),
                "hardest": [{"symbol": s, "name": names[s], "pct": float(change[s] * 100), "amount": float(by[s])}
                            for s in by.index[:3] if by[s] < 0],
                "assumed": [names[s] for s in value.index if first[s] is None or first[s] > start]}
    # The same split of money every day, so that a stock that grew a lot does not count for little in the early years.
    together = (1 + (filled.pct_change().fillna(0)[value.index] * (value / value.sum())).sum(axis=1)).cumprod()
    own = _falls(together, 1)
    return {"falls": [fall(*days) for days in _falls(nifty, FALLS)], "worst": fall(*own[0]) if own else None,
            "tested_since": nifty.index[0]}


# --- A message when one stock grows past a share the user chose ---

def _setting(key: str) -> str | None:
    found = database.rows("SELECT value FROM settings WHERE key = ?", (key,))
    return found[0]["value"] if found else None


def limit() -> Decimal | None:
    saved = _setting(LIMIT)
    return Decimal(saved) if saved else None


def set_limit(share) -> Decimal | None:
    """Percent of the portfolio, or None to turn the message off."""
    if share is not None:
        try:
            share = Decimal(str(share).strip())
        except InvalidOperation as e:
            raise ValueError(f"Not a number: {share!r}") from e
        if not share.is_finite() or not 1 <= share <= 99:
            raise ValueError("Choose a share from 1 to 99 percent")
    with database.connect() as db:
        db.execute("DELETE FROM settings WHERE key IN (?,?)", (LIMIT, TOLD))
        if share is not None:
            db.execute("INSERT INTO settings VALUES (?,?)", (LIMIT, str(share)))
    return share


def watch() -> int:
    """Queue a message for each stock that is now above the limit. It is told once, until it is a point below again."""
    line = limit()
    if line is None:
        return 0
    summary = portfolio.summary()
    # Index funds are left out: they hold many stocks. A gap in the prices would make every other share look bigger.
    priced = {h["symbol"] for h in _held(summary)}
    if any(h["quantity"] and h["symbol"] not in priced for h in summary["holdings"]):
        return 0
    now = {h["symbol"]: (h, h["value_inr"] / summary["total"]["value"] * 100)
           for h in _held(summary) if h["sector"] != "Index"}
    told = set(json.loads(_setting(TOLD) or "[]"))
    new = [s for s, (_, share) in now.items() if share > line and s not in told]
    keep = {s for s in told if s in now and now[s][1] > line - 1}
    if not new and keep == told:
        return 0
    with database.connect() as db:
        for s in new:
            h, share = now[s]
            notify.queue(db, "alert", f"{h['name']} is now {share:.1f}% of your {funds.shares_or_money()}",
                         f"You asked to be told above {line.normalize():f}%. It is worth "
                         f"{money(h['value_inr'], 'INR', 0)} of {money(summary['total']['value'], 'INR', 0)}.")
        db.execute("INSERT OR REPLACE INTO settings VALUES (?,?)", (TOLD, json.dumps(sorted(keep | set(new)))))
    return len(new)
