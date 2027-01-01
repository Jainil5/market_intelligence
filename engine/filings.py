"""Results companies filed themselves, and one list of quarters made from them and from Yahoo.

Yahoo has more history but is days late, and lacks a quarter for many Indian companies. A missing quarter is worked out
as the year less the other three. A filing is only put next to Yahoo's numbers after both agree on an earlier period.
"""

from datetime import date, timedelta

from engine import database
from sources import news, nse_results
from sources.base import SourceError

AGREE = .005  # Yahoo leaves small items out of some companies' revenue, which would show as growth
FIELDS = {"quarter_revenue": "revenue", "quarter_profit": "profit"}
YEARLY = {"quarter_revenue": "revenue", "quarter_profit": "net_income"}


def refresh() -> list[str]:
    """Save new results of the companies that are followed. Returns one line if NSE could not be read."""
    try:
        listed = nse_results.feed()
    except SourceError as e:
        return [f"Results: {e}"]
    known = {r["symbol"]: r["name"] for r in database.rows(
        "SELECT symbol, name FROM tracked WHERE market = 'IN' AND sector != 'Index'")}
    names = {news.company_key(name): symbol for symbol, name in known.items()}
    have = {r["url"] for r in database.rows("SELECT url FROM filed_results")}
    failures = []
    for f in reversed(listed):  # the oldest first, so that a correction comes last
        if f.url in have or news.company_key(f.company) not in names:
            continue
        try:
            r = nse_results.read(f.url)
        except SourceError as e:
            failures.append(f"Results of {f.company}: {e}")
            continue
        if r and r.symbol in known:
            save(r, f)
    return failures


def save(r: nse_results.Result, f: nse_results.Filed) -> None:
    with database.connect() as db:
        # A correction replaces the numbers, but the results came out on the first day.
        db.execute("""INSERT INTO filed_results VALUES (?,?,?,?,?,?,?,?,?,?)
                      ON CONFLICT (symbol, period_end, consolidated) DO UPDATE SET
                      revenue=excluded.revenue, profit=excluded.profit, one_time=excluded.one_time,
                      before_revenue=excluded.before_revenue, before_profit=excluded.before_profit, url=excluded.url""",
                   (r.symbol, r.end, r.consolidated, r.revenue, r.profit, r.one_time, r.before_revenue,
                    r.before_profit, f.at, f.url))


def filed(symbol: str) -> list[dict]:
    """Its saved filings, oldest first: one for each quarter, for the whole group if there is one."""
    found = {}
    for r in database.rows("SELECT * FROM filed_results WHERE symbol = ? ORDER BY period_end, consolidated", (symbol,)):
        first = found.get(r["period_end"], r)["filed_at"]
        found[r["period_end"]] = {**r, "filed_at": min(r["filed_at"], first)}
    return list(found.values())


def _quarters(end: str) -> list[str]:
    """The four quarter ends of the year that ends on `end`, newest first."""
    d, found = date.fromisoformat(end), []
    for _ in range(4):
        found.append(d.isoformat())
        first = d.replace(day=1)
        for _ in range(2):
            first = (first - timedelta(days=1)).replace(day=1)
        d = first - timedelta(days=1)
    return found


def _work_out(quarters: dict[str, float], years: dict[str, float]) -> dict[str, float]:
    """The one quarter that is missing from a year."""
    found = {}
    for end, whole in years.items():
        ends = _quarters(end)
        lost = [e for e in ends if e not in quarters]
        if len(lost) != 1:
            continue
        others = [quarters[e] for e in ends if e in quarters]
        value = whole - sum(others)
        # If the year and the quarters were not counted in the same way, the rest makes no sense.
        size = max(abs(v) for v in others)
        if abs(value) <= 3 * size and (min(others) <= 0 or value > 0):
            found[lost[0]] = value
    return found


def _same_basis(filings: list[dict], kind: str, quarters: dict[str, float]) -> bool:
    """True if a filing and Yahoo give the same number for an earlier time, so that the two can be compared."""
    for f in reversed(filings):
        pairs = [(f[kind], quarters.get(f["period_end"]))]
        year = [e for e in _quarters(f["period_end"])[1:] if _business_year(e) == _business_year(f["period_end"])]
        if f[f"before_{kind}"] is not None and year and all(e in quarters for e in year):
            pairs.append((f[f"before_{kind}"], sum(quarters[e] for e in year)))
        for ours, theirs in pairs:
            if ours is not None and theirs:
                return abs(ours / theirs - 1) <= AGREE  # the newest time both have decides
    return False


def _business_year(end: str) -> int:
    """Indian companies' years begin in April."""
    return int(end[:4]) - (end[5:7] <= "03")


def quarters(symbol: str, facts: dict[str, list[tuple[str, float]]]) -> tuple[dict, set[str], dict | None]:
    """(the quarters with the gaps filled, the ends that were worked out, a newer filing that cannot be compared)."""
    filings, filled, worked_out, alone = filed(symbol), {}, set(), None
    for field, kind in FIELDS.items():
        have = dict(facts.get(field, []))
        extra = _work_out(have, dict(facts.get(YEARLY[field], [])))
        worked_out |= extra.keys()
        have |= extra
        if new := [f for f in filings if f["period_end"] not in have and f[kind] is not None]:
            if _same_basis(filings, kind, have):
                have |= {f["period_end"]: f[kind] for f in new}
            elif new[-1]["period_end"] > max(have, default=""):
                alone = new[-1]
        if have:
            filled[field] = sorted(have.items())
    return filled, worked_out, alone
