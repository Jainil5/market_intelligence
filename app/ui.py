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

from engine import config, database, download, funds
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
INK = {"light": "#121a33", "dark": "#161f3a"}  # the panel with the main figure is dark in both themes
STYLE = """<style>
.stMainBlockContainer {padding-top: 5rem; padding-bottom: 5rem; max-width: 1240px}
.stMainBlockContainer h1, .stMainBlockContainer h2 {letter-spacing: -.015em}
[data-testid=stMetricValue], .track, .hero, .row {font-variant-numeric: tabular-nums}
.stMainBlockContainer h3 {padding-top: 1.75rem} .stTabs h3 {padding-top: 1rem}
[data-testid=stMetricLabel] {color: var(--soft)}
[class*="st-key-story-"] {border-bottom: 1px solid var(--line); padding: .8rem 0}
[class*="st-key-story-"] a {text-decoration: none; font-weight: 500; line-height: 1.35; color: inherit}
[class*="st-key-story-"] a:hover {text-decoration: underline}
.track {margin: .35rem 0 .2rem; color: var(--soft); font-size: .92rem}
.track .bar {position: relative; height: 6px; border-radius: 3px; background: var(--line); margin: .6rem 8px}
.track .mark {position: absolute; top: 50%; width: 14px; height: 14px; border-radius: 50%;
  transform: translate(-50%, -50%); background: var(--ink)}
.track .mark.yours {background: var(--yours); width: 5px; height: 18px; border-radius: 2px}
.track .ends {display: flex; justify-content: space-between; gap: 1rem}
.track b {color: var(--ink); font-weight: 600}
.track .yours-word {color: var(--ink); border-left: 5px solid var(--yours); padding-left: 6px}

/* The panel with the main figure */
.st-key-hero {background: var(--panel); border-radius: 20px; padding: 2rem 2.25rem 1.5rem; gap: 1.25rem;
  --ink: #f2f4fb; --soft: #a9b3cc; --line: #34406a; --yours: #e0a02c; --up: #4fd0a8; --down: #ff938e; color: #f2f4fb}
.st-key-hero [data-testid=stCaptionContainer], .st-key-hero [data-testid=stCaptionContainer] * {
  color: var(--soft) !important; opacity: 1}
.hero {display: flex; flex-wrap: wrap; justify-content: space-between; align-items: flex-end; gap: 1.5rem 3rem}
.hero .name {color: var(--soft); font-size: 1.05rem}
.hero h1.name {color: var(--ink); font-size: 1.6rem; font-weight: 600; margin: 0; padding: 0; line-height: 1.25}
.hero .figure {font-size: clamp(2.7rem, 6.5vw, 4.4rem); font-weight: 500; line-height: 1.05; letter-spacing: -.03em;
  margin: .3rem 0 .45rem; color: var(--ink)}
.hero .move {font-size: 1.1rem; font-weight: 500} .hero .move span {color: var(--soft); font-weight: 400}
.hero dl {display: flex; flex-wrap: wrap; gap: 1rem 2.5rem; margin: 0 !important; padding: 0 !important}
.hero dt {color: var(--soft); font-size: .95rem; font-weight: 400}
.hero dd {margin: .1rem 0 0; font-size: 1.35rem; font-weight: 500; color: var(--ink)}
.hero dd small {font-size: .95rem; margin-left: .35rem}
.story {font-size: 1.12rem; line-height: 1.45; max-width: 46rem; color: var(--ink)}
.up {color: var(--up) !important} .down {color: var(--down) !important}

/* Lists. The whole row is a button, laid over it */
[class*="st-key-row-"] {position: relative; border-bottom: 1px solid var(--line); gap: 0}
[class*="st-key-row-"]:hover {background: var(--hover)}
[class*="st-key-row-"]:has(button:focus-visible) {outline: 2px solid var(--focus); outline-offset: 2px;
  border-radius: 8px}
[class*="st-key-row-"] > [data-testid=stElementContainer]:has(button) {position: absolute; inset: 0; width: 100%}
[class*="st-key-row-"] .stButton, [class*="st-key-row-"] .stButton button {width: 100%; height: 100%; min-height: 0}
[class*="st-key-row-"] .stButton button {opacity: 0; cursor: pointer}
[class*="st-key-list-"] {gap: 0}
.row {display: flex; align-items: center; gap: .9rem; min-height: 4.1rem; padding: .5rem .25rem; line-height: 1.3}
.row .tile {flex: none; width: 2.6rem; height: 2.6rem; border-radius: 10px; background: var(--tile); color: var(--soft);
  display: flex; flex-direction: column; align-items: center; justify-content: center; font-weight: 600;
  line-height: 1.05}
.row .tile small {font-size: .72rem; font-weight: 500} .row .tile.date {color: var(--ink); font-size: 1.1rem}
.row .who {flex: 1; min-width: 0} .row .who div {overflow: hidden; text-overflow: ellipsis; white-space: nowrap}
.row .who .main {font-weight: 500; color: var(--ink)} .row .under {color: var(--soft); font-size: .9rem}
.row .who.wrap div {white-space: normal}
.row img {flex: none; width: 84px; height: 30px} .row .worth {flex: none; text-align: right; min-width: 6rem}
.row .worth .main {font-weight: 500; font-size: 1.05rem; color: var(--ink)} .row .worth .under {font-weight: 500}
.row a {position: relative; z-index: 2; color: var(--link)}

/* Shares of a whole */
.shares {display: grid; grid-template-columns: minmax(8rem, 15rem) 1fr 3.5rem; gap: .7rem 1rem; align-items: center;
  font-variant-numeric: tabular-nums}
.shares i {display: block; height: 10px; border-radius: 0 4px 4px 0; background: var(--yours)}
.shares b {font-weight: 500; text-align: right}
@media (max-width: 640px) {
  .stMainBlockContainer {padding-top: 4.5rem}
  .st-key-hero {padding: 1.4rem 1.1rem 1rem; border-radius: 16px}
  .hero dl {gap: .9rem 1.8rem} .row img {width: 56px; height: 20px}
  .row .tile:not(.date) {display: none} .row .who div {white-space: normal}
  .shares {grid-template-columns: 7.5rem 1fr 3.2rem}
}
</style>"""
COLORS = {
    "light": "--ink:#141b30;--soft:#5b6680;--line:#e4e8f1;--yours:#b87a00;--tile:#f0f2f8;--hover:#f7f8fc;"
             "--up:#0f7a5c;--down:#c23b37;--focus:#3a4ac0;--link:#3a4ac0;",
    "dark": "--ink:#e9ecf5;--soft:#a3adc5;--line:#232d49;--yours:#d6951f;--tile:#1a233c;--hover:#131a2d;"
            "--up:#45c39d;--down:#f0827d;--focus:#7583f0;--link:#9aa5f7;"}


