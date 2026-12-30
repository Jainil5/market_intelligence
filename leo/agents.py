"""The three agents that gather facts for Leo. They measure and look things up; they never write opinions."""

from datetime import UTC, date, datetime, timedelta

from engine import config, database, forecasts, indicators, market
from engine.evidence import Evidence
from engine.text import money, moved
from sources import news, nse_calendar


def big(value: float, currency: str) -> str:
    """Large reported amounts in the units people use: crore for rupees, billion for dollars."""
    size, unit = (1e7, "crore") if currency == "INR" else (1e9, "billion")
    return f"{money(value / size, currency)} {unit}"


def strength(move: dict, stories: list[Evidence]) -> tuple[str, str]:
    """How well the evidence fits the move. Never a percentage: we do not have that precision."""
    unusual = (move["times_usual"] or 0) >= 1.5
    busy = (move["volume_ratio"] or 0) >= 1.5
    group = move["market_change_pct"]
    # A filing with a day but no hour may have come after the move, so it is never strong evidence.
    timed = [s for s in stories if "T" in (s.time or "")]
    filing = any(s.kind == "filing" for s in timed)
    if unusual and busy and (filing or len({s.source for s in timed}) > 1):
        return "Strong", "An unusual move on heavy volume, with a filing or several sources at the same time."
    if stories and unusual and not timed:
        return "Likely", "An unusual move, and a filing that day. Its hour is not known, so it may have come later."
    if stories and unusual:
        return "Likely", "An unusual move, with news about it at the same time."
    # At least half the move, in the same direction, and big enough to matter.
    if (group is not None and move["market_count"] >= 5 and abs(group) >= 0.5
            and group * move["change_pct"] > 0 and abs(group) >= abs(move["change_pct"]) / 2):
        return "Likely", "Most of its market moved the same way that day."
    if stories:
        return "Unclear", "There was news, but the move was within the normal daily range."
    return "Unclear", "No filing or news that could explain the move was found."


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
        items = news.important(news.latest([info["symbol"]], self._utc(start), self._utc(end), limit=200))
        # Companies often file after trading ends. That can move tomorrow's price, not today's. Headlines from
        # the evening stay, because they often report on the day.
        if close := market.CLOSES.get(info["market"]):
            bell = self._utc(datetime.combine(date.fromisoformat(day), close, start.tzinfo))
            items = [n for n in items if n["kind"] == "news" or n["published_at"] <= bell]
        found = self._evidence(sorted(items, key=lambda n: n["kind"] != "filing"), info["symbol"])
        same_day = datetime.combine(date.fromisoformat(day), datetime.min.time(), start.tzinfo)
        if not any(n["kind"] == "filing" and n["published_at"] >= self._utc(same_day) for n in items):
            # BSE's feed only holds the newest filings. NSE's list covers the whole day.
            found = [Evidence("filing", f"Company filing: {n['title']}", "NSE", day, nse_calendar.NEWS_PAGE,
                              info["symbol"])
                     for n in news.announced(info["symbol"], day)] + found
        return found[:limit]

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
