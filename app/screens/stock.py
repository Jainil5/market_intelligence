import pandas as pd
import streamlit as st

from app import research_view, ui
from engine import config, database, events, forecasts, habits, indicators, jumps, market, portfolio, screener
from engine.text import money
from leo import leo
from sources import news

ui.page(None)
pick, star = st.columns([5, 1], vertical_alignment="bottom")
with pick:
    info = ui.pick_symbol("RELIANCE")
symbol, currency = info["symbol"], info["currency"]
watched = bool(database.rows("SELECT 1 FROM watchlist_items WHERE watchlist = ? AND symbol = ?",
                             (ui.WATCHLIST, symbol)))
if star.button("Stop watching" if watched else "Watch", width="stretch",
               icon=":material/star:" if watched else ":material/star_border:"):
    database.watch(ui.WATCHLIST, symbol, on=not watched)
    st.rerun()
with st.spinner("Checking the price…"):
    quote = market.fresh_quote(symbol)
bars = market.candles(symbol)
if not quote or bars.empty:
    st.error("No prices for this yet. The price source could not be reached; try again in a while.")
    st.stop()

held = next((p for p in portfolio.positions() if p["symbol"] == symbol and p["quantity"]), None)
year = bars.tail(365 if info["market"] == "CRYPTO" else 250)
unit = "points" if info["sector"] == "Index" else currency
low, high = float(year["low"].min()), float(year["high"].max())
facts = []
if held:
    worth = held["quantity"] * quote["price"]
    gain = worth - held["cost"]
    facts = [(f"You own {held['quantity'].normalize():f}", ui.money(worth, currency, 0), "", None),
             ("Paper profit", ui.signed(gain, currency, 0),
              ui.pct(gain / held["cost"] * 100) if held["cost"] else "", gain)]
with st.container(key="hero"):
    ui.hero(info["name"], ui.money(quote["price"], unit), ui.pct(quote["change_pct"]), quote["change_pct"],
            "in the latest session", facts, title=True)
    ui.track(low, high, float(quote["price"]),
             (f"Year's low {ui.money(low, unit)}", f"Year's high {ui.money(high, unit)}"), "",
             yours=float(held["average_price"]) if held else None,
             yours_word=f"You paid {ui.money(held['average_price'], currency)} on average" if held else "")
    st.caption(ui.text(f"{config.MARKETS[info['market']]}, {info['sector']}. {quote['status'].capitalize()} price, "
                       f"{ui.when(quote)}, from {quote['source']}."))
    for fix in jumps.corrections(symbol):
        st.caption(f"Prices before {ui.day(fix['date'])} are restated because of {fix['why']}.")
if soon := events.upcoming([symbol], 120):
    st.markdown("**Coming up:** " + ui.text("; ".join(
        f"{e['what']}, {'around ' if e['kind'] == 'expected' else ''}{ui.day(e['date'])}" for e in soon[:3])))


def chart() -> None:
    x, y, z = st.columns([2, 2, 4])
    timeframe = x.segmented_control("Each candle is", ["1d", "1w", "1mo"], default="1d", required=True,
                                    format_func={"1d": "1 day", "1w": "1 week", "1mo": "1 month"}.get)
    style = y.segmented_control("Style", ["Candles", "Line"], default="Candles", required=True)
    chosen = z.pills("Indicators", ["EMA 20", "EMA 50", "Bollinger Bands", "Volume", "RSI", "MACD"],
                     selection_mode="multi", default=["EMA 20", "Volume"])
    panes = [i for i in chosen if i in ("Volume", "RSI", "MACD")]
    ui.price_chart(indicators.add_all(indicators.resample(bars, timeframe)), style=style,
                   overlays=[i for i in chosen if i not in panes], panes=panes,
                   buy_price=float(held["average_price"]) if held else None, height=400 + 110 * len(panes))


