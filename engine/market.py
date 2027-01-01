"""Prices, exchange rates, fundamentals and market-wide numbers."""

import logging
import time as time_module
from bisect import bisect_right
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from threading import Lock
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from engine import config, database, indicators, jumps, keep
from sources import crypto, yahoo
from sources.base import SourceError

log = logging.getLogger(__name__)

ZONES = {"IN": ZoneInfo("Asia/Kolkata"), "US": ZoneInfo("America/New_York"), "CRYPTO": UTC}
# When a day's candle is final, with a margin for late prints. Crypto days end at midnight UTC.
FINAL_AFTER = {"IN": time(16, 0), "US": time(16, 30)}
CLOSES = {"IN": time(15, 30), "US": time(16, 0)}
LIVE_FOR = timedelta(minutes=2)
HISTORY_DAYS = 5 * 365
_last_try: dict[str, float] = {}
_filling = Lock()  # two screens opened at once: the second waits for the first, instead of showing gaps


def last_complete_day(market: str, at: datetime | None = None) -> date:
    """The latest date whose candle can no longer change (it may still be a weekend or holiday)."""
    local = (at or datetime.now(UTC)).astimezone(ZONES[market])
    done = market in FINAL_AFTER and local.time() >= FINAL_AFTER[market]
    return local.date() if done else local.date() - timedelta(days=1)


def save_candles(symbol: str, candles: pd.DataFrame, source: str) -> int:
    """Replace a symbol's history. Unfinished days are dropped: a half-made candle would mislead the model.

    The whole history is replaced because sources restate old prices after a split.
    """
    market = database.instrument(symbol)["market"]
    prices = ["open", "high", "low", "close"]
    good = candles.dropna(subset=prices)
    good = good[(good[prices] > 0).all(axis=1) & (good["date"] <= last_complete_day(market).isoformat())]
    good = good.drop_duplicates("date", keep="last")
    if good.empty:
        raise SourceError(f"{source} returned no usable candles for {symbol}")
    good = jumps.correct(symbol, good)
    values = [(symbol, r.date, r.open, r.high, r.low, r.close, 0 if pd.isna(r.volume) else r.volume, source)
              for r in good.itertuples()]
    with database.connect() as db:
        old = db.execute("SELECT date, close FROM candles WHERE symbol = ? ORDER BY date DESC LIMIT 1",
                         (symbol,)).fetchone()
        now = dict(zip(good["date"], good["close"], strict=True)).get(old["date"]) if old else None
        if now and not 0.9 < now / old["close"] < 1.1:  # a split: the saved number of shares is wrong now
            db.execute("DELETE FROM fundamentals WHERE symbol = ?", (symbol,))
        db.execute("DELETE FROM candles WHERE symbol = ? AND date >= ?", (symbol, good["date"].min()))
        db.executemany("INSERT OR REPLACE INTO candles VALUES (?,?,?,?,?,?,?,?)", values)
    return len(values)


def candles(symbol: str) -> pd.DataFrame:
    return pd.DataFrame(
        database.rows("SELECT date,open,high,low,close,volume FROM candles WHERE symbol = ? ORDER BY date", (symbol,)),
        columns=["date", "open", "high", "low", "close", "volume"],
    )


def save_quote(symbol: str, price: Decimal, at: datetime, status: str, source: str) -> None:
    with database.connect() as db:
        db.execute("INSERT OR REPLACE INTO quotes VALUES (?,?,?,?,?)",
                   (symbol, str(price), at.astimezone(UTC).isoformat(timespec="seconds"), status, source))


