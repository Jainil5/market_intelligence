"""Starts the app and holds its tabs. Each tab is one file in app/screens.

The folder must not be called "pages": Streamlit then takes it over until the app has been opened once, and answers
"Page not found" to anyone who starts on another tab."""

from pathlib import Path

import streamlit as st

from engine import config

STATIC = Path(__file__).parent / "static"

st.set_page_config(page_title="Market Intelligence", page_icon=str(STATIC / "icon.png"), layout="wide")
st.logo(STATIC / "logo.svg", size="large")
if config.is_demo():
    st.caption("Demo mode: every price, headline and holding here is made up.")

# The six used every day stay in view; the rest are one press away.
st.navigation({
    "": [
        st.Page("screens/today.py", title="Today", icon=":material/today:", default=True),
        st.Page("screens/matters_page.py", title="What matters", icon=":material/visibility:", url_path="matters"),
        # Zerodha sends the user back to /Portfolio after a login, so this address must not change.
        st.Page("screens/portfolio.py", title="Portfolio", icon=":material/account_balance_wallet:",
                url_path="Portfolio"),
        st.Page("screens/stock.py", title="Stock", icon=":material/candlestick_chart:", url_path="stock"),
        st.Page("screens/news_page.py", title="News", icon=":material/newspaper:", url_path="news"),
        st.Page("screens/ask_leo.py", title="Ask Leo", icon=":material/forum:", url_path="leo"),
    ],
    "Research": [
        st.Page("screens/investigate_page.py", title="Investigate", icon=":material/travel_explore:",
                url_path="investigate"),
        st.Page("screens/whatif_page.py", title="What if", icon=":material/thunderstorm:", url_path="what-if"),
        st.Page("screens/companies_page.py", title="My companies", icon=":material/domain:", url_path="companies"),
        st.Page("screens/leaks_page.py", title="Money leaks", icon=":material/water_drop:", url_path="leaks"),
        st.Page("screens/screener_page.py", title="Screener", icon=":material/filter_alt:", url_path="screener"),
        st.Page("screens/compare_page.py", title="Compare", icon=":material/ssid_chart:", url_path="compare"),
        st.Page("screens/detective_page.py", title="Detective", icon=":material/search_insights:",
                url_path="detective"),
        st.Page("screens/backtest_page.py", title="Backtest", icon=":material/history:", url_path="backtest"),
        st.Page("screens/replay_page.py", title="Replay", icon=":material/replay:", url_path="replay"),
        st.Page("screens/economy_page.py", title="Economy", icon=":material/public:", url_path="economy"),
        st.Page("screens/results_page.py", title="Results", icon=":material/receipt_long:", url_path="results"),
        st.Page("screens/calendar_page.py", title="Calendar", icon=":material/calendar_month:", url_path="calendar"),
        st.Page("screens/forecasts_page.py", title="Forecasts", icon=":material/query_stats:", url_path="forecasts"),
    ],
    "Manage": [
        st.Page("screens/alerts_page.py", title="Alerts", icon=":material/notifications:", url_path="alerts"),
        st.Page("screens/data.py", title="Data", icon=":material/database:", url_path="data"),
    ],
}, position="top").run()
