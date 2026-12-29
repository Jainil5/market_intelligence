"""Starts the app and holds its tabs. Each tab is one file in app/pages."""

import streamlit as st

from engine import config

st.set_page_config(page_title="Market Intelligence", page_icon="📈", layout="wide")
if config.is_demo():
    st.caption("Demo mode: every price, headline and holding here is made up.")

st.navigation([
    st.Page("pages/today.py", title="Today", icon=":material/today:", default=True),
    # Zerodha sends the user back to /Portfolio after a login, so this address must not change.
    st.Page("pages/portfolio.py", title="Portfolio", icon=":material/account_balance_wallet:", url_path="Portfolio"),
    st.Page("pages/stock.py", title="Stock", icon=":material/candlestick_chart:", url_path="stock"),
    st.Page("pages/compare_page.py", title="Compare", icon=":material/ssid_chart:", url_path="compare"),
    st.Page("pages/screener_page.py", title="Screener", icon=":material/filter_alt:", url_path="screener"),
    st.Page("pages/news_page.py", title="News", icon=":material/newspaper:", url_path="news"),
    st.Page("pages/ask_leo.py", title="Ask Leo", icon=":material/forum:", url_path="leo"),
    st.Page("pages/forecasts_page.py", title="Forecasts", icon=":material/query_stats:", url_path="forecasts"),
    st.Page("pages/alerts_page.py", title="Alerts", icon=":material/notifications:", url_path="alerts"),
    st.Page("pages/data.py", title="Data", icon=":material/database:", url_path="data"),
], position="top").run()