def quote(symbol: str) -> dict | None:
    """The newest price we have saved, always with its time and an honest status. Never uses the network."""
    info = database.instrument(symbol)
    zone = ZONES[info["market"]]
    last = database.rows("SELECT date, close, source FROM candles WHERE symbol = ? ORDER BY date DESC LIMIT 2",
                         (info["symbol"],))
    saved = database.rows("SELECT * FROM quotes WHERE symbol = ?", (info["symbol"],))
    day = at = None
    if saved:
        at = datetime.fromisoformat(saved[0]["time"])
        day = at.astimezone(zone).date().isoformat()
    if saved and (not last or day > last[0]["date"]):
        price, status, source, when = Decimal(saved[0]["price"]), saved[0]["status"], saved[0]["source"], at.isoformat()
        if status == "live" and datetime.now(UTC) - at > LIVE_FOR:
            status = "delayed"
        previous = last[0] if last else None
    elif last:
        price, source = Decimal(str(last[0]["close"])), last[0]["source"]
        day = when = last[0]["date"]
        status = "end of day"
        previous = last[1] if len(last) > 1 else None
    else:
        return None
    # A close from long ago is not "yesterday", so do not call the gap today's change.
    longest_gap = timedelta(days=1 if info["market"] == "CRYPTO" else 5)
    if previous and date.fromisoformat(day) - date.fromisoformat(previous["date"]) > longest_gap:
        previous = None
    before = Decimal(str(previous["close"])) if previous else None
    return {
        "symbol": info["symbol"], "currency": info["currency"], "price": price, "previous_close": before,
        "change_pct": (price / before - 1) * 100 if before else None, "date": day, "time": when,
        "status": "demo" if source == "demo" else status, "source": source,
    }


def refresh(symbol: str) -> dict | None:
    """Fetch history and the latest price for one symbol."""
    info = database.instrument(symbol)
    symbol = info["symbol"]
    if config.is_demo():
        return quote(symbol)
    if info["market"] == "CRYPTO":
        history, name = crypto.candles(symbol, HISTORY_DAYS)
        latest = crypto.quote(symbol)
    else:
        history, latest, actions = yahoo.history(info["yahoo"], HISTORY_DAYS)
        name = yahoo.NAME
        save_actions(symbol, days_ago(HISTORY_DAYS), actions, name)
    save_candles(symbol, history, name)
    save_quote(symbol, *latest)
    return quote(symbol)


def days_ago(days: int) -> str:
    return (datetime.now(UTC).date() - timedelta(days=days)).isoformat()


def save_actions(symbol: str, since: str, actions: list[tuple[str, str, float]], source: str) -> None:
    """Replace the dividends and splits of a symbol from `since` on, and remember how far back we looked."""
    with database.connect() as db:
        db.execute("DELETE FROM actions WHERE symbol = ? AND date >= ?", (symbol, since))
        db.executemany("INSERT OR REPLACE INTO actions VALUES (?,?,?,?,?)",
                       [(symbol, day, kind, value, source) for day, kind, value in actions if day >= since])
        db.execute("""INSERT INTO actions_checked VALUES (?,?,?) ON CONFLICT (symbol) DO UPDATE
                      SET since = MIN(since, excluded.since), at = excluded.at""", (symbol, since, database.now()))


def actions_since(first_days: dict[str, str]) -> None:
    """Make sure dividends and splits are known back to a day for each symbol, and are at most a day old."""
    if config.is_demo():
        return
    with _filling:
        _actions_since(first_days)


def _actions_since(first_days: dict[str, str]) -> None:
    checked = {r["symbol"]: r for r in database.rows("SELECT * FROM actions_checked")}
    yesterday = (datetime.now(UTC) - timedelta(days=1)).isoformat(timespec="seconds")
    wanted = []
    for symbol, day in first_days.items():
        have, attempt = checked.get(symbol), f"actions:{symbol}"
        if have and have["since"] <= day and have["at"] >= yesterday:
            continue
        info = database.instrument(symbol)
        if info["market"] != "CRYPTO" and time_module.monotonic() - _last_try.get(attempt, float("-inf")) > 1800:
            _last_try[attempt] = time_module.monotonic()
            wanted.append((symbol, info["yahoo"], day))

    def fetch(item: tuple[str, str, str]) -> None:
        symbol, address, day = item
        days = (datetime.now(UTC).date() - date.fromisoformat(day)).days + 5
        try:
            save_actions(symbol, days_ago(days), yahoo.actions(address, days), yahoo.NAME)
        except SourceError as e:
            log.warning("No dividends for %s: %s", symbol, e)
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(fetch, wanted))


def dividends(symbol: str) -> list[dict]:
    """What was paid on one share, newest first. Not adjusted for later splits."""
    return database.rows("SELECT date, value AS amount, source FROM actions WHERE symbol = ? AND kind = 'dividend' "
                         "ORDER BY date DESC", (database.instrument(symbol)["symbol"],))


