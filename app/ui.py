"""Pieces shared by the screens."""

import base64
import json
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

from engine import config, database, download
from engine.text import money
from sources import news

LIBRARY = Path(__file__).parent / "static" / "lightweight-charts.js"


WATCHLIST = "main"
PLAIN = "#6b7a99"  # for anything that is neither the user's money nor the Nifty 50
YOURS, NIFTY = 0, 1  # places in PALETTE: marigold is always the user's money, indigo is always the Nifty 50
PALETTE = {"light": ["#b87a00", "#4050c8", "#1a9c7b", "#7b3fa0", "#e0567a"],  # checked for colour blindness
           "dark": ["#c98500", "#6f7ff0", "#1a9c7b", "#9a66e0", "#e0567a"]}


def theme() -> str:
    return "dark" if st.context.theme.type == "dark" else "light"


def page(title: str) -> None:
    if config.is_demo():
        from demo import seed
        if not database.rows("SELECT 1 FROM candles LIMIT 1"):
            seed.load()
    st.html("<style>.stMainBlockContainer {padding-top: 4.5rem}</style>")  # Streamlit leaves a big gap here
    st.title(title)


def download_all() -> None:
    """Fetch whatever is missing or old, with a progress bar."""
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
        with st.expander(f"Sources with a problem: {len(problems)}"):
            st.text("\n".join(problems))


def open_stock(symbol: str) -> None:
    st.session_state["symbol"] = symbol
    st.switch_page("screens/stock.py")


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
        # The address is ours to trust only as a link, so anything that could end the link early is encoded.
        address = n["url"].replace("(", "%28").replace(")", "%29").replace(" ", "%20").replace(">", "%3E")
        st.markdown(f"[{text(n['title'])}]({address})" if address.startswith(("https://", "http://"))
                    else text(n["title"]))
        st.caption(f"{text(n['source'])} · {n['published_at'][:16].replace('T', ' ')} UTC{text(about)}")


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


@st.cache_resource
def _font() -> str:
    """The app's font for inside a chart, which cannot reach the files of the page around it."""
    faces = (("anek-latin.woff2", "U+0000-00FF"), ("anek-latin-ext.woff2", "U+20B9"))  # the second has the rupee sign
    css = ""
    for name, letters in faces:
        data = base64.b64encode((LIBRARY.parent / name).read_bytes()).decode()
        css += (f"@font-face{{font-family:'Anek Latin';font-weight:100 800;unicode-range:{letters};"
                f"src:url(data:font/woff2;base64,{data})}}")
    return css


def bar_chart(rows: list[dict], x: str, y: str, *, color: str = PLAIN, number: str = ",.0f") -> None:
    """One measure as columns, with the value on hover."""
    # A name with a dot or bracket means something else to the chart library, so it gets plain ones.
    data = pd.DataFrame([{"x": str(r[x]), "y": float(r[y])} for r in rows])
    st.altair_chart(alt.Chart(data).mark_bar(cornerRadiusEnd=4, size=26, color=color).encode(
        x=alt.X("x:N", title=None, axis=alt.Axis(labelAngle=0)),
        y=alt.Y("y:Q", title=None, axis=alt.Axis(format=number, tickCount=4)),
        tooltip=[alt.Tooltip("x:N", title=x), alt.Tooltip("y:Q", title=y, format=number)],
    ).properties(height=220), width="stretch")


def line_chart(lines: list[dict], *, unit: str, height: int = 340) -> None:
    """Lines by day. Each is {name, color, points: [(date, value)], dashed}. The names above the chart show the values
    of the day under the pointer. `unit` is "₹" or "%"."""
    dark = theme() == "dark"
    ink, grid = ("#c9d1d9", "#2b3650") if dark else ("#3b4560", "#e8ebf3")
    series = [{"name": line["name"], "color": line["color"], "dashed": line.get("dashed", False),
               "data": [{"time": d, "value": v} for d, v in line["points"]]} for line in lines]
    payload = json.dumps({"series": series, "ink": ink, "grid": grid, "unit": unit}).replace("<", "\\u003c")
    html = f"""<style>{_font()}body{{margin:0;font:15px 'Anek Latin',system-ui,sans-serif;color:{ink}}}
#k{{display:flex;flex-wrap:wrap;gap:4px 22px;min-height:22px;padding:0 0 6px}}
#k i{{display:inline-block;width:18px;height:0;border-top:3px solid;margin-right:7px;vertical-align:middle}}
#k b{{font-weight:600;font-variant-numeric:tabular-nums}}</style>
<div id="k"></div><div id="c" style="height:{height}px"></div>
<script>{LIBRARY.read_text(encoding="utf-8")}</script>
<script>
const d = {payload}, L = LightweightCharts, key = document.getElementById('k');
const show = v => d.unit === '%' ? (v > 0 ? '+' : '') + v.toFixed(1) + '%'
  : (v < 0 ? '-' : '') + '₹' + Math.abs(Math.round(v)).toLocaleString('en-IN');
const chart = L.createChart(document.getElementById('c'), {{autoSize: true,
  layout: {{background: {{color: 'transparent'}}, textColor: d.ink, attributionLogo: true,
    fontFamily: "'Anek Latin', system-ui, sans-serif"}},
  localization: {{priceFormatter: show}}, crosshair: {{horzLine: {{visible: false}}}},
  handleScroll: false, handleScale: false,
  grid: {{vertLines: {{visible: false}}, horzLines: {{color: d.grid}}}},
  rightPriceScale: {{borderVisible: false}}, timeScale: {{minBarSpacing: 0.05, borderColor: d.grid}}}});
const day = document.createElement('span'), made = d.series.map(s => {{
  const line = chart.addSeries(L.LineSeries, {{color: s.color, lineWidth: 2, lineStyle: s.dashed ? 2 : 0,
    priceLineVisible: false, lastValueVisible: true}});
  line.setData(s.data);
  const item = document.createElement('span'), mark = document.createElement('i'), value = document.createElement('b');
  mark.style.borderTopColor = s.color;
  if (s.dashed) mark.style.borderTopStyle = 'dashed';
  item.append(mark, s.name + ' ', value);
  key.append(item);
  return {{line, value, last: s.data.at(-1)}};
}});
key.append(day);
const read = p => made.forEach(m => {{
  const at = p && p.time ? p.seriesData.get(m.line) : m.last;
  m.value.textContent = at ? show(at.value) : '';
  day.textContent = p && p.time ? p.time : m.last ? m.last.time : '';
}});
read(null);
chart.subscribeCrosshairMove(read);
chart.timeScale().fitContent();
</script>"""
    st.iframe(html, height=height + 40)


def chart_credit() -> None:
    st.caption("Charts by [TradingView Lightweight Charts™](https://www.tradingview.com/). Prices are from our own "
               "sources, not TradingView.")


def price_chart(bars: pd.DataFrame, *, style: str, overlays: list[str], panes: list[str],
                buy_price: float | None, height: int) -> None:
    """Candles or a line, with any number of indicators. Uses the bundled TradingView Lightweight Charts."""
    dark = theme() == "dark"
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
    chart_credit()
