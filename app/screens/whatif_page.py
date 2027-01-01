import streamlit as st

from app import ui
from engine import portfolio, whatif

ui.page("What if")
st.write("Choose a shock, and see what it might do to your holdings, going by how they moved in the past two years.")
held = [h for h in portfolio.summary()["holdings"] if h["value_inr"]]
if not held:
    st.write("Add your trades on the Portfolio tab first. This works on what you own.")
    st.stop()

OWN = "My own mix"
picked = st.pills("Start from an example", [*whatif.EXAMPLES, OWN], default=next(iter(whatif.EXAMPLES)), required=True,
                  key="whatif-example")
moves, stock, change = dict(whatif.EXAMPLES.get(picked, {})), None, 0
if picked == OWN:
    for column, (key, (name, low, high)) in zip(st.columns(4), whatif.FACTORS.items(), strict=True):
        moves[key] = column.number_input(f"{name}, %", low, high, 0, 5, key=f"whatif-{key}")
    left, right = st.columns([3, 1])
    names = {h["symbol"]: h["name"] for h in held}
    stock = left.selectbox("And one of your stocks by itself", [None, *names], key="whatif-stock",
                           format_func=lambda s: names.get(s, "None"))
    change = right.number_input("Its change, %", -100, 200, -30, 5, key="whatif-change", disabled=not stock)
    if not any(moves.values()) and not stock:
        st.write("Enter at least one change. A fall is a number below zero.")
        st.stop()
try:
    with st.spinner("Measuring how your holdings moved…"):
        r = whatif.build(moves, stock, change if stock else 0)
except ValueError as e:
    st.error(f"{e}.")
    st.stop()

if r["missing"]:
    st.warning(f"No price history for {', '.join(r['missing'])}, so it is not in the result. "
               "Press Download data on the Data page, then try again.")
with st.container(key="hero"):
    ui.hero(whatif.words(r), ui.signed(r["amount"], "INR", 0), ui.pct(r["change_pct"]), r["amount"],
            f"on holdings worth {ui.money(r['value'], 'INR', 0)}. An estimate from past habits, not a forecast")
if r["no_link"]:
    st.info(f"{', '.join(r['no_link'])}: none of your holdings has a clear link to this in the past two years. That "
            "does not mean it would have no effect.")

LINK = {"india": "Indian market", "us": "US market", "dollar": "dollar", "oil": "oil"}


def link(h: dict) -> str:
    return ", ".join(f"{LINK[k]} {v:+.1f}%" for k, v in h["links"].items())


st.subheader("Holding by holding")
ui.table([{"Name": h["name"], "Worth now": h["value"], "Might change": h["change_pct"], "In rupees": h["amount"],
           "Moved for each 1%": link(h),
           "Explained": "Not measured" if not h["measured"] else f"{h['explained_pct']:.0f}%"} for h in r["holdings"]],
         {"Worth now": "money0", "Might change": "change", "In rupees": "gain0"}, key="whatif-table",
         symbols=[h["symbol"] for h in r["holdings"]])
st.caption("“Moved for each 1%”: how far it usually moved in a week when that rose by 1%. “Explained”: how much of its "
           "ups and downs these links account for. The rest was its own, so a low number means a rough estimate.")
if r["assumed"]:
    st.caption(f"Too little history for {ui.text(', '.join(r['assumed']))}, so they move as much as their market here.")
if r["not_counted"]:
    st.caption(f"Without a price, so left out: {ui.text(', '.join(r['not_counted']))}.")
if r["funds_left_out"]:
    st.caption("Your mutual funds are not in this.")
for problem in r["problems"]:
    st.caption(ui.text(problem) + ".")
with st.expander("How this is worked out"):
    st.markdown("\n".join(f"- {n}" for n in r["notes"]))
