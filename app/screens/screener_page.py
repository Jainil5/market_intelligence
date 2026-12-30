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
by_number, by_sector = st.columns(2)
chosen = by_number.multiselect("Filters", list(FIELDS), key="fields", format_func=label, placeholder="Add a filter")
sectors = by_sector.multiselect("Sectors", sorted({r["sector"] for r in database.rows(
    "SELECT DISTINCT sector FROM tracked WHERE market = ? AND sector != 'Index'", (code,))}), placeholder="All")
filters = {}
for name in chosen:
    text, low, high = st.columns([2, 1, 1], vertical_alignment="bottom")
    text.markdown(f"**{label(name)}**  \n:gray[{FIELDS[name].help}]")
    by = scale if name == "market_cap" else 1
    limits = [box.number_input(words, value=None, key=f"{side}-{name}", placeholder="any")
              for box, words, side in ((low, "At least", "low"), (high, "At most", "high"))]
    filters[name] = tuple(None if v is None else v * by for v in limits)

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
heads = {c: label(c) if FIELDS[c].unit == "money" else FIELDS[c].label for c in columns}
kinds = {c: "money0" if FIELDS[c].unit == "money" else "change" if c.startswith("change_") else
         "percent" if FIELDS[c].unit == "%" else "number" for c in columns}
rows = [{"Symbol": r["symbol"], "Name": r["name"], "Close": r["close"],
         **{heads[c]: None if pd.isna(r[c]) else round(r[c], 2) for c in columns}, "Sector": r["sector"]}
        for r in frame.to_dict("records")]
ui.table(rows, {"Close": "money", **{heads[c]: kinds[c] for c in columns}}, currency="INR" if code == "IN" else "USD",
         symbols=list(frame["symbol"]), key="matches",
         column_config={heads[c]: st.column_config.Column(help=FIELDS[c].help) for c in columns})
st.download_button("Save as CSV", frame.to_csv(index=False).encode("utf-8-sig"), f"screener-{code}.csv", "text/csv")
newest = max(r["date"] for r in result["stocks"])
st.caption(f"Click a row to open the stock. Closing prices up to {ui.day(newest)}. Company numbers are from each "
           "company's last yearly report. Yahoo Finance is an unofficial source, so check a number before "
           "relying on it.")
