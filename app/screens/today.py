from datetime import date, timedelta

import streamlit as st

from app import ui
from engine import config, database, events, funds, market, portfolio, returns, wealth
from leo import detective, worry
from sources import news

ui.page("Today")
owned, has_funds = portfolio.owned_symbols(), bool(funds.holdings())
watched = [r["symbol"] for r in database.rows(
    "SELECT symbol FROM watchlist_items WHERE watchlist = ? ORDER BY symbol", (ui.WATCHLIST,))]
with st.spinner("Checking prices…"):
    market.freshen([*owned, *watched, "NIFTY50", "SP500", "BTC", "ETH"])
    if has_funds:
        funds.latest()
have_prices = bool(database.rows("SELECT 1 FROM candles c JOIN instruments USING (symbol) "
                                 "WHERE market = 'IN' AND sector != 'Index' LIMIT 1"))


def money_panel(whole: dict) -> None:
    """The one thing to see first: what the user has, and what it became next to the same money in the index."""
    r = returns.against_nifty()
    show = lambda amount: ui.money(abs(amount), "INR", 0)  # noqa: E731
    with st.container(key="hero"):
        ui.total_hero(whole)
        if not r["stocks"]:
            return
        word = "more" if r["ahead_by"] >= 0 else "less"
        made = "made" if r["gain"] >= 0 else "lost"
        what = "share trades" if has_funds else "trades"
        st.html(f'<div class="story">Your {what} have {made} {show(r["gain"])} since {ui.day(r["since"])}, '
                f'{show(r["ahead_by"])} {word} than the Nifty 50 would have.</div>')
        past = returns.history()
        if len(past["days"]) > 1:
            colors = ui.PALETTE["dark"]
            line = lambda key: [(d["date"], d[key]) for d in past["days"]]  # noqa: E731
            ui.line_chart([
                {"name": "Yours", "color": "#e0a02c", "points": line("yours"), "fill": True},
                {"name": "Same money in the Nifty 50", "color": colors[ui.NIFTY], "points": line("nifty")},
                {"name": "Money put in", "color": "#8a93a8", "points": line("put_in"), "dashed": True}],
                unit="₹", panel=True)
            begins = past["days"][0]["date"]
            st.caption(("The chart is about your shares. " if has_funds else "")
                       + "Money you took out and dividends stay in the lines."
                       + (f" The chart begins on {ui.day(begins)}, because saved prices go back five years."
                          if begins > (date.fromisoformat(r["since"]) + timedelta(days=10)).isoformat() else "")
                       + (f" Not in the chart, because prices are missing: {', '.join(past['not_shown'])}."
                          if past["not_shown"] else ""))


if portfolio.transactions() or has_funds:
    summary = portfolio.summary()
    money_panel(wealth.build(summary))
    if portfolio.owned_symbols():
        matters = worry.build()
        with st.container(border=True, key="matters"):
            st.markdown(f"**{ui.text(worry.headline(matters))}**"
                        + ("" if matters["prices_old"] else f"  \n{ui.text(matters['today'])}"))
            for i in matters["look"]:
                st.markdown(f"- {ui.text(ui.nice_days(i['title']))}")
            if st.button("See what matters", type="tertiary", icon=":material/visibility:"):
                st.switch_page("screens/matters_page.py")
    if summary["not_in_total"]:
        st.warning("Not fully counted: " + "; ".join(f"{m['symbol']} ({m['reason']})" for m in summary["not_in_total"]))
if not have_prices or not (portfolio.transactions() or has_funds):
    st.subheader("Set up")
    st.markdown(f"1. {'Prices are downloaded.' if have_prices else 'Open the **Data** tab and download prices.'}\n"
                "2. Open the **Portfolio** tab and add what you own, or import your Zerodha tradebook.\n"
                "3. Open **Ask Leo** and ask why something moved.")


def prices(symbols: list[str], key: str) -> None:
    items, quotes = [], {s: market.quote(s) for s in symbols}
    for symbol, quote in quotes.items():
        info = database.instrument(symbol)
        unit = "points" if info["sector"] == "Index" else info["currency"]
        items.append({"symbol": symbol, "name": info["name"], "under": info["sector"], "spark": ui.trend(symbol),
                      "worth": ui.money(quote["price"], unit) if quote else "–",
                      "change": ui.pct(quote["change_pct"]) if quote else "", "sign": quote and quote["change_pct"]})
    ui.rows(items, key)
    if found := [q for q in quotes.values() if q]:
        st.caption(f"Newest price: {ui.when(max(found, key=lambda q: q['time']))}."
                   + (" The small lines show three months." if key == "markets" else ""))


