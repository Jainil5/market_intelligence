from datetime import date

import streamlit as st

from app import ui
from engine import database, indicators, market, replay

ui.page("Replay")
st.write(f"See an old chart up to one day, guess if the price is higher {replay.AHEAD} trading days later, then look.")
state = st.session_state


def begin(symbol: str, at: int, hidden: bool) -> None:
    state["replay"] = {"symbol": symbol, "at": at, "hidden": hidden, "guesses": []}


with st.expander("Choose a stock and a day", expanded="replay" not in state):
    left, right = st.columns([1, 1], gap="large", vertical_alignment="bottom")
    with left:
        info = ui.pick_symbol("RELIANCE")
    bars = market.candles(info["symbol"])
    last = replay.last_start(bars)
    if last < replay.SHOWN:
        right.info(f"Not enough saved prices for {info['symbol']}.")
    else:
        first_day, last_day = (date.fromisoformat(bars["date"].iloc[i]) for i in (replay.SHOWN, last))
        when = right.date_input("Start on", first_day, first_day, last_day, format="DD/MM/YYYY",
                                key=f"replay-day-{info['symbol']}")
        if right.button("Start here", type="primary"):
            begin(info["symbol"], int((bars["date"] <= when.isoformat()).sum()) - 1, False)
            st.rerun()
if st.button("Surprise me with a hidden stock", icon=":material/casino:"):
    try:
        begin(*replay.surprise(), True)
    except ValueError as e:
        st.info(f"{e}.")
    else:
        st.rerun()
if "replay" not in state:
    st.stop()

now = state["replay"]
info, bars, at = database.instrument(now["symbol"]), market.candles(now["symbol"]), now["at"]
if at >= len(bars):  # the saved prices were replaced by a shorter history
    del state["replay"]
    st.rerun()
if now["guesses"]:
    g = now["guesses"][-1]
    words = f"It {'rose' if g['rose'] else 'did not rise'}: {ui.pct(g['change_pct'])} in {replay.AHEAD} trading days."
    (st.success if g["right"] else st.error)(f"{'Right' if g['right'] else 'Wrong'}. {words}")
st.subheader("A hidden stock" if now["hidden"] else info["name"])
full = indicators.add_all(bars.iloc[:at + 1])  # only what was known that day
ui.price_chart(full.tail(250), style="Candles", overlays=["EMA 20", "EMA 50"], panes=["Volume"], buy_price=None,
               height=420)

more = at + replay.AHEAD < len(bars)
higher, lower, step, end = st.columns(4)
for column, word, up in ((higher, "Higher", True), (lower, "Not higher", False)):
    if column.button(f"{word} in {replay.AHEAD} days", disabled=not more, width="stretch", key=f"replay-{word}"):
        now["guesses"].append(replay.result(bars, at, up))
        now["at"] += replay.AHEAD
        st.rerun()
if step.button("Next day, no guess", disabled=at + 1 >= len(bars), width="stretch"):
    now["at"] += 1
    st.rerun()
if now["hidden"] and end.button("Show the name", width="stretch"):
    now["hidden"] = False
    st.rerun()
if not more:
    st.write("This is the end of the saved prices.")
if now["guesses"]:
    s = replay.score(now["guesses"])
    you, always = st.columns(2)
    you.metric("You were right", f"{s['right']} of {s['guesses']}")
    always.metric("Always saying “higher”", f"{s['always_higher']} of {s['guesses']}")
    if s["too_few"]:
        st.caption(f"Under {replay.FEW} guesses, a good score can easily be luck.")
st.caption("This is practice with old prices. Being good at it does not mean that you can tell what comes next.")
