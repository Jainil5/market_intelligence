import pandas as pd
import streamlit as st

from app import ui
from engine import database, forecasts, indicators, market, portfolio, screener
from engine.text import money
from leo import leo
from sources import news

ui.page("Stock")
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
a, b, c, d = st.columns(4)
a.metric(info["name"], ui.money(quote["price"], currency), ui.pct(quote["change_pct"]))
b.metric("Lowest in a year", ui.money(year["low"].min(), currency))
c.metric("Highest in a year", ui.money(year["high"].max(), currency))
if held:
    d.metric("You own", f"{held['quantity'].normalize():f}", help=f"Average buy price "
             f"{ui.money(held['average_price'], currency)}")
else:
    d.metric("You own", "0")
st.caption(f"{quote['status'].capitalize()}, {ui.when(quote)}, from {quote['source']}")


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
    st.write("Leo reads the price, filings and news saved for this, and shows the evidence for what it says.")
    actions = [("Why did it move?", leo.why_moved), ("Explain the chart", leo.explain_chart),
               ("Full walk-through", leo.analyse)]
    for column, (label, action) in zip(st.columns(3), actions, strict=True):
        if column.button(label, width="stretch"):
            with st.spinner("Leo is reading the evidence…"):
                st.session_state["answer"] = (symbol, label, action(symbol))
    if (saved := st.session_state.get("answer")) and saved[0] == symbol:
        st.subheader(saved[1])
        ui.show_answer(saved[2])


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
    st.caption(f"Sector: {info['sector']}. Last yearly report: {numbers['report'] or 'not available'}. “–” means we do "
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


def dividends() -> None:
    if info["market"] == "CRYPTO":
        st.write("Coins do not pay dividends.")
        return
    market.actions_since({symbol: bars["date"].iloc[0]})
    paid = market.dividends(symbol)
    if not paid:
        known = database.rows("SELECT since FROM actions_checked WHERE symbol = ?", (symbol,))
        st.write(f"No dividends since {known[0]['since']}." if known else "Dividends could not be looked up. "
                 "Try again later.")
        return
    st.dataframe(pd.DataFrame([{"Ex-dividend date": p["date"], "Paid on one share": ui.money(p["amount"], currency)}
                               for p in paid]), hide_index=True, width=420)
    st.caption("Whoever held a share before the ex-dividend date gets the dividend. Before tax, and not adjusted for "
               "later splits.")


def forecast() -> None:
    estimates = forecasts.latest(symbol)
    if not estimates:
        st.write("No forecast yet. Make some on the Forecasts tab.")
        return
    for column, f in zip(st.columns(len(estimates)), estimates, strict=True):
        days = f["horizon_days"]
        column.metric(f"{days} trading day{'s' if days > 1 else ''} after {f['as_of']}",
                      ui.money(f["predicted_price"], currency), ui.pct(f["change_pct"]))
        column.caption(f"Likely range {ui.text(ui.money(f['low'], currency))} to "
                       f"{ui.text(ui.money(f['high'], currency))}. Reliability so far: {f['reliability'].lower()}.")
    st.warning(forecasts.WARNING)


def stories() -> None:
    if items := news.latest([symbol], limit=20):
        ui.show_news(items)
    else:
        st.write("No saved news mentions this.")


names = {"Chart": chart, "Why it moved": explain, "Company": company, "Dividends": dividends, "News": stories,
         "Forecast": forecast}
for tab, draw in zip(st.tabs(list(names), on_change="rerun", key="stock-tab"), names.values(), strict=True):
    if tab.open:  # the others are not worked out until they are looked at
        with tab:
            draw()
