import pandas as pd
import streamlit as st

from app import ui
from engine import compare, database

ui.page("Compare")
st.write("See how up to five stocks, indices or coins moved over the same time.")
listed = {i["symbol"]: i["name"] for i in database.search(limit=10_000)}
chosen = st.multiselect("Compare", list(listed), default=["NIFTY50", "RELIANCE", "HDFCBANK"], key="compare",
                        max_selections=compare.MOST, format_func=lambda s: f"{s} ({listed[s]})")
length = st.segmented_control("Over", list(compare.PERIODS), default="1 year", required=True)
if not chosen:
    st.info("Choose something to compare.")
    st.stop()
found = compare.compare(chosen, compare.PERIODS[length])
if found["no_prices"]:
    st.warning(f"No prices saved for {', '.join(found['no_prices'])}. Open the Data tab, or open it once on the Stock "
               "tab.")
if not found["rows"]:
    st.stop()
# A colour stays with its stock when another one is taken out. The Nifty 50 always keeps its own.
kept = {s: c for s, c in st.session_state.get("compare-colors", {}).items() if s in chosen}
if "NIFTY50" in chosen:
    kept["NIFTY50"] = ui.NIFTY
free = [n for n in (2, 3, 4, 0, 1) if n not in kept.values()]
for s in chosen:
    if s not in kept:
        kept[s] = free.pop(0)
st.session_state["compare-colors"] = kept
colors = ui.PALETTE[ui.theme()]
ui.line_chart([{"name": line["symbol"], "color": colors[kept[line["symbol"]]],
                "points": [(p["date"], p["change_pct"]) for p in line["points"]]} for line in found["lines"]],
              unit="%", ranges=False)
st.caption(f"Change since {ui.day(found['since'])}, the first day all of them have a price. Each is in its own "
           "currency, and dividends are not included.")
ui.table([{
    "Name": r["name"], "Change": r["change_pct"], "Biggest fall from a high": r["biggest_fall_pct"],
    "Usual daily move": r["usual_daily_move_pct"]} for r in found["rows"]],
    {"Change": "change", "Biggest fall from a high": "percent", "Usual daily move": "percent"},
    symbols=[r["symbol"] for r in found["rows"]], key="compare-rows")
if len(found["together"]) > 1:
    st.subheader("Do they move together?")
    st.dataframe(pd.DataFrame(found["together"]).rename_axis("Symbol"),
                 column_config={s: st.column_config.NumberColumn(format="%.2f") for s in found["together"]})
    st.caption("From weekly moves. 1 means they always move together, 0 means no link, and −1 means opposite ways.")
ui.chart_credit()
