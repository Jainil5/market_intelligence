import streamlit as st

from app import ui
from engine import config
from leo import detective

ui.page("Detective")
st.write("Stocks that moved far more than they usually do, and what was filed or reported at the same time.")
where, whose = st.columns([1, 2], vertical_alignment="bottom")
code = where.segmented_control("Market", detective.MARKETS, default="IN", required=True,
                               format_func=config.MARKETS.get)
only_mine = whose.toggle("Only what I own or watch")
with st.spinner("Looking for unusual moves…"):
    found = detective.cases(code, back=10)
if not found["days"]:
    st.info("Not enough prices saved yet. Open the Data tab and press “Download data”.")
    st.stop()
shown = [c for c in found["cases"] if c["mine"] or not only_mine]
counts = {d: sum(c["date"] == d for c in shown) for d in found["days"]}
day = st.selectbox("Day", found["days"], format_func=lambda d: f"{ui.day(d)}: {counts[d] or 'no'} unusual "
                   f"move{'' if counts[d] == 1 else 's'}", width=360)
cases = [c for c in shown if c["date"] == day]
if not cases:
    st.write("Nothing unusual that day.")
up, down = ui.UP_DOWN[ui.theme()]
for c in cases:
    with st.container(border=True):
        row = st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center")
        whose = " (own or watch)" if c["mine"] else ""
        if row.button(f"**{ui.text(c['name'])}**{whose}", key=f"open-{c['symbol']}", type="tertiary",
                      icon=":material/candlestick_chart:", help="Open this stock"):
            ui.open_stock(c["symbol"])
        row.html(f'<div style="font-size:1.25rem;font-weight:600;font-variant-numeric:tabular-nums;'
                 f'color:{up if c["change_pct"] > 0 else down}">{ui.pct(c["change_pct"])}</div>', width="content")
        volume = f", volume {c['volume_ratio']:g} times usual" if c["volume_ratio"] else ""
        st.caption(ui.text(f"{c['times_usual']:g} times its usual daily move{volume}. The typical stock: "
                           f"{ui.pct(c['market_change_pct'])}. {c['sector']}."))
        if c["evidence"]:
            st.markdown("**Filed or reported around the same time**", help=c["reason"])
            for e in c["evidence"]:
                ui.evidence_line(e)
        else:
            st.markdown(ui.text(c["reason"]))
st.caption(f"Unusual means at least {detective.TIMES_USUAL} times the stock's usual daily move over 60 days, and at "
           f"least {detective.AT_LEAST_PCT}%, after taking out what the market did. News at the same time is a clue, "
           "not proof.")
