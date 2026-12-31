"""Made-up prices, news and holdings, so every screen works offline. Nothing here is real market data."""

import zlib
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pandas as pd

from engine import config, database, funds, market, portfolio

START = date(2023, 1, 2)
PRICES = {  # rough starting price, daily volatility
    "BTC": (30000, .028), "ETH": (2000, .035), "NIFTY50": (18000, .006), "SP500": (4000, .007),
    "RELIANCE": (2400, .015), "TCS": (3300, .013), "HDFCBANK": (1600, .013), "INFY": (1500, .016),
    "ITC": (400, .012), "SBIN": (600, .017), "TITAN": (2600, .016), "SUNPHARMA": (1000, .014),
    "TATASTEEL": (120, .021), "MARUTI": (9000, .014), "LT": (2200, .015), "BHARTIARTL": (800, .014),
    "AAPL": (150, .015), "MSFT": (280, .015), "NVDA": (300, .030), "AMZN": (110, .020),
    "GOOGL": (100, .018), "TSLA": (200, .035), "JPM": (140, .014), "KO": (60, .009),
}
HOLDINGS = [
    ("RELIANCE", "buy", 10, 300, "Largest company in the index"), ("RELIANCE", "buy", 10, 120, ""),
    ("TCS", "buy", 8, 400, "Steady dividends"), ("TCS", "sell", 3, 60, ""),
    ("HDFCBANK", "buy", 25, 250, ""), ("AAPL", "buy", 6, 200, "I use their products"),
    ("BTC", "buy", "0.05", 350, "Small bet on crypto"),
]


def path(symbol: str, through: date) -> pd.DataFrame:
    """A random walk from START. The same seed always gives the same prices, so a later `through` only adds days."""
    info = database.instrument(symbol)
    start_price, vol = PRICES[symbol]
    days = pd.date_range(START, through, freq="D" if info["market"] == "CRYPTO" else "B")
    shared = np.random.default_rng(zlib.crc32(info["market"].encode())).standard_normal(len(days))
    own = np.random.default_rng(zlib.crc32(symbol.encode())).standard_normal((len(days), 4))
    is_index = info["sector"] == "Index"
    move = vol * (shared if is_index else .5 * shared + .866 * own[:, 0]) + .0003
    close = start_price * np.exp(np.cumsum(move))
    open_ = np.r_[start_price, close[:-1]] * np.exp(vol * .2 * own[:, 1])
    return pd.DataFrame({
        "date": days.strftime("%Y-%m-%d"), "open": open_, "close": close,
        "high": np.maximum(open_, close) * (1 + vol * .4 * np.abs(own[:, 2])),
        "low": np.minimum(open_, close) * (1 - vol * .4 * np.abs(own[:, 3])),
        "volume": 0.0 if is_index else 1e6 * np.exp(.25 * own[:, 1] + .3 * np.abs(move) / vol),
    }).round({"open": 2, "high": 2, "low": 2, "close": 2, "volume": 0})


def load(through: date | None = None) -> None:
    """Fill or extend the demo database. Safe to run again."""
    if not config.is_demo():
        raise RuntimeError("Demo data can only be loaded in demo mode")
    through = through or datetime.now(UTC).date() - timedelta(days=1)
    for symbol in PRICES:
        market.save_candles(symbol, path(symbol, through), "demo")
    fund = path("NIFTY50", through)
    grown = .01 * 1.000045 ** np.arange(len(fund))  # an index fund keeps its dividends
    for column in ("open", "high", "low", "close"):
        fund[column] = (fund[column] * grown).round(4)
    market.save_candles("NIFTYBEES", fund, "demo")
    for symbol in PRICES:
        paid = {"RELIANCE": 12.0, "TCS": 45.0, "HDFCBANK": 20.0, "ITC": 14.0, "AAPL": 1.0}.get(symbol)
        market.save_actions(symbol, START.isoformat(), [
            (f"{year}-06-20", "dividend", paid) for year in range(START.year, through.year + 1)
            if paid and f"{year}-06-20" <= through.isoformat()], "demo")
    with database.connect() as db:
        db.executemany("INSERT OR REPLACE INTO fx_rates VALUES ('USDINR',?,'85.00','demo')",
                       [(d.date().isoformat(),) for d in pd.date_range(START, through)])
    for symbol, scale in (("RELIANCE", 1e12), ("TCS", 2.4e12), ("AAPL", 3.9e11)):
        end = f"{through.year - 1}-03-31"
        market.save_fundamentals(symbol, [("revenue", end, 1.0 * scale), ("net_income", end, .1 * scale),
                                          ("shares", end, 6e-4 * scale), *_quarters(through, scale)], "demo")
    _news(through)
    _events()
    _funds(through)
    if not portfolio.transactions():
        _holdings(through)


