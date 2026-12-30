"""Pieces shared by the screens."""

import base64
import json
import re
from datetime import UTC, date, datetime, timedelta
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

import altair as alt
import pandas as pd
import streamlit as st

from engine import config, database, download
from engine.text import money
from sources import news

LIBRARY = Path(__file__).parent / "static" / "lightweight-charts.js"
INDIA = ZoneInfo("Asia/Kolkata")

WATCHLIST = "main"
PLAIN = "#6b7a99"  # for anything that is neither the user's money nor the Nifty 50
YOURS, NIFTY = 0, 1  # places in PALETTE: marigold is always the user's money, indigo is always the Nifty 50
PALETTE = {"light": ["#b87a00", "#4050c8", "#1a9c7b", "#7b3fa0", "#e0567a"],  # checked for colour blindness
           "dark": ["#c98500", "#6f7ff0", "#1a9c7b", "#9a66e0", "#e0567a"]}
UP_DOWN = {"light": ("#0f7a5c", "#c23b37"), "dark": ("#45c39d", "#f0827d")}  # always next to a + or a -
STYLE = """<style>
.stMainBlockContainer {padding-top: 4.25rem; max-width: 1280px}
[data-testid=stMetricValue], .track {font-variant-numeric: tabular-nums}
[class*="st-key-story-"] a {text-decoration: none; font-weight: 500; line-height: 1.35;
  color: inherit}
[class*="st-key-story-"] a:hover {text-decoration: underline}
.track {--ink: #1b2440; --soft: #5d6880; --line: #d9deeb; --yours: #b87a00; margin: .35rem 0 .2rem; color: var(--soft);
  font-size: .9rem}
.track.dark {--ink: #e6e9f2; --soft: #a3adc2; --line: #33405c; --yours: #c98500}
.track .bar {position: relative; height: 6px; border-radius: 3px; background: var(--line); margin: .55rem 8px}
.track .mark {position: absolute; top: 50%; width: 14px; height: 14px; border-radius: 50%;
  transform: translate(-50%, -50%); background: var(--ink)}
.track .mark.yours {background: var(--yours); width: 5px; height: 18px; border-radius: 2px}
.track .ends {display: flex; justify-content: space-between; gap: 1rem}
.track b {color: var(--ink); font-weight: 600}
.track .yours-word {color: var(--ink); border-left: 5px solid var(--yours); padding-left: 6px}
</style>"""


def theme() -> str:
    return "dark" if st.context.theme.type == "dark" else "light"


def page(title: str | None) -> None:
    """Start a screen. The Stock tab has no title here, because its title is the company."""
    if config.is_demo():
        from demo import seed
        if not database.rows("SELECT 1 FROM candles LIMIT 1"):
            seed.load()
    st.html(STYLE)
    if title:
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


def day(iso: str) -> str:
    """'2024-01-05' as '5 Jan 2024'."""
    d = date.fromisoformat(iso[:10])
    return f"{d.day} {d:%b %Y}"


def moment(iso: str) -> str:
    """A saved UTC time as '5 Jan 2024, 3:05 pm' in India."""
    t = datetime.fromisoformat(iso)
    t = (t if t.tzinfo else t.replace(tzinfo=UTC)).astimezone(INDIA)
    return f"{t.day} {t:%b %Y}, {t.hour % 12 or 12}:{t:%M} {'am' if t.hour < 12 else 'pm'}"


def when(quote: dict) -> str:
    """The time of a price, or just the date for an end-of-day price."""
    return day(quote["time"]) if len(quote["time"]) == 10 else f"{moment(quote['time'])} Indian time"


def pct(value) -> str:
    if value is None or pd.isna(value):
        return "–"
    return "0.00%" if abs(value) < 0.005 else f"{value:+.2f}%"