def is_old(symbol: str) -> bool:
    """True if a finished trading day is missing from the end of the saved prices."""
    code = database.instrument(symbol)["market"]
    newest = database.rows("SELECT MAX(date) AS d FROM candles WHERE symbol = ?", (symbol.upper(),))[0]["d"]
    expected = last_complete_day(code)
    while code != "CRYPTO" and expected.weekday() > 4:
        expected -= timedelta(days=1)
    return not newest or newest < expected.isoformat()


def fresh_quote(symbol: str, stock_wait: int = 1800) -> dict | None:
    """A quote for a screen. Fetches when ours is out of date, but never asks a source twice in quick succession."""
    info = database.instrument(symbol)
    symbol, market = info["symbol"], info["market"]
    have = quote(symbol)
    if config.is_demo() or (have and have["status"] == "live"):
        return have
    wait = 20 if market == "CRYPTO" else stock_wait
    if time_module.monotonic() - _last_try.get(symbol, float("-inf")) < wait:
        return have
    _last_try[symbol] = time_module.monotonic()
    try:
        if is_old(symbol):
            return refresh(symbol)
        if market == "CRYPTO":
            price, at, status, source = crypto.quote(symbol)
        else:
            price, at, status, source = yahoo.quote(info["yahoo"])
        save_quote(symbol, price, at, status, source)
    except SourceError as e:
        log.warning("Could not refresh %s: %s", symbol, e)
    return quote(symbol)


def freshen(symbols: Iterable[str]) -> None:
    """Bring the prices behind a portfolio screen up to date, including the exchange rate."""
    with ThreadPoolExecutor(4) as pool:  # most of the time goes to waiting for answers
        list(pool.map(fresh_quote, dict.fromkeys(symbols)))
    rate = usd_inr()
    if config.is_demo() or (rate and rate["date"] >= (datetime.now(UTC).date() - timedelta(days=1)).isoformat()):
        return
    if time_module.monotonic() - _last_try.get("USDINR", float("-inf")) > 1800:
        _last_try["USDINR"] = time_module.monotonic()
        try:
            refresh_usd_inr()
        except SourceError as e:
            log.warning("Could not refresh USD/INR: %s", e)


def refresh_usd_inr() -> None:
    price, at, _, source = yahoo.quote("INR=X")
    save_usd_inr(at.date().isoformat(), price, source)


def save_usd_inr(day: str, rate: Decimal, source: str) -> None:
    with database.connect() as db:
        db.execute("INSERT OR REPLACE INTO fx_rates VALUES ('USDINR',?,?,?)", (day, str(rate), source))


def usd_inr() -> dict | None:
    found = database.rows("SELECT date, rate, source FROM fx_rates WHERE pair='USDINR' ORDER BY date DESC LIMIT 1")
    return {**found[0], "rate": Decimal(found[0]["rate"])} if found else None


def history_since(day: str, dollars: bool) -> None:
    """Make sure Nifty 50 prices (with and without dividends), and rates if needed, reach back to `day`.

    Tries once every half hour.
    """
    if config.is_demo():
        return
    with _filling:
        _history_since(day, dollars)


def _history_since(day: str, dollars: bool) -> None:
    days = (datetime.now(UTC).date() - date.fromisoformat(day)).days + 15
    for name, wanted, sql in (
            ("NIFTY50", True, "SELECT MIN(date) AS d FROM candles WHERE symbol = 'NIFTY50'"),
            ("NIFTYBEES", True, "SELECT MIN(date) AS d FROM candles WHERE symbol = 'NIFTYBEES'"),
            ("USDINR", dollars, "SELECT MIN(date) AS d FROM fx_rates WHERE pair = 'USDINR'")):
        have = database.rows(sql)[0]["d"]
        attempt = f"history:{name}"
        if (not wanted or have and have <= day
                or time_module.monotonic() - _last_try.get(attempt, float("-inf")) < 1800):
            continue
        _last_try[attempt] = time_module.monotonic()
        try:
            if name != "USDINR":
                save_candles(name, yahoo.history(database.instrument(name)["yahoo"], days)[0], yahoo.NAME)
                continue
            bars = yahoo.history("INR=X", days)[0].dropna(subset=["close"])
            rates = zip(bars["date"], bars["close"], strict=True)
            with database.connect() as db:
                db.executemany("INSERT OR IGNORE INTO fx_rates VALUES ('USDINR',?,?,?)",
                               [(d, str(rate), yahoo.NAME) for d, rate in rates])
        except SourceError as e:
            log.warning("No older %s history: %s", name, e)


