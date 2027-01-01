from datetime import date, timedelta

import streamlit as st

from app import ui
from engine import config, events

ui.page("Calendar")
st.write("Results, board meetings, dividends, bonuses and splits that companies have announced.")
mine = events.mine()
which, length = st.columns([3, 2], vertical_alignment="bottom")
scope = which.segmented_control("Show", ["What I own or watch", *(config.MARKETS[m] for m in ("IN", "US"))],
                                default="What I own or watch" if mine else config.MARKETS["IN"], required=True)
ahead = length.segmented_control("Look ahead", [14, 30, 90], default=30, required=True,
                                 format_func=lambda n: f"{n} days")
kinds = st.pills("Only", list(events.KINDS), selection_mode="multi", format_func=events.KINDS.get)

held = events.holdings()
found = [e for e in events.upcoming(mine if scope == "What I own or watch" else None, ahead)
         if (not kinds or e["kind"] in kinds) and scope in ("What I own or watch", config.MARKETS[e["market"]])]
today = events.today()
weeks: dict[date, list[dict]] = {}
for e in found:
    d = date.fromisoformat(e["date"])
    weeks.setdefault(d - timedelta(days=d.weekday()), []).append(e)
for monday, rows in weeks.items():
    away = (monday - (today - timedelta(days=today.weekday()))).days // 7
    st.subheader({0: "This week", 1: "Next week"}.get(away, f"Week of {ui.day(monday.isoformat())}"))
    ui.event_table(rows, held, key=f"calendar-{monday}-{scope}")
if not found:
    st.write("Nothing announced for these days." if events.read_up_to() or config.is_demo() else
             "No notices saved yet. Open the Data tab and press “Download data”.")
if up_to := events.read_up_to():
    st.caption(f"From NSE's notices up to {ui.day(up_to)}, and BSE's since. Companies can move a date. "
               "For a dividend, bonus or split, the day shown is the ex-date: it goes to people "
               "who held the share before that day. A dividend is usually paid a few weeks later.")
st.caption("US companies have no official list of future dates. “Around” is the same week as last year, not an "
           "announced date. US dividends are not listed.")
