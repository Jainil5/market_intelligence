import streamlit as st

from app import ui
from engine import events, research, results_day
from leo import leo

ui.page("Results")
st.write("What the newest quarterly results say, and what they changed.")
mine = results_day.companies(events.mine())
with st.spinner("Reading results…"):
    found = results_day.recent()
    waiting = results_day.waiting()

for w in waiting:
    st.info(f"{w['name']} gave its results on {ui.day(w['day'])}. The figures are not here yet. "
            f"[Open the notice]({w['url']})", icon=":material/hourglass_top:")
if not mine:
    st.write("Add a stock to your portfolio or press Watch on a stock, and its results show up here.")
if found:
    rows = []
    for r in found:
        said, m = r["announced"], r["reaction"]
        change = lambda what, r=r: r[what] and r[what]["change_pct"]  # noqa: E731
        rows.append({"Name": r["name"], "Quarter to": ui.day(r["end"]),
                     "Came out": ui.day(said["day"]) if said else "–",
                     "Revenue": change("revenue"), "Net profit": change("profit"),
                     "Share price after": m and m["change_pct"]})
    ui.table(rows, {"Revenue": "change", "Net profit": "change", "Share price after": "change"}, key="results-all",
             symbols=[r["symbol"] for r in found])
    st.caption("Revenue and profit are compared with the same quarter a year before.")

known = {r["symbol"]: r for r in found}
start = st.session_state.get("results-pick") or next(iter(known), None)
info = ui.pick_symbol(start or "RELIANCE") if not known else None
symbol = info["symbol"] if info else st.selectbox("Read the results of", list(known), key="results-pick",
                                                  format_func=lambda s: known[s]["name"])
if info and (info["market"] == "CRYPTO" or info["sector"] == "Index"):
    st.write("There is no company behind this, so it has no results.")
    st.stop()
r = known.get(symbol) or results_day.build(symbol)
if not r:
    st.write("No quarterly figures are saved for this company. Open the Data tab and press “Download data”.")
    st.stop()

unit = r["currency"]
big = lambda v: "–" if v is None else research.big(v, unit)  # noqa: E731
st.subheader(f"{r['name']}, quarter to {ui.day(r['end'])}")
said = r["announced"]
source = f"[{r['source']}]({r['url']})" if r["url"] else r["source"]
st.caption((f"Came out on {ui.day(said['day'])}. " if said else "The day it came out is not saved. ")
           + f"From {source}." + (" These figures are for the parent company alone." if r["group"] is False else ""))
cells = st.columns(4)
for cell, (word, line) in zip(cells, (("Revenue", r["revenue"]), ("Net profit", r["profit"])), strict=False):
    if line:
        change = line["change_pct"]
        cell.metric(word, big(line["now"]), None if change is None else f"{change:+.1f}% on a year before")
m = r["margin_pct"]
if m["now"] is not None:
    cells[2].metric("Profit from each 100 of revenue", f"{m['now']:.1f}", None if m["year_before"] is None else
                    f"{m['now'] - m['year_before']:+.1f} on a year before")
if move := r["reaction"]:
    when = "the first session" if move["sessions"] == 1 else "two sessions"
    cells[3].metric(f"Share price in {when}", f"{move['change_pct']:+.1f}%",
                    None if move["index_pct"] is None else f"{move['index']}: {move['index_pct']:+.1f}%",
                    delta_color="off", delta_arrow="off",
                    help=None if move["usual_pct"] is None else f"Usual for it is about {move['usual_pct']:.1f}% up or "
                         "down in that time.")
elif said:
    cells[3].metric("Share price after", "Not yet", help="It is shown once the next session is over.")

rows = [{"What": word, "This quarter": big(x["now"]), "A year before": big(x["year_before"]),
         "Quarter before": big(x["quarter_before"])} for word, x in 
        (("Revenue", r["revenue"]), ("Net profit", r["profit"])) if x]
percent = lambda v: "–" if v is None else f"{v:.1f}%"  # noqa: E731
if m["now"] is not None:
    rows.append({"What": "Profit margin", "This quarter": percent(m["now"]), "A year before": percent(m["year_before"]),
                 "Quarter before": percent(m["quarter_before"])})
ui.table(rows, {}, key="results-lines")
st.caption("Many businesses sell more in some seasons, so the quarter a year before is the fairer comparison.")
if r["one_time"]:
    word = "gain" if r["one_time"] > 0 else "cost"
    st.warning(f"This includes a one-time {word} of {big(abs(r['one_time']))} before tax. It will not come again every "
               "quarter.")
elif not r["one_time_known"]:
    st.caption("Whether a one-time gain or cost is in here is not known, because this source does not say.")

if c := r["changed"]:
    st.subheader("What these results changed")
    if not c["new"] and not c["gone"]:
        st.write("No point for or against the company was added or ended.")
    for word, points in (("New", c["new"]), ("No longer true", c["gone"])):
        for p in points:
            st.markdown(f"- **{word}, {p['side']} it:** {ui.text(ui.nice_days(p['text']))}")
    if c["same"]:
        with st.expander(f"Still true: {len(c['same'])}"):
            for p in c["same"]:
                st.markdown(f"- {p['side'].capitalize()} it: {ui.text(ui.nice_days(p['text']))}")

st.subheader("Your own reason")
if r["reason"]:
    st.markdown("> " + ui.text(r["reason"]).replace("\n", "\n> "))
    st.write("Do the numbers above support it, speak against it, or say nothing about it?")
else:
    st.write("You have not written down why you own or watch it. You can do that on the Research tab of the stock.")
if st.button("Let Leo explain these results", icon=":material/forum:", type="primary", key="results-ask"):
    with st.spinner("Leo is reading…"):
        st.session_state["results-said"] = (results_day.key(r), leo.results(symbol))
answer = st.session_state.get("results-said")
if answer and answer[0] == results_day.key(r):
    ui.show_answer(answer[1])
if st.button("Open the stock", key="results-open"):
    ui.open_stock(symbol)
for note in r["notes"]:
    st.caption(ui.text(ui.nice_days(note)))
st.caption("Results are one quarter, not the whole story. This is not advice.")
