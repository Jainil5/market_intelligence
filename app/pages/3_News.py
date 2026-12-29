import streamlit as st

from app import ui
from engine import portfolio
from sources import news

ui.page("News")
mine = st.toggle("Only what I own")
items = news.latest(portfolio.owned_symbols() if mine else None, limit=50)
if items:
    ui.show_news(items)
elif mine:
    st.write("No saved news mentions anything you own.")
else:
    st.write("No news saved yet. Use “Refresh everything” in the sidebar, or run the worker.")
