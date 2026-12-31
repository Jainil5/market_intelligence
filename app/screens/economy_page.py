import pandas as pd
import streamlit as st

from app import ui
from engine import outside

ui.page("Economy")
st.write("Things outside companies that can move share prices.")
with st.spinner("Fetching the newest figures…"):
    found = outside.economy()

if found["numbers"]:
    rows = []
    for n in found["numbers"]:
        row = {"What": n["name"], "Now": outside.show(n, n["now"])}
        for word, key in (("A month ago", "month"), ("A year ago", "year")):
            row[word] = "–" if n[key] is None else outside.show(n, n[key])
        rows.append(row)
    st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch", height="content")
    st.caption(f"From Yahoo Finance, {ui.day(max(n['date'] for n in found['numbers']))}. ")
    st.subheader("What they can mean")
    st.markdown("\n".join(f"- **{ui.text(n['name'])}**: {ui.text(n['meaning'])}" for n in found["numbers"]))
    st.caption("These are tendencies from the past, not rules.")
if found["bets"]:
    st.subheader("What people bet will happen")
    st.write("On Polymarket, people bet money on events. The odds show what they expect as a group. They can be "
             "wrong, and this app never places a bet. 25 bps is a quarter of a percentage point.")
    for left, right in zip(found["bets"][::2], [*found["bets"][1::2], None], strict=False):
        for column, bet in zip(st.columns(2, gap="large"), (left, right), strict=True):
            if bet:
                with column:
                    st.markdown(f"**{ui.text(bet['title'])}**")
                    for answer, percent in bet["answers"]:
                        st.progress(min(max(percent / 100, 0), 1), f"{ui.text(answer)}: {outside.chance(percent)}")
                    st.caption(f"Ends {ui.day(bet['ends'])}. \\${bet['volume'] / 1e6:,.2f} million bet, as of "
                               f"{ui.moment(bet['at'])}.")
for problem in found["problems"]:
    st.caption(ui.text(problem) + ".")