def fundamentals(symbol: str) -> dict:
    """Latest value of each field, fetched at most once a day."""
    info = database.instrument(symbol)
    if info["market"] == "CRYPTO" or info["sector"] == "Index":
        return {"symbol": info["symbol"], "currency": info["currency"], "fields": {}}
    sql = """SELECT field, period_end, value, source, MAX(fetched_at) OVER () AS fetched_at FROM fundamentals
             WHERE symbol = ? ORDER BY period_end"""
    have = database.rows(sql, (info["symbol"],))
    day_ago = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    attempt = f"fundamentals:{info['symbol']}"
    waited = time_module.monotonic() - _last_try.get(attempt, float("-inf")) > 1800
    if not config.is_demo() and waited and (not have or have[0]["fetched_at"] < day_ago):
        _last_try[attempt] = time_module.monotonic()
        try:
            save_fundamentals(info["symbol"], yahoo.fundamentals(info["yahoo"], info["currency"]), "Yahoo Finance")
            have = database.rows(sql, (info["symbol"],))
        except SourceError as e:
            log.warning("No fundamentals for %s: %s", symbol, e)
    fields = {r["field"]: {"value": r["value"], "period_end": r["period_end"], "source": r["source"]} for r in have}
    latest = quote(info["symbol"])
    if latest and "shares" in fields:
        size = float(latest["price"]) * fields["shares"]["value"]
        fields["market_cap"] = {"value": size, "period_end": latest["date"], "source": "Calculated"}
        for name, base in (("pe_ratio", "net_income"), ("price_to_book", "equity")):
            if fields.get(base, {}).get("value", 0) > 0:  # these ratios mean nothing for a loss
                fields[name] = {"value": size / fields[base]["value"], "period_end": latest["date"],
                                "source": "Calculated"}
    return {"symbol": info["symbol"], "currency": info["currency"], "fields": fields}


def save_fundamentals(symbol: str, facts: list[tuple[str, str, float]], source: str) -> None:
    """Replace everything known about a company, so a number the source no longer gives does not linger."""
    with database.connect() as db:
        db.execute("DELETE FROM fundamentals WHERE symbol = ?", (symbol,))
        db.executemany("INSERT OR REPLACE INTO fundamentals VALUES (?,?,?,?,?,?)",
                       [(symbol, field, end, value, source, database.now()) for field, end, value in facts])


@keep.until_changed("candles", *keep.FOLLOWED)
def overview(market: str, top: int = 5) -> dict:
    """Breadth, movers and sectors for one market on its latest complete day. Indices are kept separate."""
    if market not in config.MARKETS:
        raise ValueError(f"Market must be one of {', '.join(config.MARKETS)}")
    data = pd.DataFrame(database.rows(
        """WITH newest AS MATERIALIZED (
             SELECT symbol, name, sector, (SELECT MAX(date) FROM candles WHERE symbol = i.symbol) AS date
             FROM tracked i WHERE market = ?),
           two AS MATERIALIZED (
             SELECT *, (SELECT MAX(date) FROM candles WHERE symbol = n.symbol AND date < n.date) AS previous_date
             FROM newest n)
           SELECT t.symbol, name, sector, t.date, c.close, p.close AS previous, previous_date FROM two t
           JOIN candles c ON c.symbol = t.symbol AND c.date = t.date
           JOIN candles p ON p.symbol = t.symbol AND p.date = t.previous_date ORDER BY t.symbol""", (market,)))
    if data.empty:
        return {"market": market, "date": None, "count": 0}
    stocks = data[data["sector"] != "Index"]
    # The day most stocks have: one that was opened a minute ago can be a day ahead of the rest.
    day = (data if stocks.empty else stocks)["date"].mode().max()
    data = data[data["date"] == day]  # a symbol whose data stopped must not count as today's move
    data["change_pct"] = (data["close"] / data["previous"] - 1) * 100
    index, stocks = data[data["sector"] == "Index"], data[data["sector"] != "Index"]
    ranked = stocks.sort_values("change_pct", ascending=False)
    fields = ["symbol", "name", "close", "change_pct"]
    return {
        "market": market, "date": day, "count": len(stocks),
        "advancers": int((stocks["change_pct"] > 0).sum()), "decliners": int((stocks["change_pct"] < 0).sum()),
        "median_change_pct": float(stocks["change_pct"].median()) if len(stocks) else None,
        "indices": index[fields].to_dict("records"),
        "gainers": ranked[ranked["change_pct"] > 0].head(top)[fields].to_dict("records"),
        "losers": ranked[ranked["change_pct"] < 0].tail(top)[::-1][fields].to_dict("records"),
        "sectors": stocks.groupby("sector")["change_pct"].median().sort_values(ascending=False).to_dict(),
    }


