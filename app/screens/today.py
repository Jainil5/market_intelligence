from datetime import date, timedelta

import streamlit as st

from app import ui
from engine import config, database, events, market, portfolio, returns
from leo import detective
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
    st.header(f"Your trades have {made} {inr(r['gain'])} since {ui.day(r['since'])}, {inr(r['ahead_by'])} {word} than "
              "the Nifty 50 would have")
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
                   + (f" The chart begins on {ui.day(begins)}, because saved prices go back five years."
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



def prices(symbols: list[str], key: str) -> None:
    rows, units, quotes = [], [], {s: market.quote(s) for s in symbols}
    for symbol, quote in quotes.items():
        info = database.instrument(symbol)
        rows.append({"Name": info["name"], "Price": quote and quote["price"], "Change": quote and quote["change_pct"],
                     "3 months": ui.trend(symbol)})
        units.append("points" if info["sector"] == "Index" else info["currency"])
    ui.table(rows, {"Price": "money", "Change": "change", "3 months": "trend"}, currency=units,
             symbols=symbols, key=key)
    if found := [q for q in quotes.values() if q]:
        st.caption(f"Newest price: {ui.when(max(found, key=lambda q: q['time']))}. Click a row to open it.")


left, right = st.columns(2, gap="large")
with left:
    st.subheader("What you own")
    mine = [h for h in summary["holdings"] if h["quantity"]] if portfolio.transactions() else []
    if mine:
        mine.sort(key=lambda h: -(h["value_inr"] or 0))
        ui.table([{"Name": h["name"], "Value": h["value"], "Latest session": h["today_change"],
                   "Paper profit": h["paper_profit"]} for h in mine],
                 {"Value": "money0", "Latest session": "gain0", "Paper profit": "gain0"},
                 currency=[h["currency"] for h in mine], symbols=[h["symbol"] for h in mine], key="today-owned")
    else:
        st.write("Nothing yet. Add it on the Portfolio tab.")
with right:
    st.subheader("Markets")
    prices(["NIFTY50", "SP500", "BTC", "ETH"], "today-markets")

if have_prices:
    st.subheader("Coming up")
    soon = events.upcoming(events.mine(), 21)
    if soon:
        ui.event_table(soon[:6], events.holdings(), key="today-events")
    else:
        st.write("Nothing announced in the next three weeks for what you own or watch.")
    if st.button("Open the calendar", type="tertiary", icon=":material/calendar_month:"):
        st.switch_page("screens/calendar_page.py")

moves, watch = st.columns(2, gap="large")
with moves:
    st.subheader("Biggest moves")
    unusual = detective.cases("IN")["cases"]
    label = (f"{len(unusual)} unusual in India, "
             f"{sum(c['mine'] for c in unusual)} that you own or watch")
    if unusual and st.button(label, type="tertiary", icon=":material/search_insights:"):
        st.switch_page("screens/detective_page.py")
    where = st.segmented_control("Market", ["IN", "US"], default="IN", required=True, format_func=config.MARKETS.get,
                                 label_visibility="collapsed")
    view = market.overview(where)
    rows = [*view["gainers"], *view["losers"][::-1]] if view["count"] else []
    if not view["count"]:
        st.write("No prices saved yet. Open the Data tab and press “Download data”.")
    elif not rows:
        st.write(f"No price changed on {ui.day(view['date'])}.")
    else:
        ui.table([{"Name": r["name"], "Close": r["close"], "Change": r["change_pct"]} for r in rows],
                 {"Close": "money", "Change": "change"}, currency="INR" if where == "IN" else "USD",
                 symbols=[r["symbol"] for r in rows], key=f"today-moves-{where}")
        st.caption(f"{ui.day(view['date'])}: {view['advancers']} rose, {view['decliners']} fell.")
with watch:
    st.subheader("Watchlist")
    if watched:
        prices(watched, "today-watched")
    else:
        st.write("Nothing yet. Open a stock and press “Watch”.")

st.subheader("Latest news")
if latest := news.latest(limit=6):
    ui.show_news(latest)
else:
    st.write("No news saved yet. Open the Data tab and press “Download data”.")
