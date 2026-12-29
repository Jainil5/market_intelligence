import pandas as pd
import streamlit as st

from app import ui
from engine import config, database, market, portfolio
from sources import news

ui.page("Home")
owned = portfolio.owned_symbols()
with st.spinner("Checking prices…"):
    market.freshen([*owned, "BTC", "ETH"])

if portfolio.transactions():
    total = (summary := portfolio.summary())["total"]
    a, b, c = st.columns(3)
    a.metric("Portfolio value", ui.money(total["value"], "INR", 0))
    b.metric("Change in the latest session", ui.signed(total["today_change"], places=0))
    c.metric("Paper profit", ui.signed(total["paper_profit"], places=0), ui.pct(total["paper_profit_pct"]))
    if summary["not_in_total"]:
        st.warning("Not fully counted: " + "; ".join(f"{m['symbol']} ({m['reason']})" for m in summary["not_in_total"]))
else:
    st.info("Add your first holding on the Portfolio page. Bitcoin and Ethereum prices work straight away.")

st.subheader("Crypto")
for column, symbol in zip(st.columns(2), ("BTC", "ETH"), strict=True):
    quote = market.quote(symbol)
    name = database.instrument(symbol)["name"]
    if quote:
        column.metric(name, ui.money(quote["price"], "USD"), ui.pct(quote["change_pct"]))
        column.caption(f"{quote['status'].capitalize()} · {ui.when(quote)} · {quote['source']}")
    else:
        column.metric(name, "No price yet")
        column.caption("The price source could not be reached.")

st.subheader("Biggest moves")
tabs = st.tabs(list(config.MARKETS.values())[:2])
for tab, code in zip(tabs, ("IN", "US"), strict=True):
    view = market.overview(code)
    if not view["count"]:
        tab.write("No prices saved yet. Use “Refresh everything” in the sidebar.")
        continue
    tab.caption(f"End of day {view['date']} · {view['advancers']} rose, {view['decliners']} fell")
    for column, key, label in zip(tab.columns(2), ("gainers", "losers"), ("Gains", "Falls"), strict=True):
        rows = pd.DataFrame(view[key], columns=["name", "close", "change_pct"])
        rows["change_pct"] = rows["change_pct"].map(ui.pct)
        column.markdown(f"**{label}**")
        column.dataframe(rows, hide_index=True, column_config={
            "name": "Name", "close": st.column_config.NumberColumn("Close", format="%.2f"), "change_pct": "Change"})

st.subheader("Latest news")
if latest := news.latest(limit=5):
    ui.show_news(latest)
else:
    st.write("No news saved yet. Use “Refresh everything” in the sidebar.")
