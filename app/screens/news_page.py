import streamlit as st

from app import ui
from engine import config, database, portfolio
from sources import news

ui.page("News")
which, find = st.columns([3, 2], vertical_alignment="bottom")
view = which.segmented_control("Show", ["Everything", "What I own", "What I watch", *list(config.MARKETS.values())],
                               default="Everything", required=True)
words = find.text_input("Find in headlines", placeholder="results, order, merger")
kind = st.segmented_control("Kind", ["Both", "Filings", "News"], default="Both", required=True,
                            label_visibility="collapsed")
symbols = None
if view == "What I own":
    symbols = portfolio.owned_symbols()
elif view == "What I watch":
    symbols = [r["symbol"] for r in database.rows("SELECT symbol FROM watchlist_items WHERE watchlist = ?",
                                                  (ui.WATCHLIST,))]
elif view != "Everything":
    code = next(c for c, name in config.MARKETS.items() if name == view)
    symbols = [r["symbol"] for r in database.rows("SELECT symbol FROM tracked WHERE market = ?", (code,))]
items = [n for n in news.latest(symbols, limit=1000)
         if words.strip().lower() in n["title"].lower()
         and (kind == "Both" or (n["kind"] == "filing") == (kind == "Filings"))]
if items:
    if len(items) > 50:
        st.caption(f"The newest 50 of {len(items)}.")
    ui.show_news(items[:50], by_day=True)
elif not database.rows("SELECT 1 FROM news_items LIMIT 1"):
    st.write("No news saved yet. Open the Data tab and press “Download data”.")
else:
    st.write("No saved news matches this.")
