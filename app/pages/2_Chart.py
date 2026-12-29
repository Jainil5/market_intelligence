import streamlit as st

from app import ui
from engine import forecasts, indicators, market, portfolio
from leo import leo
from sources import news

ui.page("Chart")
info = ui.pick_symbol()
symbol = info["symbol"]
with st.spinner("Checking the price…"):
    quote = market.fresh_quote(symbol)
bars = market.candles(symbol)
if not quote or bars.empty:
    st.error("No prices for this yet. The price source could not be reached; try again in a while.")
    st.stop()

price, controls = st.columns([1, 3])
price.metric(info["name"], ui.money(quote["price"], info["currency"]), ui.pct(quote["change_pct"]))
price.caption(f"{quote['status'].capitalize()} · {ui.when(quote)} · {quote['source']}")
a, b = controls.columns(2)
timeframe = a.segmented_control("Each candle is", ["1d", "1w", "1mo"], default="1d", required=True,
                                format_func={"1d": "1 day", "1w": "1 week", "1mo": "1 month"}.get)
style = b.segmented_control("Style", ["Candles", "Line"], default="Candles", required=True)
chosen = controls.pills("Indicators", ["EMA 20", "EMA 50", "Bollinger Bands", "Volume", "RSI", "MACD"],
                        selection_mode="multi", default=["EMA 20", "Volume"])
held = next((p for p in portfolio.positions() if p["symbol"] == symbol and p["quantity"]), None)
if held:
    price.caption(f"Your average buy price: {ui.money(held['average_price'], info['currency'])}")
panes = [c for c in chosen if c in ("Volume", "RSI", "MACD")]
ui.price_chart(indicators.add_all(indicators.resample(bars, timeframe)), style=style,
               overlays=[c for c in chosen if c not in panes], panes=panes,
               buy_price=float(held["average_price"]) if held else None, height=400 + 110 * len(panes))

buttons = st.columns(3)
actions = [("Why did it move?", leo.why_moved), ("Explain this chart", leo.explain_chart),
           ("Full walk-through", leo.analyse)]
for column, (label, action) in zip(buttons, actions, strict=True):
    if column.button(label, width="stretch"):
        with st.spinner("Leo is reading the evidence…"):
            st.session_state["answer"] = (symbol, label, action(symbol))
if (saved := st.session_state.get("answer")) and saved[0] == symbol:
    st.subheader(saved[1])
    ui.show_answer(saved[2])

if estimates := forecasts.latest(symbol):
    st.subheader("Model estimate")
    for column, f in zip(st.columns(len(estimates)), estimates, strict=True):
        days = f["horizon_days"]
        column.metric(f"{days} trading day{'s' if days > 1 else ''} after {f['as_of']}",
                      ui.money(f["predicted_price"], info["currency"]), ui.pct(f["change_pct"]))
        column.caption(f"Likely range {ui.money(f['low'], info['currency'])} to "
                       f"{ui.money(f['high'], info['currency'])}. Reliability so far: {f['reliability'].lower()}.")
    st.caption(forecasts.WARNING)

st.subheader("News")
if items := news.latest([symbol], limit=5):
    ui.show_news(items)
else:
    st.write("No saved news mentions this.")
