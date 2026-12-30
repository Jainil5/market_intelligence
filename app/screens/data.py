import json
from datetime import UTC, datetime, timedelta

import httpx
import pandas as pd
import streamlit as st

from app import ui
from brokers import zerodha
from connector.setup import server
from engine import config, database, download, jobs, jumps, notify
from leo import client

ui.page("Data")
prices, running, links = st.tabs(["Prices and news", "What is running", "Connections"], on_change="rerun")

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
        ai = client.status()
        st.markdown(f"{':material/check_circle:' if ai['ready'] else ':material/cancel:'} **Local AI** "
                    f"{'is ready' if ai['ready'] else 'is off'}  \n:gray[{ui.text(ai['hint'] or ai['model'])}]")
        st.subheader("Recent jobs")
        names = {"prices": "Prices and company reports", "news": "News", "pipeline": "Forecasts"}
        if ran := jobs.recent():
            st.dataframe(pd.DataFrame([{
                "Job": names.get(j["job"], j["job"]), "Started": ui.moment(j["started_at"]),
                "Result": j["status"], "Notes": j["detail"]} for j in ran]), hide_index=True)
        else:
            st.write("Nothing has run yet.")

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