def table(rows: list[dict], kinds: dict[str, str], *, currency: str | list[str] = "INR",
          symbols: list[str] | None = None, pick: bool = False, key: str | None = None, **more) -> int | None:
    """A table of real numbers, so sorting works, written the Indian way. `kinds` says what each column holds:

    money, money0 (whole), gain, gain0, change (+1.20%, coloured), percent, number, date or trend (a list of numbers).
    With `symbols`, one per row, clicking a row opens that stock. With `pick`, rows can be ticked and the ticked one is
    returned.
    """
    frame, looks = pd.DataFrame(rows), {}
    of_row = [currency] * len(frame) if isinstance(currency, str) else currency
    for column, kind in kinds.items():
        if kind == "trend":
            looks[column] = st.column_config.LineChartColumn(column, width="small", color=PLAIN)
        elif kind == "date":
            frame[column] = pd.to_datetime(frame[column])
            looks[column] = st.column_config.DateColumn(column, format="D MMM YYYY")
        else:
            frame[column] = pd.to_numeric(frame[column].map(lambda v: None if v is None else float(v)))
    style = frame.style
    up, down = UP_DOWN[theme()]
    plain = {"change": pct, "percent": "{:.1f}%".format, "number": "{:,.10g}".format}
    for column, kind in kinds.items():
        if kind in plain:
            style = style.format(plain[kind], subset=[column], na_rep="–")
        elif kind not in ("trend", "date"):
            write, places = (signed if kind.startswith("gain") else money), 0 if kind.endswith("0") else 2
            for unit in set(of_row):
                at = [i for i, c in zip(frame.index, of_row, strict=True) if c == unit]
                style = style.format(lambda v, write=write, unit=unit, places=places: write(v, unit, places=places),
                                     subset=pd.IndexSlice[at, [column]], na_rep="–")
        if kind.startswith("gain") or kind == "change":
            style = style.map(lambda v: f"color: {up if v > 0 else down}" if abs(v) >= 0.005 else "", subset=[column])
    more = {"hide_index": True, "placeholder": "–", **more, "column_config": {**looks, **more.get("column_config", {})}}
    if pick:
        ticked = st.dataframe(style, key=key, on_select="rerun", selection_mode="single-row", **more).selection.rows
        return ticked[0] if ticked and ticked[0] < len(frame) else None
    if not symbols:
        st.dataframe(style, key=key, **more)
        return None
    picked = st.dataframe(style, key=key, on_select="rerun", selection_mode="single-cell", **more)
    if picked.selection.cells and picked.selection.cells[0][1] != "Notice":  # that one is a link
        open_stock(symbols[picked.selection.cells[0][0]])
    return None


def event_table(rows: list[dict], held: dict, key: str) -> None:
    """What is coming up. US rows without an announced date say "around"."""
    shown = []
    for e in rows:
        d = date.fromisoformat(e["date"])
        units = held.get(e["symbol"])
        shown.append({"Day": f"{'around ' if e['kind'] == 'expected' else ''}{d:%a} {d.day} {d:%b}", "Name": e["name"],
                      "What": e["what"] + (f" (moved from {day(e['moved_from'])})" if e["moved_from"] else ""),
                      "For you, before tax": float(units) * e["amount"] if units and e["amount"] else None,
                      "Notice": e["url"]})
    if not any(r["For you, before tax"] for r in shown):
        for r in shown:
            del r["For you, before tax"]
    table(shown, {"For you, before tax": "money0"} if "For you, before tax" in shown[0] else {},
          symbols=[e["symbol"] for e in rows], key=key, column_config={
              "Day": st.column_config.TextColumn(width=130), "What": st.column_config.TextColumn(width="large"),
              "Notice": st.column_config.LinkColumn(display_text="Open", width=70)})


def trend(symbol: str) -> list[float]:
    """Closing prices of the last three months."""
    since = (datetime.now(INDIA).date() - timedelta(days=91)).isoformat()
    return [r["close"] for r in database.rows(
        "SELECT close FROM candles WHERE symbol = ? AND date >= ? ORDER BY date", (symbol, since))]


