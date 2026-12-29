import pandas as pd
import streamlit as st

from app import ui
from engine import config, database, screener
from engine.screener import EXAMPLES, FIELDS

SCALE = {"IN": (1e7, "₹ crore"), "US": (1e9, "$ billion")}
ALWAYS = ["market_cap", "pe_ratio", "change_1d_pct", "change_1mo_pct", "change_1y_pct"]

ui.page("Screener")
st.caption("Find stocks by their numbers. This lists what matches your filters. It is not a list of stocks to buy.")


def use_example() -> None:
    chosen = st.session_state["example"]
    if chosen:
        st.session_state["fields"] = list(EXAMPLES[chosen])
        for name, (low, high) in EXAMPLES[chosen].items():
            st.session_state[f"low-{name}"], st.session_state[f"high-{name}"] = low, high


def label(name: str) -> str:
    unit = {"%": "%", "x": "times", "": "", "money": SCALE[code][1]}[FIELDS[name].unit]
    return FIELDS[name].label + (f" ({unit})" if unit else "")


code = st.segmented_control("Market", list(SCALE), default="IN", required=True, format_func=config.MARKETS.get)
scale = SCALE[code][0]
st.pills("Start from an example", list(EXAMPLES), key="example", on_change=use_example)
chosen = st.multiselect("Filters", list(FIELDS), key="fields", format_func=label, placeholder="Add a filter")
filters = {}
for name in chosen:
    text, low, high = st.columns([2, 1, 1], vertical_alignment="bottom")
    text.markdown(f"**{label(name)}**  \n:gray[{FIELDS[name].help}]")
    by = scale if name == "market_cap" else 1
    limits = [box.number_input(words, value=None, key=f"{side}-{name}", placeholder="any")
              for box, words, side in ((low, "At least", "low"), (high, "At most", "high"))]
    filters[name] = tuple(None if v is None else v * by for v in limits)
sectors = st.multiselect("Sectors", sorted({r["sector"] for r in database.rows(
    "SELECT DISTINCT sector FROM tracked WHERE market = ? AND sector != 'Index'", (code,))}), placeholder="All")

try:
    result = screener.screen(code, filters, sectors, sort_by=chosen[0] if chosen else "market_cap")
except ValueError as e:
    st.error(str(e))
    st.stop()
if not result["searched"]:
    st.info("No prices saved yet. Open the Data tab and press “Download data”.")
    st.stop()
st.subheader(f"{result['matching']} of {result['searched']} stocks match")
if result["no_data"]:
    st.caption("Left out because we have no number for them: " + ", ".join(
        f"{count} for {FIELDS[name].label}" for name, count in result["no_data"].items()) + ".")
if not result["stocks"]:
    st.stop()

columns = [*chosen, *(c for c in ALWAYS if c not in chosen)]
frame = pd.DataFrame(result["stocks"])[["symbol", "name", "sector", "close", *columns]]
frame[columns] = frame[columns].astype(float)
frame["market_cap"] = (frame["market_cap"] / scale).round(0 if code == "IN" else 1)  # crore, or billions
places = {"%": "%.1f%%", "x": "%.2f", "": "%.1f", "money": "localized"}
shown = {c: st.column_config.NumberColumn(label(c) if FIELDS[c].unit == "money" else FIELDS[c].label,
                                          help=FIELDS[c].help, format=places[FIELDS[c].unit]) for c in columns}
shown |= {"symbol": "Symbol", "name": "Name", "sector": "Sector",
          "close": st.column_config.NumberColumn("Close", format="%.2f")}
picked = st.dataframe(frame, hide_index=True, on_select="rerun", selection_mode="single-row", key="matches",
                      column_config=shown)
rows = [r for r in picked.selection.rows if r < len(frame)]
chart, save, _ = st.columns([1, 1, 3])
if chart.button("Open stock", disabled=not rows, help="Tick a row first"):
    ui.open_stock(frame.iloc[rows[0]]["symbol"])
save.download_button("Save as CSV", frame.to_csv(index=False).encode("utf-8-sig"), f"screener-{code}.csv", "text/csv")
newest = max(r["date"] for r in result["stocks"])
st.caption(f"Closing prices up to {newest}. Company numbers are from each company's last yearly report. "
           "Yahoo Finance is an unofficial source, so check a number before relying on it.")
