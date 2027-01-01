import streamlit as st

from app import ui
from engine import database, events, research
from leo import client, investigate, tasks

ui.page("Investigate")
st.write("Give Leo a question to look into. It decides what to look up, step by step, and writes down what it found.")
ai = client.status()
if not ai["ready"]:
    st.caption(f"{ai['hint']} Fixed rules choose the steps for now, and the report is a "
               "list of facts.")


def show(report: dict, key: str) -> None:
    st.markdown(f"#### {ui.text(report['question'])}")
    st.caption(ui.moment(report["at"]))
    if report.get("new"):
        with st.container(border=True):
            st.markdown(f"**New since the last time ({len(report['new'])})**")
            for e in report["new"]:
                ui.evidence_line(e)
    elif report["task"] and not report.get("first"):
        st.write("Nothing new since the last time.")
    if report.get("note"):
        st.markdown(report["note"])
    if report["written_by"] == "ai":
        st.markdown(ui.text(ui.nice_days(report["text"])))
    elif not report["evidence"]:
        st.write(report["text"])
    with st.expander(f"The steps ({len(report['steps'])})"):
        for n, s in enumerate(report["steps"], 1):
            what = f"{s['what']}{': ' + s['name'] if s['name'] else ''}"
            got = ("It failed" if s["problem"] else "Nothing found" if not s["found"] else
                   f"{s['found']} fact{'' if s['found'] == 1 else 's'}")
            st.markdown(f"{n}. {ui.text(what.rstrip('.'))}. {got}."
                        + (f"  \n   :gray[{ui.text(s['why'])}]" if s["why"] else ""))
        st.caption("Leo's AI chose these." if report["chosen_by_ai"] == len(report["steps"]) else
                   "Fixed rules chose these." if not report["chosen_by_ai"] else
                   "Leo's AI chose some of these, and fixed rules the rest.")
    if report["evidence"]:
        with st.expander(f"Evidence ({len(report['evidence'])})", expanded=report["written_by"] != "ai"):
            for e in report["evidence"]:
                ui.evidence_line({**e, "text": f"{e['id']}: {e['text']}"})
    if report["not_found"]:
        st.caption(ui.text(f"Looked for, but nothing was found: {'; '.join(report['not_found'])}."))
    if st.button("Delete this report", key=f"delete-{key}-{report['id']}"):
        investigate.delete(report["id"])
        st.session_state.pop("report", None)
        st.rerun()


ask, repeat, past = st.tabs(["Ask", "Leo's tasks", "Reports"], on_change="rerun", key="investigate-tab")
if ask.open:
    with ask:
        with st.form("investigate", border=False):
            question = st.text_area("What should Leo look into?", max_chars=500, height=80, placeholder="How does HDFC "
                                    "Bank compare with State Bank of India, and what speaks against each?")
            go = st.form_submit_button("Look into it", type="primary", icon=":material/travel_explore:")
        if go and len(question.strip()) < 5:
            st.error("Write a question first.")
        elif go:
            try:
                with st.status("Leo is looking into it…", expanded=True) as status:
                    made = investigate.save(investigate.run(question, tell=st.write))
                    status.update(label="Done", state="complete", expanded=False)
                st.session_state["report"] = made
            except ValueError as e:
                st.error(f"{e}.")
        if number := st.session_state.get("report"):
            try:
                show(investigate.report(number), "ask")
            except database.NotFound:
                del st.session_state["report"]

if repeat.open:
    with repeat:
        if message := st.session_state.pop("task-message", None):
            st.success(message)
        mine = tasks.every()
        names = {s: database.instrument(s)["name"] for s in {t["symbol"] for t in mine if t["symbol"]}}
        for t in mine:
            with st.container(border=True):
                st.markdown(f"**{ui.text(t['question'])}**  \n:gray[{tasks.REPEATS[t['repeat']]}"
                            f"{' of ' + ui.text(names[t['symbol']]) if t['repeat'] == 'results' else ''}. Message: "
                            f"{tasks.TELLS[t['tell']].lower()}. "
                            f"{'Last run ' + ui.moment(t['last_run']) if t['last_run'] else 'Not run yet'}."
                            f"{'' if t['active'] else ' Paused.'}]")
                now, pause, remove, _ = st.columns([1, 1, 1, 2])
                if now.button("Run now", key=f"run-{t['id']}", width="stretch"):
                    try:
                        with st.status("Leo is looking into it…", expanded=True) as status:
                            st.session_state["report"] = tasks.run(t["id"], st.write, message=False)["id"]
                            status.update(label="Done", state="complete", expanded=False)
                        st.session_state["task-shown"] = st.session_state["report"]
                    except ValueError as e:
                        st.error(f"{e}.")
                if pause.button("Pause" if t["active"] else "Go on", key=f"pause-{t['id']}", width="stretch"):
                    tasks.set_active(t["id"], not t["active"])
                    st.rerun()
                if remove.button("Delete", key=f"remove-{t['id']}", width="stretch"):
                    tasks.delete(t["id"])
                    st.rerun()
        if number := st.session_state.pop("task-shown", None):
            show(investigate.report(number), "task")
        st.subheader("Give Leo a task")
        idea = st.pills("Start from an idea", [*(i[0] for i in tasks.IDEAS), "My own question"],
                        default=tasks.IDEAS[0][0], required=True, key="task-idea")
        _, words, needs, often = next((i for i in tasks.IDEAS if i[0] == idea), ("", "", False, "daily"))
        when = st.segmented_control("How often", list(tasks.REPEATS), default=often, required=True,
                                    format_func=tasks.REPEATS.get, key=f"task-when-{idea}")
        company = None
        if needs or when == "results":
            companies = {i["symbol"]: i["name"] for i in database.rows("SELECT * FROM tracked ORDER BY name")
                         if research.is_company(i)}
            first = [s for s in events.mine() if s in companies]  # what the user owns or watches
            companies = {s: companies[s] for s in dict.fromkeys([*first, *companies])}
            company = st.selectbox("Company", list(companies), format_func=companies.get, key="task-company")
            words = words.format(name=companies.get(company, "this company"))
        with st.form("task", border=False):
            question = st.text_area("Question", words, max_chars=500, height=80, key=f"task-question-{idea}-{company}")
            tell = st.radio("Send me a message", list(tasks.TELLS), format_func=tasks.TELLS.get, horizontal=True)
            if st.form_submit_button("Save task", type="primary"):
                try:
                    tasks.add(question, when, company, tell)
                    st.session_state["task-message"] = ("Saved. Press Run now for a first report, which the later ones "
                                                        "are compared with.")
                    st.rerun()
                except ValueError as e:
                    st.error(f"{e}.")
        st.caption("Tasks run only while the worker runs and the computer is awake. `mi autostart on` starts it with "
                   "your computer. What was missed is done when it is back.")

if past.open:
    with past:
        saved = investigate.reports()
        if not saved:
            st.write("No reports yet. Ask something on the first tab.")
        else:
            labels = {r["id"]: f"{ui.moment(r['at'])}: {r['question'][:90]}" for r in saved}
            number = st.selectbox("Report", list(labels), format_func=labels.get, key="report-pick")
            show(investigate.report(number), "past")