def track(low: float, high: float, now: float, ends: tuple[str, str], middle: str, *, yours: float | None = None,
          yours_word: str = "") -> None:
    """A line from low to high with a dot for where the price is, and a marigold mark for what the user paid."""
    def place(value: float) -> float:
        return min(max((value - low) / (high - low), 0), 1) * 100 if high > low else 50
    inside = yours is not None and low <= yours <= high  # a mark at the edge would show a price that was never paid
    mine = f'<span class="mark yours" style="left:{place(yours):.1f}%"></span>' if inside else ""
    word = f'<span class="{"yours-word" if inside else ""}">{escape(yours_word)}</span>' if yours_word else ""
    st.html(f'<div class="track {theme()}"><div class="bar">{mine}<span class="mark" style="left:{place(now):.1f}%">'
            f'</span></div><div class="ends"><span>{escape(ends[0])}</span><span><b>{escape(middle)}</b> {word}</span>'
            f"<span>{escape(ends[1])}</span></div></div>")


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


def show_news(items: list[dict], *, by_day: bool = False) -> None:
    today, last = datetime.now(INDIA).date(), None
    for n in items:
        at = datetime.fromisoformat(n["published_at"])
        that = (at if at.tzinfo else at.replace(tzinfo=UTC)).astimezone(INDIA).date()
        if by_day and that != last:
            st.subheader({today: "Today", today - timedelta(days=1): "Yesterday"}.get(that, day(that.isoformat())))
            last = that
        about = f" · {', '.join(n['symbols'])}" if n.get("symbols") else ""
        # The address is ours to trust only as a link, so anything that could end the link early is encoded.
        address = n["url"].replace("(", "%28").replace(")", "%29").replace(" ", "%20").replace(">", "%3E")
        time = moment(n["published_at"])
        with st.container(gap=None, key=f"story-{n['id']}"):
            st.markdown(f"[{text(n['title'])}]({address})" if address.startswith(("https://", "http://"))
                        else text(n["title"]))
            st.caption(f"{text(n['source'])} · {time.split(', ')[1] if by_day else time}{text(about)}")


def evidence_line(e: dict) -> None:
    at = e["time"] or ""
    at = "" if not at else day(at) if len(at) == 10 else moment(at)
    link = f" · [open original]({e['url']})" if (e["url"] or "").startswith(("https://", "http://")) else ""
    st.markdown(f"{text(_days(e['text']))}  \n:gray[{text(e['source'])}{', ' if at else ''}{at}]{link}")


def _days(words: str) -> str:
    return re.sub(r"\b\d{4}-\d\d-\d\d\b", lambda m: day(m[0]), words)


def show_answer(answer: dict) -> None:
    if answer.get("note"):
        st.markdown(answer["note"])
    if answer.get("strength"):
        st.markdown(f"**Evidence: {answer['strength']}** · {answer.get('strength_reason', '')}")
    if answer["written_by"] == "ai" or not answer["evidence"] or answer.get("strength") == "Unclear":
        st.markdown(text(_days(answer["text"])))
    else:
        st.caption("The local AI is off or its answer failed our checks, so here are the facts themselves.")
    if answer["evidence"]:
        with st.expander("Evidence", expanded=answer["written_by"] != "ai"):
            for e in answer["evidence"]:
                link = f" · [open original]({e['url']})" if e["url"] else ""
                at = e["time"] or ""
                at = "" if not at else day(at) if len(at) == 10 else moment(at)
                st.markdown(f"**{e['id']}** {text(_days(e['text']))}  \n:gray[{text(e['source'])}"
                            f"{', ' if at else ''}{at}]{link}")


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