def theme() -> str:
    return "dark" if st.context.theme.type == "dark" else "light"


def page(title: str | None) -> None:
    """Start a screen. The Stock tab has no title here, because its title is the company."""
    if config.is_demo():
        from demo import seed
        if not database.rows("SELECT 1 FROM candles LIMIT 1"):
            seed.load()
    st.html(f"<style>:root {{{COLORS[theme()]}--panel:{INK[theme()]}}}</style>{STYLE}")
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
    more = {"hide_index": True, "row_height": 42, "placeholder": "–", **more,
            "column_config": {**looks, **more.get("column_config", {})}}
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


def hero(name: str, figure: str, move: str = "", change: float | None = None, note: str = "",
         facts: list[tuple[str, str, str, float | None]] = (), *, title: bool = False) -> None:
    """The main figure of a screen, inside `st.container(key="hero")`. Each fact is (label, value, small, sign)."""
    tone = lambda n: "" if n is None or abs(n) < 0.005 else "up" if n > 0 else "down"  # noqa: E731
    tag = "h1" if title else "div"
    listed = "".join(f'<div><dt>{escape(label)}</dt><dd>{escape(value)}<small class="{tone(sign)}">{escape(small)}'
                     "</small></dd></div>" for label, value, small, sign in facts)
    st.html(f'<div class="hero"><div><{tag} class="name">{escape(name)}</{tag}>'
            f'<div class="figure">{escape(figure)}</div>'
            f'<div class="move {tone(change)}">{escape(move)} <span>{escape(note)}</span></div></div>'
            f"<dl>{listed}</dl></div>")


