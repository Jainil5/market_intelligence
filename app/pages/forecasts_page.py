import pandas as pd
import streamlit as st

from app import ui
from engine import database, forecasts, jobs

ui.page("Forecasts")
st.write("A model estimates each price 1 and 5 trading days ahead. Every estimate is saved, never edited, and "
         "checked against the real price later. The yardstick is the simplest guess: “the price will not change”.")
st.warning(forecasts.WARNING)

for kind, title, note in [
    ("live", "Real use", "Estimates made before the outcome was known."),
    ("backtest", "Test on unseen days", "Older days that were hidden from the model while it was trained."),
]:
    st.subheader(title)
    st.caption(note)
    for column, horizon in zip(st.columns(2), forecasts.HORIZONS, strict=True):
        r = forecasts.track_record(horizon, kind)
        column.markdown(f"**{horizon} trading day{'s' if horizon > 1 else ''} ahead: {r['verdict']}**")
        if r["forecasts"]:
            column.dataframe(pd.DataFrame([
                ("Estimates checked", f"{r['forecasts']:,}"),
                ("Average miss", f"{r['average_error_pct']:.2f}%"),
                ("Average miss if you assume no change", f"{r['no_change_error_pct']:.2f}%"),
                ("Got the direction right", f"{r['direction_right_pct']:.1f}%"),
                ("Direction right if you always say “up”", f"{r['always_up_right_pct']:.1f}%"),
                ("Real price was inside the likely range", f"{r['inside_range_pct']:.1f}% (aim: 80%)"),
            ], columns=["Measure", "Result"]), hide_index=True)

st.subheader("Latest estimates")
latest = database.rows("""SELECT p.*, i.name, i.currency FROM predictions p JOIN instruments i USING (symbol)
    WHERE kind = 'live' AND as_of = (SELECT MAX(as_of) FROM predictions q WHERE q.symbol = p.symbol
    AND q.kind = 'live' AND q.horizon = p.horizon) ORDER BY i.name, horizon""")
if latest:
    st.dataframe(pd.DataFrame([{
        "Name": p["name"], "Made on": p["as_of"], "Days ahead": p["horizon"],
        "Price then": ui.money(p["base_price"], p["currency"]),
        "Estimate": ui.money(p["predicted_price"], p["currency"]),
        "Likely range": f"{ui.money(p['low'], p['currency'])} to {ui.money(p['high'], p['currency'])}",
        "Real price": ui.money(p["actual_price"], p["currency"]) if p["actual_price"] else "not yet",
    } for p in latest]), hide_index=True)
else:
    st.info("No estimates yet. Download prices on the Data tab first, then press the button below.")
if st.button("Check old forecasts and make new ones"):
    try:
        jobs.start_forecasts()
    except database.AlreadyRunning:
        st.info("Forecasts are already being made.")
    else:
        st.success("Started. It takes a few minutes and needs Java 17 or newer. The Data tab shows when it is done.")