RANGES = """body{display:flex;flex-direction:column;height:100vh} #c{flex:1;min-height:0}
#top{display:flex;flex-wrap:wrap;gap:4px 16px;align-items:start;padding-bottom:6px}
#r{display:flex;gap:4px;margin-left:auto}
#r button{font:inherit;font-size:14px;color:inherit;background:none;border:1px solid transparent;border-radius:6px;
  padding:1px 9px;cursor:pointer}
#r button:hover{border-color:var(--grid)} #r button[aria-pressed=true]{border-color:currentColor;font-weight:600}
#r button:focus-visible{outline:2px solid #6675ea;outline-offset:1px}"""
RANGE_SCRIPT = """
const ranges = (chart, first, last, chosen) => {
  const box = document.getElementById('r'), days = (new Date(last) - new Date(first)) / 864e5;
  const show = months => {
    const from = new Date(last); from.setMonth(from.getMonth() - months);
    if (months && from > new Date(first))
      chart.timeScale().setVisibleRange({from: from.toISOString().slice(0, 10), to: last});
    else chart.timeScale().fitContent();
    [...box.children].forEach(b => b.setAttribute('aria-pressed', b.dataset.m == months));
  };
  const all = [['1M', 1, '1 month'], ['6M', 6, '6 months'], ['1Y', 12, '1 year'], ['3Y', 36, '3 years']]
    .filter(r => days > r[1] * 31);
  if (!all.length) { chart.timeScale().fitContent(); return; }
  [...all, ['All', 0, 'Everything']].forEach(([word, months, title]) => {
    const b = document.createElement('button');
    b.textContent = word; b.dataset.m = months; b.title = title; b.onclick = () => show(months); box.append(b);
  });
  show(all.some(r => r[1] === chosen) ? chosen : 0);
};"""


def line_chart(lines: list[dict], *, unit: str, height: int = 340, ranges: bool = True) -> None:
    """Lines by day. Each is {name, color, points: [(date, value)], dashed}. The names above the chart show the values
    of the day under the pointer. `unit` is "₹" or "%"."""
    dark = theme() == "dark"
    ink, grid = ("#c9d1d9", "#2b3650") if dark else ("#3b4560", "#e8ebf3")
    series = [{"name": line["name"], "color": line["color"], "dashed": line.get("dashed", False),
               "data": [{"time": d, "value": v} for d, v in line["points"]]} for line in lines]
    payload = json.dumps({"series": series, "ink": ink, "grid": grid, "unit": unit}).replace("<", "\\u003c")
    html = f"""<style>{_font()}body{{margin:0;font:15px 'Anek Latin',system-ui,sans-serif;color:{ink}}}
#k{{display:flex;flex-wrap:wrap;gap:4px 22px;min-height:22px}}
#k i{{display:inline-block;width:18px;height:0;border-top:3px solid;margin-right:7px;vertical-align:middle}}
#k b{{font-weight:600;font-variant-numeric:tabular-nums}} :root{{--grid:{grid}}} {RANGES}</style>
<div id="top"><div id="k"></div><div id="r"></div></div>
<div id="c"></div>
<script>{LIBRARY.read_text(encoding="utf-8")}</script>
<script>
const d = {payload}, L = LightweightCharts, key = document.getElementById('k');
const show = v => d.unit === '%' ? (v > 0 ? '+' : '') + v.toFixed(1) + '%'
  : (v < 0 ? '-' : '') + '₹' + Math.abs(Math.round(v)).toLocaleString('en-IN');
const chart = L.createChart(document.getElementById('c'), {{autoSize: true,
  layout: {{background: {{color: 'transparent'}}, textColor: d.ink, attributionLogo: true,
    panes: {{separatorColor: d.grid}}, fontFamily: "'Anek Latin', system-ui, sans-serif"}},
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
  const on = p && p.time ? p.time : m.last ? m.last.time : '';
  day.textContent = on && new Date(on).toLocaleDateString('en-GB', {{day: 'numeric', month: 'short', year: 'numeric'}});
}});
read(null);
chart.subscribeCrosshairMove(read);
{RANGE_SCRIPT}
const every = d.series.flatMap(s => s.data.map(p => p.time)).sort();
{"ranges(chart, every[0], every.at(-1), 0)" if ranges else "chart.timeScale().fitContent()"};
</script>"""
    st.iframe(html, height=height + 40)


