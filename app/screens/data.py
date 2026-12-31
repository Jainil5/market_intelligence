import json
import os
from datetime import UTC, datetime, timedelta

import httpx
import pandas as pd
import streamlit as st

from app import ui
from brokers import zerodha
from connector.setup import server
from engine import autostart, backup, config, database, download, jobs, jumps, notify, setup_check
from leo import client

ui.page("Data")
prices, running, setup, copies, links = st.tabs(
    ["Prices and news", "What is running", "Setup check", "Backup", "Connections"], on_change="rerun", key="data-tab")

with prices:
    now = database.top()
    chosen = st.segmented_control("Indian stocks to follow", list(database.TOPS), default=now, required=True,
                                  format_func=lambda n: f"Nifty {n}")
    if chosen != now:
        database.set_top(chosen)
        st.rerun()
    st.caption("US stocks, crypto and anything you own, watch or have an alert on are always followed.")
    if config.is_demo():
        st.write("Demo mode uses made-up prices, so there is nothing to download.")
    elif st.button("Download data", type="primary"):
        ui.download_all()
    else:
        st.caption(f"Fetches what is missing or old. The first time takes about {download.minutes(chosen)} minutes. "
                   "You can stop and carry on later.")
    st.dataframe(pd.DataFrame([{
        "Market": config.MARKETS[r["market"]], "Followed": r["n"], "With prices": r["priced"],
        "Prices up to": ui.day(r["newest"]) if r["newest"] else "–"} for r in database.rows(
            """SELECT market, COUNT(*) AS n, COUNT(newest) AS priced, MAX(newest) AS newest FROM (SELECT market,
               (SELECT MAX(date) FROM candles c WHERE c.symbol = t.symbol) AS newest FROM tracked t)
               GROUP BY market ORDER BY market DESC""")]), hide_index=True)
    if fixed := jumps.corrections():
        with st.expander(f"Prices corrected with NSE's own files: {len({f['symbol'] for f in fixed})} stocks"):
            st.write("Yahoo's history has false jumps on these days. Prices before them were restated, so they no "
                     "longer look like crashes in charts and yearly changes.")
            ui.table([{"Name": f["name"], "Day": f["date"], "Older prices multiplied by": f"{f['factor']:.4g}",
                       "Because of": f["why"].removeprefix("a ").capitalize()} for f in fixed], {"Day": "date"})

if running.open:
    with running:
        if os.name == "nt":
            st.caption(config.POWERSHELL)

        def alive(seen: bool, name: str, command: str, use: str) -> None:
            state = "is running" if seen else f"is off. Start everything with `mi start`, or only this with `{command}`"
            st.markdown(f"{':material/check_circle:' if seen else ':material/cancel:'} **{name}** {state}  \n"
                        f":gray[{use}]")
        worker = database.rows("SELECT value FROM settings WHERE key = 'worker_seen'")
        recent = bool(worker) and datetime.now(UTC) - datetime.fromisoformat(worker[0]["value"]) < timedelta(minutes=3)
        try:
            answer = httpx.get("http://127.0.0.1:8000/health", timeout=1)
            api = answer.status_code in (200, 401) and "json" in answer.headers.get("content-type", "")
        except httpx.HTTPError:
            api = False
        alive(True, "This app", "mi app", "Works straight on the same engine and database as the API, so both always "
                                          "show the same numbers.")
        alive(api, "API", "mi api", "For your own programs. Its pages are at http://127.0.0.1:8000/docs")
        alive(recent, "Daily worker", "mi worker", "Downloads prices and news, makes forecasts and checks alerts.")
        if not config.is_demo():
            state, words = autostart.status()
            st.markdown(f"{':material/check_circle:' if state == 'on' else ':material/radio_button_unchecked:'} "
                        f"**Automatic start**  \n:gray[{ui.text(words)}"
                        + ("]" if state == "on" else " Run `mi autostart on` in a terminal to turn it on.]"))
        ai = client.status()
        st.markdown(f"{':material/check_circle:' if ai['ready'] else ':material/cancel:'} **Local AI** "
                    f"{'is ready' if ai['ready'] else 'is off'}  \n:gray[{ui.text(ai['hint'] or ai['model'])}]")
        st.subheader("Recent jobs")
        names = {"prices": "Prices and company reports", "news": "News", "pipeline": "Forecasts", "backup": "Backup"}
        if ran := jobs.recent():
            st.dataframe(pd.DataFrame([{
                "Job": names.get(j["job"], j["job"]), "Started": ui.moment(j["started_at"]),
                "Result": j["status"], "Notes": j["detail"]} for j in ran]), hide_index=True)
        else:
            st.write("Nothing has run yet.")

