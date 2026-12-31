import streamlit as st

from app import ui
from engine import alerts, database, notify
from leo import draft_alert

ui.page("Alerts")
st.caption("Alerts are checked while `mi worker` is running and the laptop is awake. Stock prices can be about "
           "15 minutes late.")
if message := st.session_state.pop("alert_message", None):
    st.success(message)

make, have = st.columns(2, gap="large")
with make:
    st.subheader("New alert")
    typed, form = st.tabs(["Type it", "Fill it in"])
    with typed:
        with st.form("sentence"):
            sentence = st.text_input("Tell me when…", placeholder="Reliance goes above 3000", max_chars=300)
            if st.form_submit_button("Read it"):
                st.session_state.pop("draft", None)
                try:
                    st.session_state["draft"] = draft_alert.draft(sentence)
                except ValueError as e:
                    st.error(str(e))
        if draft := st.session_state.get("draft"):
            st.markdown(f"**Is this right?** {ui.text(draft['text'])}")
            yes, no, _ = st.columns([2, 1, 2])
            if yes.button("Yes, save it", type="primary"):
                alerts.create(draft["symbol"], draft["condition"], draft["value"])
                del st.session_state["draft"]
                st.session_state["alert_message"] = "Alert saved."
                st.rerun()
            if no.button("No"):
                del st.session_state["draft"]
                st.rerun()
    with form:
        info = ui.pick_symbol()
        unit = info["currency"]
        labels = {"price_above": f"Price goes above ({unit})", "price_below": f"Price goes below ({unit})",
                  "rsi_above": "RSI goes above", "rsi_below": "RSI goes below",
                  "up_from_buy_price": "Up from my buy price by (%)",
                  "down_from_buy_price": "Down from my buy price by (%)"}
        condition = st.selectbox("When", list(labels), format_func=labels.get)
        value = st.text_input("Value")
        if st.button("Save alert"):
            try:
                alerts.create(info["symbol"], condition, value)
            except ValueError as e:
                st.error(str(e))
            else:
                st.session_state["alert_message"] = "Alert saved."
                st.rerun()
with have:
    st.subheader("Your alerts")
    saved = alerts.every()
    if not saved:
        st.write("None yet. Write one the way you would say it, such as “Reliance goes above 3000”.")
    for a in saved:
        words, pause, remove = st.columns([4, 1, 1], vertical_alignment="center")
        state = "Paused" if not a["active"] else "Waiting" if a["ready"] else "Fired, waits for the value to move back"
        last = f" · last fired {ui.moment(a['last_triggered'])}" if a["last_triggered"] else ""
        words.markdown(ui.text(a["text"]))
        words.caption(state + last)
        if pause.button("", icon=":material/pause:" if a["active"] else ":material/play_arrow:",
                        help="Pause" if a["active"] else "Resume", key=f"pause-{a['id']}"):
            alerts.set_active(a["id"], not a["active"])
            st.rerun()
        if remove.button("", icon=":material/delete:", help="Delete", key=f"delete-{a['id']}"):
            alerts.delete(a["id"])
            st.rerun()

st.subheader("Messages")
messages = notify.latest(20)
if not messages:
    st.write("Fired alerts, the morning brief, the weekly report and the monthly review will appear here.")
for n in messages:
    with st.expander(f"{ui.text(n['title'])} · {ui.moment(n['created_at'])}"):
        st.text(n["text"])
running = database.rows("SELECT value FROM settings WHERE key = 'worker_seen'")
st.caption(f"The worker last checked alerts at {ui.moment(running[0]['value'])}." if running
           else "The worker has not run yet. Start it with `mi worker`.")
