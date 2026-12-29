"""Pieces shared by the screens."""

import json
from pathlib import Path

import pandas as pd
import streamlit as st

from engine import config, database, download
from engine.text import money
from sources import news

LIBRARY = Path(__file__).parent / "static" / "lightweight-charts.js"


def page(title: str) -> None:
    st.set_page_config(page_title=f"{title} · Market Intelligence", page_icon="📈", layout="wide")
    if config.is_demo():
        from demo import seed
        if not database.rows("SELECT 1 FROM candles LIMIT 1"):
            seed.load()
        st.warning("Demo mode: every price, headline and holding here is made up.")
    st.title(title)
    with st.sidebar:
        if not config.is_demo() and choose_stocks():
            download_all()
        st.caption("Explains, never advises. Your data stays on this computer.")


def choose_stocks() -> bool:
    """The Nifty 50, 100 or 500 choice. True when the user presses Download."""
    now = database.top()
    chosen = st.selectbox("Indian stocks to follow", database.TOPS, database.TOPS.index(now),
                          format_func=lambda n: f"Nifty {n}",
                          help="US stocks, crypto and anything you own or watch are always followed.")
    if chosen != now:
        database.set_top(chosen)
        st.rerun()
    return st.button("Download data", help=f"Fetches what is missing or old. The first time takes about "
                                           f"{download.minutes(chosen)} minutes. You can stop and carry on later.")


def download_all() -> None:
    bar = st.progress(0.0, "Starting…")
    try:
        with database.job("prices") as notes:
            notes += download.run(lambda what, done, total: bar.progress(done / total, f"{what}: {done} of {total}"))
            bar.progress(1.0, "News…")
            new, failures = news.refresh()
    except database.AlreadyRunning:
        st.info("A download is already running.")
        return
    finally:
        bar.empty()
    st.success(f"Done. {new} new headlines and filings.")
    if problems := [*notes, *failures]:
        with st.expander(f"{len(problems)} sources had a problem"):
            st.text("\n".join(problems))


def signed(value, currency: str = "INR", places: int = 2) -> str:
    return ("+" if value > 0 else "") + money(value, currency, places)


def when(quote: dict) -> str:
    """'2024-01-10 09:30 UTC', or just the date for an end-of-day price."""
    return quote["time"] if len(quote["time"]) == 10 else f"{quote['time'][:16].replace('T', ' ')} UTC"


def pct(value) -> str:
    return "–" if value is None or pd.isna(value) else f"{value:+.2f}%"


def pick_symbol(default: str = "BTC") -> dict:
    """One search box for every market."""
    listed = database.search(limit=10_000)
    symbols = [i["symbol"] for i in listed]
    names = {i["symbol"]: f"{i['symbol']} · {i['name']} · {config.MARKETS[i['market']]}" for i in listed}
    chosen = st.session_state.get("symbol", default)
    symbol = st.selectbox("Search a stock, index or coin", symbols, format_func=names.get,
                          index=symbols.index(chosen) if chosen in symbols else 0)
    st.session_state["symbol"] = symbol
    return next(i for i in listed if i["symbol"] == symbol)


def text(value: str) -> str:
    """Show outside text as plain words: no links, images, formulas or colours sneaking in from a headline."""
    for mark in "\\`*_{}[]()<>#+-!|~$:":
        value = value.replace(mark, "\\" + mark)
    return value


def show_news(items: list[dict]) -> None:
    for n in items:
        about = f" · {', '.join(n['symbols'])}" if n.get("symbols") else ""
        st.markdown(f"**{text(n['title'])}**")
        st.caption(f"{text(n['source'])} · {n['published_at'][:16].replace('T', ' ')} UTC{text(about)}")
        st.link_button("Open original", n["url"])


def show_answer(answer: dict) -> None:
    if answer.get("note"):
        st.markdown(answer["note"])
    if answer.get("strength"):
        st.markdown(f"**Evidence: {answer['strength']}** · {answer.get('strength_reason', '')}")
    if answer["written_by"] == "ai" or not answer["evidence"] or answer.get("strength") == "Unclear":
        st.markdown(text(answer["text"]))
    else:
        st.caption("The local AI is off or its answer failed our checks, so here are the facts themselves.")
    if answer["evidence"]:
        with st.expander("Evidence", expanded=answer["written_by"] != "ai"):
            for e in answer["evidence"]:
                link = f" · [open original]({e['url']})" if e["url"] else ""
                st.markdown(f"**{e['id']}** {text(e['text'])}  \n:gray[{text(e['source'])} "
                            f"{text((e['time'] or '')[:16].replace('T', ' '))}]{link}")