if setup.open:
    with setup:
        st.write("Tries every part for real: your data, the worker, pop-ups, each news and price source, Claude and "
                 "the local AI. It changes nothing.")
        if st.button("Check my setup", type="primary", icon=":material/fact_check:", key="setup-run"):
            found = []
            with st.status("Trying every part. The local AI can take a few minutes if it is on.") as progress:
                for c in setup_check.run():
                    found.append(c)
                    progress.update(label=f"Checked: {c.name}")
                progress.update(label="Done", state="complete")
            st.session_state["setup-found"] = (datetime.now(UTC).isoformat(), found)
        if done := st.session_state.get("setup-found"):
            at, found = done
            wrong = [c for c in found if c.state == setup_check.FIX]
            (st.warning if wrong or setup_check.offline(found) else st.success)(setup_check.summary(found))
            for c in wrong:
                with st.container(border=True):
                    st.markdown(f":material/build: **{ui.text(c.name)}**  \n{ui.text(c.text)}")
                    st.markdown(f"**What to do:** {ui.text(c.fix)}")
            icons = {setup_check.DOWN: ":material/cloud_off:", setup_check.OK: ":material/check_circle:",
                     setup_check.OFF: ":material/radio_button_unchecked:"}
            for group in dict.fromkeys(c.group for c in found if c.state != setup_check.FIX):
                st.subheader(group)
                answer = [c.name for c in found if c.group == group == "Sources" and c.state == setup_check.OK]
                if answer:
                    st.markdown(f"{icons[setup_check.OK]} **{len(answer)} answer**  \n"
                                f":gray[{ui.text(', '.join(answer))}]")
                for c in found:
                    if c.group == group and c.state != setup_check.FIX and c.name not in answer:
                        st.markdown(f"{icons[c.state]} **{ui.text(c.name)}**  \n:gray[{ui.text(f'{c.text} {c.fix}')}]")
            st.caption(f"Checked at {ui.moment(at)}. In a terminal, `mi check` does the same.")

if copies.open:
    with copies:
        if message := st.session_state.pop("restored", None):
            st.success(message)
        def words(h: dict) -> str:
            some = lambda n, word: f"{n} {word}{'' if n == 1 else 's'}"  # noqa: E731
            return (f"{some(h['trades'], 'trade')} in {some(h['stocks'], 'stock')}, {some(h['alerts'], 'alert')} and "
                    f"{some(h['watched'], 'watched stock')}"
                    + (f", and {some(h['funds'], 'fund')}" if h["funds"] else ""))
        files = backup.saved()
        st.write("A backup holds what you entered: trades, notes, mutual funds, alerts, watched stocks and choices, "
                 "and the model's past forecasts. Prices and news can be downloaded again, so they are not in it. "
                 "Neither are your keys.")
        st.markdown(f"**Last backup:** {ui.day(files[0].stem[-10:])}. The worker makes one every day and keeps the "
                    f"last {backup.KEEP_DAYS}, and one for each month." if files else
                    "**There is no backup yet.** The worker makes one every day once you have entered something.")
        make, load = st.columns(2, gap="large")
        with make:
            st.subheader("Make one")
            a, b = st.columns(2)
            if a.button("Back up now", type="primary", width="stretch"):
                problems = backup.save()
                for line in problems:
                    st.error(line)
                if not problems:
                    st.success("Saved." if backup.saved() else "There is nothing to back up yet.")
            b.download_button("Download a copy", backup.make, f"{backup.APP}-{datetime.now():%Y-%m-%d}.json",
                              width="stretch")
            with st.form("folder"):
                place = st.text_input("Also save to this folder", backup.folder() or "",
                                      placeholder="/Users/me/Backups",
                                      help="A backup on this computer alone is lost with it. Choose a USB drive or a "
                                           "folder that syncs to the cloud. Leave it empty to turn this off.")
                if st.form_submit_button("Save folder"):
                    try:
                        st.success("Saved." if backup.set_folder(place) else "Backups stay on this computer only.")
                    except backup.BackupError as e:
                        st.error(f"{e}.")
            st.caption(f"Always saved in {backup.home()}. A backup is not encrypted: anyone who has the file can read "
                       "your trades.")
        with load:
            st.subheader("Restore one")
            if file := st.file_uploader("Backup file", type="json", max_upload_size=50):
                try:
                    found = backup.read(file.getvalue())
                    st.markdown(f"**In this backup,** made on {ui.moment(found['made_at'])}: {words(found['holds'])}.")
                    st.markdown(f"**In the app now:** {words(backup.now())}.")
                    st.warning("Restoring replaces what is in the app now. A copy of that is saved first.")
                    if st.button("Replace with this backup"):
                        done = backup.restore(file.getvalue())
                        st.session_state["restored"] = f"Restored {words(done)}." + (
                            f" What was there before is in {done['saved_first']}." if done["saved_first"] else "")
                        st.rerun()
                except backup.BackupError as e:
                    st.error(f"{e}.")

if links.open:
    with links:
        st.subheader("Claude")
        st.write("Lets Claude research your saved data. In Claude Desktop, open Settings, then Developer, then Edit "
                 "Config, add this, and restart Claude. Your portfolio is not shared unless you add "
                 "`\"MI_MCP_PORTFOLIO\": \"1\"` to `env`. What Claude reads leaves this computer.")
        st.code(json.dumps({"mcpServers": {"market-intelligence": server()}}, indent=2), language="json")
        st.subheader("Zerodha")
        try:
            on = zerodha.is_on()
            st.write("Set up. Load your holdings on the Portfolio tab." if on else
                     "Not set up. Run `mi zerodha on` in a terminal. You can import a tradebook without it.")
        except zerodha.ZerodhaError as e:
            st.write(str(e))
        st.subheader("Telegram")
        st.write("On. Alerts and briefs are sent to your chat." if notify.telegram_chat() else
                 "Off. Run `mi telegram on` in a terminal to get alerts on your phone.")