def median_change(market: str, day: str, exclude: str) -> tuple[float, int] | None:
    """Median move of the other stocks in a market on one day, with how many were counted."""
    moves = pd.DataFrame(database.rows(
        """SELECT close, previous FROM (
             SELECT c.symbol, c.date, c.close, LAG(c.close) OVER (PARTITION BY c.symbol ORDER BY c.date) AS previous
             FROM candles c JOIN tracked i USING (symbol)
             WHERE i.market = ? AND i.sector != 'Index' AND c.symbol != ? AND c.date BETWEEN date(?, '-10 day') AND ?)
           WHERE date = ? AND previous IS NOT NULL""", (market, exclude, day, day, day)))
    if moves.empty:
        return None
    return float((moves["close"] / moves["previous"] - 1).median() * 100), len(moves)


def plain(value):
    """Decimals to text: at least two decimals, at most eight."""
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [plain(v) for v in value]
    if isinstance(value, Decimal):
        text = f"{value:.8f}".rstrip("0")
        whole, _, part = text.partition(".")
        return f"{whole}.{part.ljust(2, '0')}"
    return value


@keep.until_changed("candles", *keep.FOLLOWED)
def table(market: str) -> list[dict]:
    """One row per instrument with recent performance, from daily closes. Best over the past month first."""
    spans = {"1d": 1, "1w": 7, "1mo": 30, "3mo": 91, "1y": 365}
    since = (date.today() - timedelta(days=420)).isoformat()
    with database.connect() as db:
        data = pd.read_sql_query(
            "SELECT c.symbol, i.name, i.sector, i.currency, c.date, c.high, c.low, c.close, c.volume FROM candles c "
            "JOIN tracked i USING (symbol) WHERE i.market = ? AND c.date >= ? ORDER BY c.symbol, c.date",
            db, params=(market, since))
    if data.empty:
        return []
    # Plain arrays: the same sums with a table for each of 500 stocks take many times longer.
    of = {c: data[c].to_numpy() for c in ("date", "high", "low", "close", "volume")}
    starts = np.flatnonzero(data["symbol"].ne(data["symbol"].shift()).to_numpy())
    found = []
    for a, b in zip(starts, [*starts[1:], len(data)], strict=True):
        days, high, low, close, volume = (of[c][a:b] for c in ("date", "high", "low", "close", "volume"))
        who, last, day = data.iloc[a], float(close[-1]), date.fromisoformat(days[-1])
        row = {"symbol": who["symbol"], "name": who["name"], "sector": who["sector"], "currency": who["currency"],
               "date": days[-1], "close": round(last, 2)}
        for label, ago in spans.items():
            # How many days there are up to then. Dates are text that sorts by time.
            n = len(close) - 1 if label == "1d" else bisect_right(days, (day - timedelta(days=ago)).isoformat())
            row[f"change_{label}_pct"] = round((last / float(close[n - 1]) - 1) * 100, 2) if n else None
        rsi, moves = indicators.last_rsi(close), close[-21:][1:] / close[-21:][:-1] - 1
        year = bisect_right(days, (day - timedelta(days=365)).isoformat())
        usual_volume = float(volume[-21:-1].mean()) if len(volume) > 1 else 0
        row |= {"rsi_14": None if rsi is None else round(float(rsi), 1),
                "usual_daily_move_pct": round(float(moves.std(ddof=1)) * 100, 2) if len(moves) > 1 else None,
                "from_1y_high_pct": round((last / float(high[year:].max()) - 1) * 100, 2),
                "from_1y_low_pct": round((last / float(low[year:].min()) - 1) * 100, 2),
                "from_50d_average_pct": round((last / float(close[-50:].mean()) - 1) * 100, 2)
                if len(close) >= 50 else None,
                "volume_vs_usual": round(float(volume[-1]) / usual_volume, 2) if usual_volume > 0 else None}
        found.append(row)
    return sorted(found, key=lambda r: -(r["change_1mo_pct"] if r["change_1mo_pct"] is not None else -1e9))