def total_hero(w: dict) -> None:
    """The user's whole money. `w` is wealth.build()."""
    t, s, f = w["total"], w["shares"], w["mutual_funds"]
    profit = [("Paper profit", signed(t["paper_profit"], places=0), pct(t["paper_profit_pct"]), t["paper_profit"]),
              ("Booked profit" + (", shares" if f else ""), signed(t["booked_profit"], places=0), "", None)]
    if not f:
        hero("Portfolio value", money(t["value"], "INR", 0), signed(t["today_change"], places=0), t["today_change"],
             "in the latest session", profit)
        return
    parts = [("Mutual funds", money(f["value"], "INR", 0), "" if f["change"] is None else
              f"{signed(f['change'], places=0)} on {day(f['change_date'])}", f["change"])]
    if s["value"]:
        parts.insert(0, ("Shares", money(s["value"], "INR", 0),
                         f"{signed(s['today_change'], places=0)} in the latest session", s["today_change"]))
    hero("Portfolio value", money(t["value"], "INR", 0), signed(t["today_change"], places=0), t["today_change"],
         "in the newest prices", [*parts, *profit])


def shares_only() -> None:
    """Said on the tabs that look at trades in shares, when the user also has mutual funds."""
    if funds.holdings():
        st.caption("This is about your shares. Your mutual funds are not in it.")


def _spark(points: list[float]) -> str:
    """A small line, coloured by where it ended against where it began."""
    if len(points) < 2:
        return ""
    low, high = min(points), max(points)
    place = lambda v: 28 - (v - low) / (high - low) * 26 if high > low else 15  # noqa: E731
    path = " ".join(f"{i / (len(points) - 1) * 84:.1f},{place(v):.1f}" for i, v in enumerate(points))
    color = UP_DOWN[theme()][points[-1] < points[0]]
    # Streamlit removes drawings from HTML but keeps pictures, so the drawing is sent as one.
    drawing = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 84 30" width="84" height="30"><polyline '
               f'points="{path}" fill="none" stroke="{color}" stroke-width="1.6" stroke-linejoin="round"/></svg>')
    word = "up" if points[-1] >= points[0] else "down"
    return (f'<img alt="{word.capitalize()} over three months" src="data:image/svg+xml;base64,'
            f'{base64.b64encode(drawing.encode()).decode()}">')


def rows(items: list[dict], key: str) -> None:
    """A list of stocks; pressing one opens it. Each item has symbol and name, and may have under, spark, worth, change
    (the words) with sign, date (shown in place of the letters) and url (a link to the original notice)."""
    with st.container(key=f"list-{key}"):
        for n, r in enumerate(items):
            if when_ := r.get("date"):
                d = date.fromisoformat(when_)
                tile = f'<div class="tile date">{d.day}<small>{d:%b}</small></div>'
            else:
                tile = f'<div class="tile" aria-hidden="true">{escape(r["symbol"][:2])}</div>'
            sign = r.get("sign") or 0
            tone = "up" if sign > 0 else "down" if sign < 0 else ""
            worth = (f'<div class="worth"><div class="main">{escape(r["worth"])}</div><div class="under {tone}">'
                     f'{escape(r.get("change", ""))}</div></div>') if r.get("worth") else ""
            link = (f'<a href="{escape(r["url"])}" target="_blank" rel="noopener">Notice</a>'
                    if (r.get("url") or "").startswith("https://") else "")
            with st.container(key=f"row-{key}-{n}"):
                st.html(f'<div class="row">{tile}<div class="who {"wrap" if r.get("date") else ""}"><div class="main">'
                        f'{escape(r["name"])}</div><div class="under">{escape(r.get("under", ""))}</div></div>'
                        f'{_spark(r.get("spark", []))}{worth}{link}</div>')
                if st.button(f"Open {text(r['name'])}", key=f"open-{key}-{n}"):
                    open_stock(r["symbol"])