left, right = st.columns([6, 5], gap="large")
with left:
    st.subheader("What you own")
    mine = [h for h in summary["holdings"] if h["quantity"]] if portfolio.transactions() else []
    if has_funds and (f := wealth.mutual_funds()):
        change = "" if f["change"] is None else f", {ui.signed(f['change'], places=0)} on {ui.day(f['change_date'])}"
        st.markdown(f"**Mutual funds:** {ui.money(f['value'], 'INR', 0)} in {len(f['funds'])}{change}. They are listed "
                    "on the Portfolio tab.")
    if mine:
        mine.sort(key=lambda h: -(h["value_inr"] or 0))
        ui.rows([{"symbol": h["symbol"], "name": h["name"], "spark": ui.trend(h["symbol"]),
                  "under": f"{h['quantity'].normalize():f} held" + (
                      f", {ui.signed(h['today_change'], h['currency'], 0)} in the latest session"
                      if h["today_change"] is not None else ""),
                  "worth": "No price" if h["value"] is None else ui.money(h["value"], h["currency"], 0),
                  "change": "" if h["paper_profit"] is None else ui.signed(h["paper_profit"], h["currency"], 0),
                  "sign": h["paper_profit"]} for h in mine[:8]], "owned")
        st.caption("Under each value: your paper profit." + (f" {len(mine) - 8} more on the Portfolio tab."
                                                             if len(mine) > 8 else ""))
    elif not has_funds:
        st.write("Nothing yet. Add it on the Portfolio tab.")
with right:
    st.subheader("Markets")
    prices(["NIFTY50", "SP500", "BTC", "ETH"], "markets")

coming, watch = st.columns([6, 5], gap="large")
with coming:
    st.subheader("Coming up")
    soon, held = events.upcoming(events.mine(), 21), events.holdings()
    if soon:
        ui.rows([{"symbol": e["symbol"], "name": e["name"], "date": e["date"], "url": e["url"],
                  "under": ("Around this day. " if e["kind"] == "expected" else "") + e["what"]
                  + (f" (moved from {ui.day(e['moved_from'])})" if e["moved_from"] else "")
                  + (f". About {ui.money(float(held[e['symbol']]) * e['amount'], 'INR', 0)} for you, before tax"
                     if e["amount"] and held.get(e["symbol"]) else "")} for e in soon[:5]], "coming")
    else:
        st.write("Nothing announced in the next three weeks for what you own or watch.")
    if st.button("Open the calendar", type="tertiary", icon=":material/calendar_month:"):
        st.switch_page("screens/calendar_page.py")
with watch:
    st.subheader("Watchlist")
    if watched:
        prices(watched, "watched")
    else:
        st.write("Nothing yet. Open a stock and press “Watch”.")

title, pick = st.columns([3, 2], vertical_alignment="center")
title.subheader("Biggest moves")
where = pick.container(horizontal=True, horizontal_alignment="right").segmented_control(
    "Market", ["IN", "US"], default="IN", required=True, format_func=config.MARKETS.get, label_visibility="collapsed")
view = market.overview(where)
if not view["count"]:
    st.write("No prices saved yet. Open the Data tab and press “Download data”.")
elif not view["gainers"] and not view["losers"]:
    st.write(f"No price changed on {ui.day(view['date'])}.")
else:
    for column, key in zip(st.columns(2, gap="large"), ("gainers", "losers"), strict=True):
        with column:
            ui.rows([{"symbol": r["symbol"], "name": r["name"], "under": r.get("sector") or "",
                      "spark": ui.trend(r["symbol"]), "worth": ui.money(r["close"], "INR" if where == "IN" else "USD"),
                      "change": ui.pct(r["change_pct"]), "sign": r["change_pct"]} for r in view[key]], f"{key}-{where}")
    st.caption(f"{ui.day(view['date'])}: {view['advancers']} rose, {view['decliners']} fell.")
unusual = detective.cases("IN")["cases"]
label = f"{len(unusual)} unusual in India, {sum(c['mine'] for c in unusual)} that you own or watch"
if unusual and st.button(label, type="tertiary", icon=":material/search_insights:"):
    st.switch_page("screens/detective_page.py")

st.subheader("Latest news")
if latest := news.latest(limit=6):
    ui.show_news(latest)
else:
    st.write("No news saved yet. Open the Data tab and press “Download data”.")
