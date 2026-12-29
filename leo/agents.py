"""The three agents that gather facts for Leo. They measure and look things up; they never write opinions."""

import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from engine import config, database, forecasts, indicators, market
from engine.evidence import Evidence
from sources import news

# Paperwork that companies must file but that does not move a price.
_ROUTINE = re.compile(
    r"trading window|newspaper|clipping|share certificate|duplicate certificate|loss of (?:share )?certificate|"
    r"compliance certificate|regulation 74|esop|esos|employee stock|investor (?:meet|presentation|conference)|"
    r"analysts?\b.*\bmeet|schedule of|reconciliation of share capital|\biepf\b|kyc", re.I)


def moved(pct: float) -> str:
    """'rose 1.2%', 'fell 0.4%' or 'was flat (0.0%)'."""
    pct = round(float(pct), 1)
    return f"rose {pct}%" if pct > 0 else f"fell {-pct}%" if pct < 0 else "was flat (0.0%)"


def money(value, currency: str, places: int = 2) -> str:
    """$1,482,248.15, or ₹14,82,248.15 with Indian commas."""
    value = Decimal(str(value))
    sign, number = "-" if value < 0 else "", f"{abs(value):.{places}f}"
    if currency != "INR":
        return f"{sign}${Decimal(number):,}"
    whole, dot, part = number.partition(".")
    head, tail = whole[:-3], whole[-3:]
    pairs = re.sub(r"(?<=\d)(?=(?:\d\d)+$)", ",", head)
    return f"{sign}₹{pairs + ',' if head else ''}{tail}{dot}{part}"


def big(value: float, currency: str) -> str:
    """Large reported amounts in the units people use: crore for rupees, billion for dollars."""
    size, unit = (1e7, "crore") if currency == "INR" else (1e9, "billion")
    return f"{money(value / size, currency)} {unit}"


class DataAgent:
    """Prices, volume, indicators, company fundamentals and the model's forecasts."""

    name = "data"

    def move(self, symbol: str) -> dict | None:
        """The latest move in numbers, compared with the symbol's own habits and its market."""
        info = database.instrument(symbol)
        quote = market.fresh_quote(symbol)
        if not quote or quote["change_pct"] is None:
            return None
        bars = market.candles(info["symbol"])
        before = indicators.add_all(bars[bars["date"] < quote["date"]])
        today = bars[bars["date"] == quote["date"]]
        usual = before.iloc[-1] if len(before) else None
        volatility = usual["volatility_20"] * 100 if usual is not None else float("nan")
        volume_avg = usual["volume_avg_20"] if usual is not None else 0
        change = float(quote["change_pct"])
        others = market.median_change(info["market"], quote["date"], info["symbol"])
        return {
            **quote, "name": info["name"], "market": info["market"], "change_pct": change,
            "times_usual": abs(change) / volatility if volatility > 0 else None,
            "volume_ratio": float(today["volume"].iloc[0] / volume_avg) if len(today) and volume_avg > 0 else None,
            "market_change_pct": others[0] if others else None, "market_count": others[1] if others else 0,
        }

    def price(self, symbol: str) -> list[Evidence]:
        m = self.move(symbol)
        if not m:
            return []
        shared = {"source": m["source"], "time": m["time"], "symbol": m["symbol"]}
        text = (f"{m['name']} ({m['symbol']}) {moved(m['change_pct'])} to {money(m['price'], m['currency'])} "
                f"on {m['date']} ({m['status']} price).")
        if m["times_usual"] is not None:
            text += f" That is {m['times_usual']:.1f} times its usual daily move."
        found = [Evidence("price", text, **shared)]
        if m["volume_ratio"] is not None:
            found.append(Evidence("price", f"Volume was {m['volume_ratio']:.1f} times the 20-day average.", **shared))
        if m["market_count"] >= 3:  # fewer than this is not a market
            found.append(Evidence("market", f"The typical instrument we track in {config.MARKETS[m['market']]} "
                                  f"{moved(m['market_change_pct'])} the same day "
                                  f"({m['market_count']} compared).", **shared))
        return found

    def chart(self, symbol: str) -> list[Evidence]:
        info = database.instrument(symbol)
        bars = market.candles(info["symbol"])
        if len(bars) < 60:
            return []
        last = indicators.add_all(bars).iloc[-1]
        recent = bars.tail(60)
        cash = lambda v: money(v, info["currency"])  # noqa: E731
        trend = ("above both" if last.close > max(last.ema_20, last.ema_50)
                 else "below both" if last.close < min(last.ema_20, last.ema_50) else "between")
        zone = "high" if last.rsi_14 >= 70 else "low" if last.rsi_14 <= 30 else "in its normal range"
        side = "above" if last.macd_hist > 0 else "below"
        band = ("above its upper" if last.close > last.bb_upper else "below its lower" if last.close < last.bb_lower
                else "inside its")
        texts = [
            f"Trend: the close of {cash(last.close)} is {trend} its 20-day average ({cash(last.ema_20)}) and "
            f"50-day average ({cash(last.ema_50)}).",
            f"Levels: over the last 60 trading days the price ranged from {cash(recent.low.min())} to "
            f"{cash(recent.high.max())}.",
            f"Momentum: RSI is {last.rsi_14:.0f} on a scale of 0 to 100, which is {zone}. MACD is {side} its signal "
            "line.",
            f"Risk: the usual daily move is {last.volatility_20 * 100:.1f}%. The price is {band} Bollinger Bands.",
        ]
        return [Evidence("indicator", t, "Calculated from daily prices", last.date, symbol=info["symbol"])
                for t in texts]

    def fundamentals(self, symbol: str) -> list[Evidence]:
        data = market.fundamentals(symbol)
        currency, found = data["currency"], []
        amounts = {"market_cap": "Market value", "revenue": "Yearly revenue", "net_income": "Yearly net profit",
                   "total_debt": "Total debt", "free_cash_flow": "Yearly free cash flow"}
        ratios = {"pe_ratio": "Price to earnings ratio, using the last full year",
                  "price_to_book": "Price to book ratio"}
        for field, fact in data["fields"].items():
            if field in amounts:
                text = f"{amounts[field]}: {big(fact['value'], currency)}"
            elif field in ratios:
                text = f"{ratios[field]}: {fact['value']:.1f}"
            else:
                continue
            found.append(Evidence("fundamental", f"{text}, as of {fact['period_end']}.", fact["source"],
                                  fact["period_end"], symbol=data["symbol"]))
        return found

    def forecast(self, symbol: str) -> list[Evidence]:
        info = database.instrument(symbol)
        return [Evidence(
            "forecast",
            f"Experimental model estimate made on {f['as_of']} for {f['horizon_days']} trading day(s) later: "
            f"{money(f['predicted_price'], info['currency'])}, likely range {money(f['low'], info['currency'])} to "
            f"{money(f['high'], info['currency'])}. Reliability so far: {f['reliability'].lower()}.",
            f"Model {f['model_version']}", f["as_of"], symbol=info["symbol"]) for f in forecasts.latest(info["symbol"])]