def explain() -> None:
    actions = {"Why did it move?": leo.why_moved, "Explain the chart": leo.explain_chart,
               "Full walk-through": leo.analyse}
    label = st.segmented_control("Ask Leo", list(actions), default="Why did it move?", required=True,
                                 label_visibility="collapsed")
    wanted = (symbol, label, quote["time"][:13])  # asked again when the price is an hour newer
    if (saved := st.session_state.get("answer")) is None or saved[0] != wanted:
        with st.spinner("Leo is reading the evidence…"):
            saved = st.session_state["answer"] = (wanted, actions[label](symbol))
    ui.show_answer(saved[1])


def company() -> None:
    if info["market"] == "CRYPTO" or info["sector"] == "Index":
        st.write("There is no company behind this, so there are no company numbers.")
        return
    with st.spinner("Reading company numbers…"):
        market.fundamentals(symbol)
    numbers = next((r for r in screener.table(info["market"]) if r["symbol"] == symbol), None)
    if not numbers:
        st.write("No company numbers saved. They come with the prices of the stocks you follow.")
        return
    shown = ["market_cap", "pe_ratio", "price_to_book", "profit_margin_pct", "return_on_equity_pct",
             "revenue_growth_pct", "debt_to_equity", "dividend_yield_pct"]
    scale, word = (1e7, "crore") if currency == "INR" else (1e9, "billion")
    for start in (0, 4):
        for column, name in zip(st.columns(4), shown[start:start + 4], strict=True):
            field, value = screener.FIELDS[name], numbers[name]
            text = ("–" if value is None else f"{money(value / scale, currency, 0)} {word}" if field.unit == "money"
                    else f"{value:.1f}%" if field.unit == "%" else f"{value:.1f}")
            column.metric(field.label, text, help=field.help)
    st.caption(f"Sector: {info['sector']}. Last yearly report: "
               f"{ui.day(numbers['report']) if numbers['report'] else 'not available'}. “–” means we do "
               "not have the number, or it means nothing here, such as a PE for a loss.")
    facts = database.rows("SELECT field, period_end, value FROM fundamentals WHERE symbol = ? ORDER BY period_end",
                          (symbol,))
    biggest = max((abs(f["value"]) for f in facts if f["field"] == "revenue"), default=0)
    if currency == "INR" and biggest >= 1e12:
        scale, word = 1e12, "lakh crore"
    unit = f"{'₹' if currency == 'INR' else '$'} {word}"
    for column, (field, label) in zip(st.columns(3), {"revenue": "Revenue", "net_income": "Net profit",
                                                    "total_debt": "Total debt"}.items(), strict=True):
        rows = [{"Year to": f["period_end"][:7], f"{label}, {unit}": f["value"] / scale}
                for f in facts if f["field"] == field]
        with column:
            st.markdown(f"**{label}** ({ui.text(unit)})")
            if rows:
                ui.bar_chart(rows, "Year to", f"{label}, {unit}", number=",.2~f" if biggest / scale < 100 else ",.0f")
            else:
                st.write("Not available.")


def research() -> None:
    if info["market"] == "CRYPTO" or info["sector"] == "Index":
        st.write("There is no company behind this, so there is nothing to research here.")
        return
    research_view.draw(symbol)


