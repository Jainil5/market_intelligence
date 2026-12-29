import pandas as pd
import streamlit as st

from app import ui
from engine import database, forecasts, jobs

ui.page("Forecasts")
st.write("A model estimates each price 1 and 5 trading days ahead. Every estimate is saved, never edited, and "
         "checked against the real price later. The yardstick is the simplest guess: “the price will not change”.")
st.warning(forecasts.WARNING)

MEASURES = {"Estimates checked": lambda r: f"{r['forecasts']:,}",
            "Average miss": lambda r: f"{r['average_error_pct']:.2f}%",
            "Average miss if you assume no change": lambda r: f"{r['no_change_error_pct']:.2f}%",
            "Got the direction right": lambda r: f"{r['direction_right_pct']:.1f}%",
            "Direction right if you always say “up”": lambda r: f"{r['always_up_right_pct']:.1f}%",
            "Real price was inside the likely range (aim: 80%)": lambda r: f"{r['inside_range_pct']:.1f}%"}


def ahead(days: int) -> str:
    return f"{days} trading day{'s' if days > 1 else ''} ahead"


for kind, title, note in [
    ("live", "Was it right in real use?", "Estimates made before the outcome was known."),
    ("backtest", "Was it right on unseen days?", "Older days that were hidden from the model while it was trained."),
]:
    st.subheader(title)
    st.caption(note)
    records = {h: forecasts.track_record(h, kind) for h in forecasts.HORIZONS}
    verdicts = {r["verdict"] for r in records.values()}
    st.markdown(f"**{verdicts.pop()}**" if len(verdicts) == 1 else
                "  \n".join(f"**{ahead(h)}: {r['verdict']}**" for h, r in records.items()))
    if any(r["forecasts"] for r in records.values()):
        st.dataframe(pd.DataFrame([{"Measure": name, **{ahead(h): show(r) if r["forecasts"] else "–"
                                                        for h, r in records.items()}}
                                   for name, show in MEASURES.items()]), hide_index=True, column_config={
            ahead(h): st.column_config.TextColumn(alignment="right") for h in records})

st.subheader("Latest estimates")
days = st.segmented_control("Look ahead", forecasts.HORIZONS, default=forecasts.HORIZONS[0], required=True,
                            format_func=ahead, label_visibility="collapsed")
latest = database.rows("""SELECT p.*, i.name, i.currency FROM predictions p JOIN instruments i USING (symbol)
    WHERE kind = 'live' AND horizon = ? AND as_of = (SELECT MAX(as_of) FROM predictions q WHERE q.symbol = p.symbol
    AND q.kind = 'live' AND q.horizon = p.horizon) ORDER BY i.name""", (days,))
if latest:
    ui.table([{
        "Name": p["name"], "Made on": p["as_of"], "Price then": p["base_price"], "Estimate": p["predicted_price"],
        "Change": (p["predicted_price"] / p["base_price"] - 1) * 100, "Likely low": p["low"], "Likely high": p["high"],
        "Real price": p["actual_price"]} for p in latest],
        {"Made on": "date", "Price then": "money", "Estimate": "money", "Change": "change", "Likely low": "money",
         "Likely high": "money", "Real price": "money"}, currency=[p["currency"] for p in latest],
        symbols=[p["symbol"] for p in latest], key=f"estimates-{days}")
    st.caption("“–” means the day has not come yet. Click a row to open the stock.")
else:
    st.info("No estimates yet. Download prices on the Data tab first, then press the button below.")
if st.button("Check old forecasts and make new ones"):
    try:
        jobs.start_forecasts()
    except database.AlreadyRunning:
        st.info("Forecasts are already being made.")
    else:
        st.success("Started. It takes a few minutes and needs Java 17 or newer. The Data tab shows when it is done.")