def price_chart(bars: pd.DataFrame, *, style: str, overlays: list[str], panes: list[str],
                buy_price: float | None, height: int) -> None:
    """Candles or a line, with any number of indicators. Uses the bundled TradingView Lightweight Charts."""
    dark = st.context.theme.type == "dark"
    ink, grid = ("#c9d1d9", "#2b313b") if dark else ("#3b4048", "#e8eaed")

    def points(column: str) -> list[dict]:
        good = bars[["date", column]].dropna()
        return [{"time": d, "value": round(v, 6)} for d, v in good.itertuples(index=False)]

    series = []
    if style == "Candles":
        series.append({"type": "Candlestick", "pane": 0, "data": [
            {"time": r.date, "open": r.open, "high": r.high, "low": r.low, "close": r.close}
            for r in bars.itertuples()],
            "options": {"upColor": "#1a9c7b", "downColor": "#d6504c", "wickUpColor": "#1a9c7b",
                        "wickDownColor": "#d6504c", "borderVisible": False}})
    else:
        series.append({"type": "Line", "pane": 0, "data": points("close"), "options": {"color": "#3b7ddd"}})
    lines = {
        "EMA 20": [("ema_20", "#e09f1f")], "EMA 50": [("ema_50", "#8a63d2")],
        "Bollinger Bands": [("bb_upper", "#7d8896"), ("bb_mid", "#a9b1bc"), ("bb_lower", "#7d8896")],
        "RSI": [("rsi_14", "#8a63d2")], "MACD": [("macd", "#3b7ddd"), ("macd_signal", "#e09f1f")],
    }
    for name in overlays:
        for column, color in lines[name]:
            series.append({"type": "Line", "pane": 0, "data": points(column), "options": {
                "color": color, "lineWidth": 1, "title": name if column != "bb_mid" else "", "priceLineVisible": False,
                "lastValueVisible": False}})
    for pane, name in enumerate(panes, 1):
        if name == "Volume":
            series.append({"type": "Histogram", "pane": pane, "data": points("volume"),
                           "options": {"color": "#7d889680", "title": "Volume", "priceFormat": {"type": "volume"}}})
            continue
        if name == "MACD":
            series.append({"type": "Histogram", "pane": pane, "data": points("macd_hist"),
                           "options": {"color": "#7d889680", "priceLineVisible": False, "lastValueVisible": False}})
        for i, (column, color) in enumerate(lines[name]):
            series.append({"type": "Line", "pane": pane, "data": points(column), "options": {
                "color": color, "lineWidth": 1, "title": name if i == 0 else "Signal", "priceLineVisible": False},
                "levels": [30, 70] if name == "RSI" else []})
    payload = json.dumps({"series": series, "buy": buy_price, "ink": ink, "grid": grid}).replace("<", "\\u003c")
    html = f"""<div id="c" style="height:{height}px"></div><script>{LIBRARY.read_text(encoding="utf-8")}</script>
<script>
const d = {payload}, L = LightweightCharts;
const chart = L.createChart(document.getElementById('c'), {{autoSize: true,
  layout: {{background: {{color: 'transparent'}}, textColor: d.ink, attributionLogo: true}},
  grid: {{vertLines: {{color: d.grid}}, horzLines: {{color: d.grid}}}},
  rightPriceScale: {{borderColor: d.grid}}, timeScale: {{borderColor: d.grid}}}});
d.series.forEach((s, i) => {{
  const added = chart.addSeries(L[s.type + 'Series'], s.options, s.pane);
  added.setData(s.data);
  (s.levels || []).forEach(price => added.createPriceLine(
    {{price, color: d.ink, lineWidth: 1, lineStyle: 2, axisLabelVisible: false, title: ''}}));
  if (i === 0 && d.buy) added.createPriceLine(
    {{price: d.buy, color: '#3b7ddd', lineWidth: 2, lineStyle: 2, axisLabelVisible: true, title: 'Your buy price'}});
}});
chart.panes().forEach((p, i) => p.setStretchFactor(i ? 1 : 3));
chart.timeScale().setVisibleLogicalRange({{from: d.series[0].data.length - 160, to: d.series[0].data.length + 3}});
</script>"""
    st.iframe(html, height=height + 8)
    st.caption("Charts by [TradingView Lightweight Charts™](https://www.tradingview.com/). Prices are from our own "
               "sources, not TradingView.")
