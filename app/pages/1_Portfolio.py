from datetime import date

import pandas as pd
import streamlit as st

from app import ui
from brokers import csv_import, zerodha
from engine import config, market, portfolio

ui.page("Portfolio")
if message := st.session_state.pop("portfolio_message", None):
    st.success(message)



def finish_login() -> None:
    """Zerodha sends the user back here with a one-time code in the address."""
    code, state = st.query_params.get("request_token"), st.query_params.get("state", "")
    if not code or config.is_demo():
        return
    st.query_params.clear()
    try:
        with st.spinner("Reading your holdings from Zerodha…"):
            st.session_state["zerodha"] = zerodha.fetch(code, state)
    except zerodha.ZerodhaError as e:
        st.error(str(e))


def review(found: dict) -> None:
    """Show what would change. Nothing is saved until the user agrees."""
    st.subheader("Check your Zerodha holdings")
    changes = zerodha.compare(found["holdings"])
    show = lambda number: f"{number.normalize():f}"  # noqa: E731
    if changes:
        st.dataframe(pd.DataFrame([{
            "Symbol": c["symbol"], "Loaded before": show(c["before"]), "After saving": show(c["after"]),
            "Average price": "–" if c["price"] is None else ui.money(c["price"], "INR"),
            "Already in account": ", ".join(c["elsewhere"]) or "–"} for c in changes]), hide_index=True)
    else:
        st.info("Zerodha lists no holdings.")
    for line in found["check"]:
        st.warning(ui.text(line))
    twice = [c["symbol"] for c in changes if c["elsewhere"]]
    new_twice = [c["symbol"] for c in changes if c["elsewhere"] and not c["before"]]
    leave_out = st.multiselect(
        "Leave out", list(found["holdings"]), default=new_twice,
        help="Shares you already added another way would be counted twice.") if twice else []
    if any(c["before"] > c["after"] for c in changes):
        st.caption("Zerodha does not send the price you sold at, so sold shares are not added to booked profit.")
    save, cancel, _ = st.columns([1, 1, 4])
    if save.button("Save", type="primary", key="zerodha-save"):
        done = zerodha.save(found["holdings"], leave_out)
        del st.session_state["zerodha"]
        st.session_state["portfolio_message"] = (
            f"Zerodha: {done['added']} added, {done['changed']} changed, {done['removed']} removed.")
        st.rerun()
    if cancel.button("Cancel", key="zerodha-cancel"):
        del st.session_state["zerodha"]
        st.rerun()


finish_login()
if "zerodha" in st.session_state:
    review(st.session_state["zerodha"])
    st.stop()

add, load, broker = st.columns(3)
with broker.expander("Load from Zerodha"):
    try:
        if zerodha.is_on():
            st.link_button("Log in to Zerodha", zerodha.login_url(), type="primary")
            st.caption("You log in on Zerodha's own page, then check the list before it is saved. "
                       "Shares bought today appear tomorrow.")
        else:
            st.caption("Not used in demo mode." if config.is_demo() else
                       "To set this up once, run `mi zerodha on` in a terminal.")
    except zerodha.ZerodhaError as e:
        st.error(str(e))
with add.expander("Add a transaction", expanded=not portfolio.transactions()):
    chosen = ui.pick_symbol("RELIANCE")
    with st.form("add", clear_on_submit=True):
        kind = st.selectbox("Type", ["buy", "sell", "bonus", "split"])
        quantity = st.text_input("Quantity", help="For a split: new units for each old one, such as 5")
        price = st.text_input(f"Price of one unit ({chosen['currency']})", help="Not needed for a bonus or split")
        day = st.date_input("Date", max_value=date.today())
        account = st.text_input("Account", "Main")
        note = st.text_area("Why I bought this (optional)")
        if st.form_submit_button("Save", type="primary"):
            try:
                portfolio.add(symbol=chosen["symbol"], type=kind, quantity=quantity, price=price or 0,
                              date=day.isoformat(), account=account, note=note)
            except ValueError as e:
                st.error(str(e))
            else:
                st.session_state["portfolio_message"] = f"Saved {chosen['symbol']}."
                st.rerun()
with load.expander("Import CSV or Excel"):
    st.caption("Columns: symbol, quantity, price, date. Optional: type, note. Dates like 2024-03-05 or 05/03/2024 "
               "(day first). Importing the same file twice does not double your holdings.")
    upload = st.file_uploader("File", type=["csv", "xlsx"], max_upload_size=5)
    import_account = st.text_input("Account for these trades", "Main")
    if upload and st.button("Import", type="primary"):
        try:
            result = csv_import.load(upload.getvalue(), upload.name, import_account)
        except csv_import.ImportProblem as e:
            st.error("Nothing was imported.\n\n" + "\n\n".join(ui.text(line) for line in e.errors[:10]))
        else:
            st.session_state["portfolio_message"] = (
                f"Imported {result['added']} trades, skipped {result['skipped_duplicates']} already imported.")
            st.rerun()

if not portfolio.transactions():
    st.stop()
with st.spinner("Checking prices…"):
    market.freshen(portfolio.owned_symbols())
summary = portfolio.summary()
total = summary["total"]
for column, (label, value, delta) in zip(st.columns(4), [
    ("Value", ui.money(total["value"], "INR", 0), None),
    ("Change in the latest session", ui.signed(total["today_change"], places=0), None),
    ("Paper profit", ui.signed(total["paper_profit"], places=0), ui.pct(total["paper_profit_pct"])),
    ("Booked profit", ui.signed(total["booked_profit"], places=0), None),
], strict=True):
    column.metric(label, value, delta)
for m in summary["not_in_total"]:
    st.warning(f"{m['symbol']}: {m['reason']}")

open_holdings = [h for h in summary["holdings"] if h["quantity"]]
cash = lambda h, key, show=ui.money: "–" if h[key] is None else show(h[key], h["currency"])  # noqa: E731
st.dataframe(pd.DataFrame([{
    "Name": h["name"], "Quantity": f"{h['quantity'].normalize():f}", "Average price": cash(h, "average_price"),
    "Price": cash(h, "price"), "Value": cash(h, "value"), "Latest session": cash(h, "today_change", ui.signed),
    "Paper profit": cash(h, "paper_profit", ui.signed), "%": ui.pct(h["paper_profit_pct"]),
    "Booked profit": cash(h, "booked_profit", ui.signed),
    "Price is": f"{h['price_status']}, {h['price_time'][:16].replace('T', ' ')}" if h["price"] else "missing",
} for h in open_holdings]), hide_index=True)
rate = summary["usd_inr"]
st.caption(" ".join(summary["notes"]))
if rate:
    st.caption(f"1 USD = ₹{rate['rate']} on {rate['date']} ({rate['source']}).")

for column, (label, split) in zip(st.columns(3), summary["split_pct"].items(), strict=True):
    column.markdown(f"**By {label}**")
    for name, share in split.items():
        column.progress(min(float(share) / 100, 1.0), text=f"{config.MARKETS.get(name, name)}: {share:.1f}%")

with st.expander("All transactions"):
    for t in portfolio.transactions():
        text, button = st.columns([6, 1])
        text.markdown(ui.text(f"{t['date']} · {t['type']} {t['quantity']} {t['symbol']} at {t['price']} · "
                              f"{t['account']}" + (" (date loaded, not bought)" if t["source"] == "zerodha" else "")
                              + (f" · {t['note']}" if t["note"] else "")))
        if button.button("Delete", key=f"delete-{t['id']}"):
            try:
                portfolio.delete(t["id"])
            except ValueError as e:
                st.error(f"Cannot delete this. {e}")
            else:
                st.rerun()