def _quarters(through: date, scale: float) -> list[tuple[str, str, float]]:
    """Six quarters, the newest one with more revenue and less profit than a year before."""
    ends = [d.date().isoformat() for d in pd.date_range(end=through - timedelta(days=20), periods=6, freq="QE")]
    return [row for i, end in enumerate(ends) for row in (
        ("quarter_revenue", end, scale * (.24 + .01 * i)),
        ("quarter_profit", end, scale * (.018 if i == 5 else .02 + .002 * i)))]


def _holdings(through: date) -> None:
    for symbol, kind, quantity, days_ago, note in HOLDINGS:
        prices = path(symbol, through)
        bar = prices[prices["date"] <= (through - timedelta(days=days_ago)).isoformat()].iloc[-1]
        portfolio.add(symbol=symbol, type=kind, quantity=quantity, price=bar["close"], date=bar["date"],
                      source="demo", note=note)


FUNDS = {"Flexi Cap": 10, "Large Cap": 9}  # kind: how many made-up funds of it exist


def _funds(through: date) -> None:
    """Made-up mutual funds in both plans. The user owns three of them."""
    days = [d for y in range(through.year - 6, through.year + 1) for d in (date(y, 6, 30), date(y, 12, 31))
            if d < through]
    listed, old, code = [], [], 900000
    for kind, count in FUNDS.items():
        for n in range(count):
            name, fee = f"Demo {chr(65 + n)} {kind} Fund", .008 + .001 * (n % 6)
            growth = .06 if n == 1 else .10 + .004 * n
            regular, direct = str(code), str(code + 1)
            for plan, extra, own in (("Regular", 0, regular), ("Direct", fee, direct)):
                nav = lambda day, extra=extra, growth=growth: str(round(  # noqa: E731
                    20 * (1 + growth + extra) ** ((day - date(2015, 1, 1)).days / 365.25), 4))
                listed.append((own, f"{name}, {plan}, Growth", f"INFDEMO{own}", "", f"Demo House {chr(65 + n)}", kind,
                               plan.lower(), nav(through), through.isoformat(), regular, direct))
                old += [(own, d.isoformat(), nav(d)) for d in days]
            code += 2
    with database.connect() as db:
        db.executemany("INSERT OR REPLACE INTO funds VALUES (?,?,?,?,?,?,?,?,?,?,?)", listed)
        db.executemany("INSERT OR REPLACE INTO fund_navs VALUES (?,?,?)", old)
        db.executemany("INSERT OR REPLACE INTO fund_days VALUES (?,?,?)", [
            (f[0], (through - timedelta(days=1)).isoformat(), str(round(float(f[7]) / 1.003, 4))) for f in listed])
    if not funds.holdings():
        for own, units, bought, paid in (("900000", 900, 1500, 36000), ("900002", 700, 1100, 22000),
                                         ("900019", 400, 300, 22000)):
            funds.add(own, units, (through - timedelta(days=bought)).isoformat(), paid)


def _events() -> None:
    from engine import events
    rows = [("RELIANCE", 2, "dividend", "Ex-dividend day, ₹6.00 a share", 6.0),
            ("TCS", 5, "results", "Board meeting on results and dividend", None),
            ("HDFCBANK", 9, "results", "Board meeting on results", None),
            ("ITC", 12, "bonus", "Bonus: 1 new for every 2 you hold", None), ("AAPL", 13, "expected",
             "Results, date not announced", None)]
    today = events.today()
    newest = pd.date_range(end=today - timedelta(days=20), periods=1, freq="QE")[0].date()
    rows += [(s, (newest - today).days + 20, "results", "Board meeting on results", None) for s in ("RELIANCE", "TCS")]
    with database.connect() as db:
        db.execute("DELETE FROM events")
        db.executemany("INSERT INTO events (symbol,date,kind,what,amount,announced,source,url) "
                       "VALUES (?,?,?,?,?,?,'demo','https://example.com/demo/calendar')",
                       [(s, (today + timedelta(days=n)).isoformat(), kind, what, amount, today.isoformat())
                        for s, n, kind, what, amount in rows])


def _news(through: date) -> None:
    from sources import news

    items = []
    for symbol, title, kind in [
        ("RELIANCE", "Demo filing: Reliance Industries announces outcome of board meeting", "filing"),
        ("RELIANCE", "Demo news: Reliance Industries reports quarterly results", "news"),
        ("TCS", "Demo news: Tata Consultancy Services signs a multi-year contract", "news"),
        ("AAPL", "Demo news: Apple shows new products at its yearly event", "news"),
        ("BTC", "Demo news: Bitcoin trading activity picks up", "news"),
    ]:
        day = path(symbol, through)["date"].iloc[-1]
        items.append(news.Item("Demo", kind, title, f"https://example.com/demo/{symbol}/{kind}/{day}",
                               f"{day}T06:00:00+00:00"))
    news.save(items)
