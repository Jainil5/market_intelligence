import time

import streamlit as st

from app import ui
from engine import holdings_research, portfolio, research
from engine.text import moved
from leo import leo

ui.page("My companies")
st.write("Everything you own, looked at together: what changed, what your companies share, and why you own each one.")
owned = portfolio.owned_symbols()
if not owned:
    st.write("Add your trades on the Portfolio tab, and your companies show up here.")
    st.stop()

key = (tuple(owned), int(time.time()) // 300)  # comparing with every company takes seconds, so keep it five minutes
if (kept := st.session_state.get("my-companies")) is None or kept[0] != key:
    with st.spinner("Reading reports, notices and prices…"):
        kept = st.session_state["my-companies"] = (key, holdings_research.build(remember=True))
r = kept[1]
companies = r["companies"]
if not companies:
    st.write(f"You own {', '.join(r['left_out'])}. There is no company behind it, so there is nothing to show here.")
    st.stop()


def profit(quarter: dict | None) -> str:
    if not quarter or not (p := quarter["profit"]):
        return "–"
    if p["now"] < 0:
        return "Loss"
    return "Profit after a loss" if p["change_pct"] is None else moved(p["change_pct"]).capitalize()


def point(word: str, p: dict) -> str:
    return f"- **{word}{p['side']} it:** {ui.text(ui.nice_days(p['text']))}"


st.subheader("What changed")
for c in r["changed"]:
    with st.container(border=True):
        name, button = st.columns([5, 1], vertical_alignment="center")
        share = f", {c['share_pct']:.0f}% of {r['share_of']}" if c["share_pct"] is not None else ""
        name.markdown(f"**{ui.text(c['name'])}**{share}  \n:gray[Since you looked on "
                      f"{ui.day(c['since_last']['day'])}]")
        if button.button("Open", key=f"changed-{c['symbol']}", width="stretch"):
            ui.open_stock(c["symbol"])
        st.markdown("\n".join([*(point("New, ", p) for p in c["since_last"]["new"]),
                               *(point("No longer true, ", p) for p in c["since_last"]["gone"])]))
if len(r["first_look"]) == len(companies):
    st.write("This is your first look, so there is nothing to compare with yet. From tomorrow, new facts and facts "
             "that are no longer true show up here.")
elif not r["changed"]:
    st.write("Nothing changed at your companies since you last looked.")
elif r["first_look"]:
    st.caption(f"First look, so nothing to compare with: {', '.join(r['first_look'])}.")

st.subheader("What they share")
if not r["shared"]:
    st.write("No problem on our list is found at two or more of your companies.")
for t in r["shared"]:
    share = f", {t['share_pct']:.0f}% of {r['share_of']}" if t["share_pct"] else ""
    with st.expander(f"**{t['label']}:** {len(t['companies'])} of {len(companies)} companies{share}"):
        for c in t["companies"]:
            st.markdown(f"- **{ui.text(c['name'])}:** {ui.text(ui.nice_days(c['text']))}")

st.subheader("Your companies")
ui.table([{
    "Name": c["name"], "Share": c["share_pct"], "Profit, newest quarter": profit(c["quarter"]),
    "Quarter to": ui.day(c["quarter"]["end"]) if c["quarter"] else "–",
    "Next results": "–" if not (n := c["next_results"]) else ui.day(n["date"]) if n["sure"] else
    f"About {ui.day(n['date'])}", "Your reason": "Written" if c["reason"] else "Not yet"} for c in companies],
    {"Share": "percent"}, key="my-companies-all", symbols=[c["symbol"] for c in companies])
st.caption(f"Share is the part of {r['share_of']} by value. Profit is compared with the same quarter a year before. "
           "Press a row to open the stock.")

st.subheader("Your reasons")
if message := st.session_state.pop("reason-saved", None):
    st.success(message)
for c in (c for c in companies if c["reason"]):
    with st.expander(f"**{c['name']}**"):
        st.markdown("> " + ui.text(c["reason"]).replace("\n", "\n> "))
        for side in ("for", "against"):
            if c[side]:
                st.markdown(f"**Weightiest fact {side} it:** {ui.text(ui.nice_days(c[side][0]['text']))}")
            else:
                st.markdown(f"**{side.capitalize()} it:** none of our rules found anything.")
        st.write("Is your reason still true?")
names = {c["symbol"]: c["name"] for c in companies}
if r["no_reason"]:
    st.write(f"{len(r['no_reason'])} of {len(companies)} have no reason yet. Writing one down makes it easier to judge "
             "new facts calmly later.")
order = [*r["no_reason"], *(s for s in names if s not in r["no_reason"])]
symbol = st.selectbox("Write or change a reason", order, format_func=names.get, key="reason-pick")
with st.form("my-reason", border=False):
    words = st.text_area(f"Why do you own {names[symbol]}?", research.reason(symbol), max_chars=2000,
                         key=f"reason-{symbol}", help="Kept on this computer and in your backups.",
                         placeholder="What has to stay true for this to be a good business to own?")
    if st.form_submit_button("Save reason"):
        research.save_reason(symbol, words)
        for old in ("my-companies", "research", "reason-pick"):
            st.session_state.pop(old, None)
        st.session_state["reason-saved"] = f"Saved for {names[symbol]}."
        st.rerun()

if st.button("Let Leo sum it up", icon=":material/forum:", type="primary", key="companies-ask"):
    with st.spinner("Leo is reading…"):
        st.session_state["companies-said"] = (r["day"], leo.my_companies())
if (said := st.session_state.get("companies-said")) and said[0] == r["day"]:
    ui.show_answer(said[1])

for words, those in (("No recent company numbers", r["no_numbers"]), ("No price yet, so no share", r["no_price"]),
                     ("Left out, as there is no company behind it", r["left_out"])):
    if those:
        st.caption(f"{words}: {ui.text(', '.join(those))}.")
with st.expander("How this is worked out"):
    st.markdown("\n".join(f"- {n}" for n in [*r["notes"], *research.NOTES]))
st.caption("Facts for you to weigh. It is not advice.")