def price_habits() -> None:
    found = habits.build(symbol)
    if not found["since"]:
        st.write("Too few saved prices for this.")
        return
    st.write(f"How this price has behaved since {ui.day(found['since'])}. The past, not what comes next.")
    st.markdown("**Keeping it for a while**")
    if found["held"]:
        ui.table([{"Kept for": h["name"], "Lost money": habits.often(h["lost_pct"]).capitalize(),
                   "Worst": h["worst_pct"], "Middle": h["middle_pct"], "Best": h["best_pct"]} for h in found["held"]],
                 {"Worst": "change", "Middle": "change", "Best": "change"}, key="habits-held")
        st.caption("Bought on every trading day there was, and looked at again after that time. “Middle” means half of "
                   "the results were better and half worse.")
    else:
        st.write("Too short a history.")
    st.markdown("**Deepest falls**")
    if found["falls"]:
        ui.table([{"High": f["from"], "Low": f["low"], "Fall": f["pct"], "Days down": f["days_down"],
                   "Back at the high": ui.day(f["back"]) if f["back"] else "Not yet",
                   "Days to come back": f"{f['days_back']}" if f["back"] else "–"} for f in found["falls"]],
                 {"High": "date", "Low": "date", "Fall": "change", "Days down": "number"}, key="habits-falls")
    else:
        st.write(f"It has not fallen {habits.DEEP:.0f}% or more from a high in this time.")
    if m := found["market"]:
        st.markdown(f"**In good and bad weeks of the {ui.text(found['index'])}**")
        ui.table([{"Weeks": f"{m[f'{way}_weeks']} weeks when it {word}", found["index"]: m[f"market_{way}_pct"],
                   info["name"]: m[f"own_{way}_pct"]} for way, word in (("up", "rose"), ("down", "fell"))],
                 {found["index"]: "change", info["name"]: "change"}, key="habits-market")
        st.caption(f"Averages. In {m['rose_while_market_fell_pct']:.0f}% of the bad weeks it rose all the same.")
    with st.expander("How this is worked out"):
        st.markdown("\n".join(f"- {n}" for n in found["notes"]))


def dividends() -> None:
    if info["market"] == "CRYPTO":
        st.write("Coins do not pay dividends.")
        return
    market.actions_since({symbol: bars["date"].iloc[0]})
    paid = market.dividends(symbol)
    if not paid:
        known = database.rows("SELECT since FROM actions_checked WHERE symbol = ?", (symbol,))
        st.write(f"No dividends since {ui.day(known[0]['since'])}." if known else "Dividends could not be looked up. "
                 "Try again later.")
        return
    chart_side, list_side = st.columns([3, 2], gap="large")
    years = pd.DataFrame(paid).assign(year=lambda f: f["date"].str[:4]).groupby("year")["amount"].sum()
    with chart_side:
        st.markdown(f"**Paid on one share, by year** ({'₹' if currency == 'INR' else ui.text('$')})")
        ui.bar_chart([{"Year": y, "Paid": v} for y, v in years.items()], "Year", "Paid", number=",.2~f")
    with list_side:
        ui.table([{"Ex-dividend date": p["date"], "Paid on one share": p["amount"]} for p in paid],
                 {"Ex-dividend date": "date", "Paid on one share": "money"}, currency=currency)
    st.caption("Whoever held a share before the ex-dividend date gets the dividend. Before tax, and not adjusted for "
               "later splits.")


def forecast() -> None:
    estimates = forecasts.latest(symbol)
    if not estimates:
        st.write("No forecast yet. Make some on the Forecasts tab.")
        return
    for column, f in zip(st.columns(len(estimates), gap="large"), estimates, strict=True):
        days = f["horizon_days"]
        with column:
            st.markdown(f"**{days} trading day{'s' if days > 1 else ''} after {ui.day(f['as_of'])}**")
            ui.track(f["low"], f["high"], f["predicted_price"],
                     (ui.money(f["low"], currency), ui.money(f["high"], currency)),
                     f"{ui.money(f['predicted_price'], currency)} ({ui.pct(f['change_pct'])})")
            st.caption(f"The line is the likely range. Reliability so far: {f['reliability'].lower()}.")
    st.warning(forecasts.WARNING)


def stories() -> None:
    if items := news.latest([symbol], limit=20):
        ui.show_news(items, by_day=True)
    else:
        st.write("No saved news mentions this.")


names = {"Chart": chart, "Why it moved": explain, "Company": company, "Research": research,
         "Price habits": price_habits, "Dividends": dividends, "News": stories, "Forecast": forecast}
for tab, draw in zip(st.tabs(list(names), on_change="rerun", key="stock-tab"), names.values(), strict=True):
    if tab.open:  # the others are not worked out until they are looked at
        with tab:
            draw()