def shares(parts: list[tuple[str, float]]) -> None:
    """How a whole is divided, largest first. Percentages of the user's own money, so marigold."""
    top = max((p for _, p in parts), default=0) or 1
    st.html('<div class="shares">' + "".join(
        f'<span>{escape(name)}</span><i style="width:{pct_ / top * 100:.1f}%"></i><b>{pct_:.1f}%</b>'
        for name, pct_ in parts) + "</div>")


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
    st.html(f'<div class="track"><div class="bar">{mine}<span class="mark" style="left:{place(now):.1f}%">'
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
    st.markdown(f"{text(nice_days(e['text']))}  \n:gray[{text(e['source'])}{', ' if at else ''}{at}]{link}")


def nice_days(words: str) -> str:
    return re.sub(r"\b\d{4}-\d\d-\d\d\b", lambda m: day(m[0]), words)


def show_answer(answer: dict) -> None:
    if answer.get("note"):
        st.markdown(answer["note"])
    if answer.get("strength"):
        st.markdown(f"**Evidence: {answer['strength']}** · {answer.get('strength_reason', '')}")
    if answer["written_by"] == "ai" or not answer["evidence"] or answer.get("strength") == "Unclear":
        st.markdown(text(nice_days(answer["text"])))
    else:
        st.caption("The local AI is off or its answer failed our checks, so here are the facts themselves.")
    if answer["evidence"]:
        with st.expander("Evidence", expanded=answer["written_by"] != "ai"):
            for e in answer["evidence"]:
                link = f" · [open original]({e['url']})" if e["url"] else ""
                at = e["time"] or ""
                at = "" if not at else day(at) if len(at) == 10 else moment(at)
                st.markdown(f"**{e['id']}** {text(nice_days(e['text']))}  \n:gray[{text(e['source'])}"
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


def _chart_ink() -> tuple[str, str]:
    """Text and grid colours inside a chart."""
    return ("#b3bcd2", "#1f2944") if theme() == "dark" else ("#4a556f", "#eceff6")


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
#r button{font:inherit;font-size:14px;color:inherit;background:none;border:1px solid transparent;border-radius:8px;
  padding:3px 11px;cursor:pointer}
#r button:hover{border-color:var(--grid)} #r button[aria-pressed=true]{background:var(--grid);font-weight:600}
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


def line_chart(lines: list[dict], *, unit: str, height: int = 340, ranges: bool = True, panel: bool = False) -> None:
    """Lines by day. Each is {name, color, points: [(date, value)], dashed}. The names above the chart show the values
    of the day under the pointer. `unit` is "₹", "$" or "%". With `panel` it sits on the dark panel. A line with
    `fill` is shaded below."""
    ink, grid = ("#b9c2d9", "#2a355a") if panel else _chart_ink()
    series = [{"name": line["name"], "color": line["color"], "dashed": line.get("dashed", False),
               "fill": line.get("fill", False),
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
  : (v < 0 ? '-' : '') + d.unit +
    Math.abs(Math.round(v)).toLocaleString(d.unit === '₹' ? 'en-IN' : 'en-US');
const chart = L.createChart(document.getElementById('c'), {{autoSize: true,
  layout: {{background: {{color: 'transparent'}}, textColor: d.ink, attributionLogo: true,
    panes: {{separatorColor: d.grid}}, fontFamily: "'Anek Latin', system-ui, sans-serif"}},
  localization: {{priceFormatter: show}}, crosshair: {{horzLine: {{visible: false}}}},
  handleScroll: false, handleScale: false,
  grid: {{vertLines: {{visible: false}}, horzLines: {{color: d.grid}}}},
  rightPriceScale: {{borderVisible: false}}, timeScale: {{minBarSpacing: 0.05, borderColor: d.grid}}}});
const day = document.createElement('span'), made = d.series.map(s => {{
  const line = chart.addSeries(s.fill ? L.AreaSeries : L.LineSeries, {{color: s.color, lineColor: s.color,
    topColor: s.color + '55', bottomColor: s.color + '00', lineWidth: s.fill ? 3 : 2, lineStyle: s.dashed ? 2 : 0,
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
    ink, grid = _chart_ink()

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
  grid: {{vertLines: {{visible: false}}, horzLines: {{color: d.grid}}}},
  rightPriceScale: {{borderVisible: false}}, timeScale: {{borderColor: d.grid}}}});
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