def chart_credit() -> None:
    st.caption("Charts by [TradingView Lightweight Charts™](https://www.tradingview.com/). Prices are from our own "
               "sources, not TradingView.")


def price_chart(bars: pd.DataFrame, *, style: str, overlays: list[str], panes: list[str],
                buy_price: float | None, height: int) -> None:
    """Candles or a line, with any number of indicators. Uses the bundled TradingView Lightweight Charts."""
    dark = theme() == "dark"
    ink, grid = ("#c9d1d9", "#2b3650") if dark else ("#3b4560", "#e8ebf3")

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
        series.append({"type": "Line", "pane": 0, "data": points("close"),
                       "options": {"color": PLAIN, "lineWidth": 2}})
    lines = {
        "EMA 20": [("ema_20", "#8a63d2")], "EMA 50": [("ema_50", "#3b9fd1")],
        "Bollinger Bands": [("bb_upper", "#7d8896"), ("bb_mid", "#a9b1bc"), ("bb_lower", "#7d8896")],
        "RSI": [("rsi_14", "#8a63d2")], "MACD": [("macd", "#3b9fd1"), ("macd_signal", "#8a63d2")],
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
    payload = json.dumps({"series": series, "buy": buy_price, "ink": ink, "grid": grid,
                          "mine": PALETTE[theme()][YOURS]}).replace("<", "\\u003c")
    html = f"""<style>{_font()}body{{margin:0;font:15px 'Anek Latin',system-ui,sans-serif;color:{ink}}}
:root{{--grid:{grid}}} #k{{font-variant-numeric:tabular-nums;min-height:24px}} {RANGES}</style>
<div id="top"><div id="k"></div><div id="r"></div></div>
<div id="c"></div><script>{LIBRARY.read_text(encoding="utf-8")}</script>
<script>
const d = {payload}, L = LightweightCharts;
const chart = L.createChart(document.getElementById('c'), {{autoSize: true,
  layout: {{background: {{color: 'transparent'}}, textColor: d.ink, attributionLogo: true,
    panes: {{separatorColor: d.grid}}, fontFamily: "'Anek Latin', system-ui, sans-serif"}},
  grid: {{vertLines: {{color: d.grid}}, horzLines: {{color: d.grid}}}},
  rightPriceScale: {{borderColor: d.grid}}, timeScale: {{borderColor: d.grid}}}});
d.series.forEach((s, i) => {{
  const added = chart.addSeries(L[s.type + 'Series'], s.options, s.pane);
  added.setData(s.data);
  (s.levels || []).forEach(price => added.createPriceLine(
    {{price, color: d.ink, lineWidth: 1, lineStyle: 2, axisLabelVisible: false, title: ''}}));
  if (i === 0 && d.buy) added.createPriceLine(
    {{price: d.buy, color: d.mine, lineWidth: 2, lineStyle: 2, axisLabelVisible: true, title: 'Your buy price'}});
}});
chart.panes().forEach((p, i) => p.setStretchFactor(i ? 1 : 3));
const bars = d.series[0].data, key = document.getElementById('k'), first = chart.panes()[0].getSeries()[0];
const read = p => {{
  const b = p && p.time ? p.seriesData.get(first) : bars.at(-1);
  if (!b) return;
  const n = v => v.toLocaleString('en-IN', {{minimumFractionDigits: 2, maximumFractionDigits: 2}});
  const on = new Date(b.time).toLocaleDateString('en-GB', {{day: 'numeric', month: 'short', year: 'numeric'}});
  key.textContent = on + '   ' + ('open' in b ? `Open ${{n(b.open)}}   High ${{n(b.high)}}   Low ${{n(b.low)}}   ` +
    `Close ${{n(b.close)}}` : n(b.value));
}};
key.style.whiteSpace = 'pre-wrap';
read(null);
chart.subscribeCrosshairMove(read);
{RANGE_SCRIPT}
ranges(chart, bars[0].time, bars.at(-1).time, 6);
</script>"""
    st.iframe(html, height=height + 40)
    chart_credit()
