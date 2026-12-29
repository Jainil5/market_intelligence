from datetime import date, timedelta

import pandas as pd
import streamlit as st

from app import ui
from engine import config, database, market, portfolio, returns
from sources import news

ui.page("Today")
owned = portfolio.owned_symbols()
watched = [r["symbol"] for r in database.rows(
    "SELECT symbol FROM watchlist_items WHERE watchlist = ? ORDER BY symbol", (ui.WATCHLIST,))]
with st.spinner("Checking prices…"):
    market.freshen([*owned, *watched, "NIFTY50", "SP500", "BTC", "ETH"])
have_prices = bool(database.rows("SELECT 1 FROM candles c JOIN instruments USING (symbol) WHERE market = 'IN' LIMIT 1"))


def money_line() -> None:
    """The one thing to see first: what the user's money became, next to the same money in the index."""
    r = returns.against_nifty()
    if not r["stocks"]:
        return
    word = "more" if r["ahead_by"] >= 0 else "less"
    made = "made" if r["gain"] >= 0 else "lost"
    inr = lambda amount: ui.text(ui.money(abs(amount), "INR", 0))  # noqa: E731
    st.header(f"Your trades have {made} {inr(r['gain'])} since {r['since']}, {inr(r['ahead_by'])} {word} than the "
              "Nifty 50 would have")
    past = returns.history()
    if len(past["days"]) > 1:
        colors = ui.PALETTE[ui.theme()]
        line = lambda key: [(d["date"], d[key]) for d in past["days"]]  # noqa: E731
        ui.line_chart([
            {"name": "Yours", "color": colors[ui.YOURS], "points": line("yours")},
            {"name": "Same money in the Nifty 50", "color": colors[ui.NIFTY], "points": line("nifty")},
            {"name": "Money put in", "color": "#8a93a8", "points": line("put_in"), "dashed": True}], unit="₹")
        begins = past["days"][0]["date"]
        st.caption("Money you took out and dividends stay in the lines."
                   + (f" The chart begins on {begins}, because saved prices go back five years."
                      if begins > (date.fromisoformat(r["since"]) + timedelta(days=10)).isoformat() else "")
                   + (f" Not in the chart, because prices are missing: {', '.join(past['not_shown'])}."
                      if past["not_shown"] else ""))


if portfolio.transactions():
    money_line()
    summary = portfolio.summary()
    total = summary["total"]
    a, b, c, d = st.columns(4)
    a.metric("Portfolio value", ui.money(total["value"], "INR", 0))
    b.metric("Change in the latest session", ui.signed(total["today_change"], places=0))
    c.metric("Paper profit", ui.signed(total["paper_profit"], places=0), ui.pct(total["paper_profit_pct"]))
    d.metric("Booked profit", ui.signed(total["booked_profit"], places=0))
    if summary["not_in_total"]:
        st.warning("Not fully counted: " + "; ".join(f"{m['symbol']} ({m['reason']})" for m in summary["not_in_total"]))
if not have_prices or not portfolio.transactions():
    st.subheader("Set up")
    st.markdown(f"1. {'Prices are downloaded.' if have_prices else 'Open the **Data** tab and download prices.'}\n"
                "2. Open the **Portfolio** tab and add what you own, or import your Zerodha tradebook.\n"
                "3. Open **Ask Leo** and ask why something moved.")

st.subheader("Markets")
for column, symbol in zip(st.columns(4), ("NIFTY50", "SP500", "BTC", "ETH"), strict=True):
    info, quote = database.instrument(symbol), market.quote(symbol)
    if not quote:
        column.metric(info["name"], "No price yet")
        continue
    points = info["sector"] == "Index"
    column.metric(info["name"], f"{quote['price']:,.2f}" if points else ui.money(quote["price"], info["currency"]),
                  ui.pct(quote["change_pct"]))
    column.caption(f"{quote['status'].capitalize()}, {ui.when(quote)}")

moves, watch = st.columns([3, 2], gap="large")
with moves:
    st.subheader("Biggest moves")
    for tab, code in zip(st.tabs([config.MARKETS["IN"], config.MARKETS["US"]]), ("IN", "US"), strict=True):
        view = market.overview(code)
        if not view["count"]:
            tab.write("No prices saved yet. Open the Data tab and press “Download data”.")
            continue
        tab.caption(f"End of day {view['date']}: {view['advancers']} rose, {view['decliners']} fell")
        for column, key, label in zip(tab.columns(2), ("gainers", "losers"), ("Gains", "Falls"), strict=True):
            rows = pd.DataFrame(view[key], columns=["name", "close", "change_pct"])
            rows["change_pct"] = rows["change_pct"].map(ui.pct)
            column.dataframe(rows, hide_index=True, column_config={
                "name": st.column_config.TextColumn(label, width=170),
                "close": st.column_config.NumberColumn("Close", format="%.2f"), "change_pct": "Change"})
with watch:
    st.subheader("Watchlist")
    if not watched:
        st.write("Nothing yet. Open a stock and press “Watch”.")
    for symbol in watched:
        info, quote = database.instrument(symbol), market.quote(symbol)
        name, price = st.columns([3, 2], vertical_alignment="center")
        if name.button(info["name"], key=f"open-{symbol}", type="tertiary"):
            ui.open_stock(symbol)
        price.markdown(f"{ui.text(ui.money(quote['price'], info['currency']))} ({ui.text(ui.pct(quote['change_pct']))})"
                       if quote else "No price yet")

st.subheader("Latest news")
if latest := news.latest(limit=6):
    ui.show_news(latest)
else:
    st.write("No news saved yet. Open the Data tab and press “Download data”.")