class NewsAgent:
    """Filings and headlines from around the time of a move."""

    name = "news"

    def around(self, symbol: str, day: str, limit: int = 6) -> list[Evidence]:
        """From the start of the day before the move to the end of the day itself."""
        info = database.instrument(symbol)
        start = datetime.combine(date.fromisoformat(day) - timedelta(days=1), datetime.min.time(),
                                 market.ZONES[info["market"]])
        # Friday's news moves Monday's price.
        if info["market"] != "CRYPTO" and date.fromisoformat(day).weekday() == 0:
            start -= timedelta(days=2)
        end = datetime.combine(date.fromisoformat(day) + timedelta(days=1), datetime.min.time(), start.tzinfo)
        items = [n for n in news.latest([info["symbol"]], self._utc(start), self._utc(end), limit=100)
                 if n["kind"] == "news" or not _ROUTINE.search(n["title"])]
        return self._evidence(sorted(items, key=lambda n: n["kind"] != "filing")[:limit], info["symbol"])

    def recent(self, symbols: list[str] | None, days: int = 7, limit: int = 6) -> list[Evidence]:
        since = self._utc(datetime.now(UTC) - timedelta(days=days))
        return self._evidence(news.latest(symbols, since, limit=limit))

    def about_markets(self, codes: list[str], days: int = 2, limit: int = 4) -> list[Evidence]:
        """Headlines about these markets, or about no stock in particular."""
        inside = {r["symbol"] for r in database.rows("SELECT symbol, market FROM instruments") if r["market"] in codes}
        since = self._utc(datetime.now(UTC) - timedelta(days=days))
        items = [n for n in news.latest(None, since, limit=100) if n["kind"] == "news"
                 and (not n["symbols"] or inside & set(n["symbols"]))]
        return self._evidence(items[:limit])

    @staticmethod
    def _utc(moment: datetime) -> str:
        return moment.astimezone(UTC).isoformat(timespec="seconds")

    @staticmethod
    def _evidence(items: list[dict], symbol: str | None = None) -> list[Evidence]:
        return [Evidence(n["kind"], f"{'Company filing' if n['kind'] == 'filing' else 'Headline'}: {n['title']}",
                         n["source"], n["published_at"], n["url"], symbol) for n in items]


class ResearchAgent:
    """The state of a whole market: breadth, indices, leaders, laggards and sectors."""

    name = "research"

    def market(self, code: str) -> list[Evidence]:
        view = market.overview(code)
        if not view["count"]:
            return []
        name, day = config.MARKETS[code], view["date"]
        texts = [f"{name} on {day}: {view['advancers']} of {view['count']} tracked instruments rose and "
                 f"{view['decliners']} fell. The typical one {moved(view['median_change_pct'])}."]
        texts += [f"{i['name']} {moved(i['change_pct'])}." for i in view["indices"]]
        for label, key in (("Biggest gains", "gainers"), ("Biggest falls", "losers")):
            if view[key]:
                texts.append(f"{label}: " + ", ".join(f"{r['name']} {moved(r['change_pct'])}"
                                                      for r in view[key][:3]) + ".")
        if len(view["sectors"]) > 2:
            best, *_, worst = view["sectors"].items()
            texts.append(f"Strongest sector: {best[0]}, where the typical stock {moved(best[1])}. "
                         f"Weakest: {worst[0]}, where it {moved(worst[1])}.")
        return [Evidence("market", t, "Calculated from daily prices", day) for t in texts]
