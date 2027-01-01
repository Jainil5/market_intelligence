from datetime import date, timedelta
from decimal import Decimal

import pandas as pd
import streamlit as st

from app import ui
from brokers import csv_import, tradebook, zerodha
from engine import backup, checkup, config, database, fund_returns, funds, market, portfolio, returns, tax, wealth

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
    for c in changes:
        if c["imported"] and c["imported"] != c["after"]:
            st.warning(f"{c['symbol']}: Zerodha says {show(c['after'])}, but your imported trades add up to "
                       f"{show(c['imported'])}. Import a newer tradebook to bring it up to date.")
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


def review_trades(found: dict) -> None:
    st.subheader("Check your tradebook")
    show = lambda number: f"{number.normalize():f}"  # noqa: E731
    if found["stocks"]:
        st.dataframe(pd.DataFrame([{
            "Symbol": s["symbol"], "Trades": s["trades"], "New": s["new"], "You hold now": show(s["held"]),
            "Splits and bonuses added": ", ".join(s["splits"]) or "–",
            "Takes the place of": "Holding loaded from Zerodha" if s["replaces"] else "–"}
            for s in found["stocks"]]), hide_index=True)
    if found["left_out"]:
        st.warning(f"Not imported, because the trades do not add up: {len(found['left_out'])}. "
                   "Anything already loaded for them stays as it is.")
        st.dataframe(pd.DataFrame([{"Symbol": s["symbol"], "Why": s["reason"]} for s in found["left_out"]]),
                     hide_index=True)
        st.caption("The tradebook does not list shares from an IPO, a transfer from another broker, or a company that "
                   "was broken up. To fix one, add it as a transaction in the account “Zerodha”, then import again.")
    if found["skipped"]:
        st.caption(f"Skipped {found['skipped']} trades that are not shares, such as futures and options.")
    save, cancel, _ = st.columns([1, 1, 4])
    if save.button("Save", type="primary", key="trades-save", disabled=not found["stocks"]):
        try:
            done = tradebook.save(found)
        except ValueError as e:
            st.error(f"Nothing was saved. {ui.text(str(e))}")
        else:
            del st.session_state["trades"]
            st.session_state["portfolio_message"] = f"Saved {done['new']} new trades in {done['stocks']} stocks."
            st.rerun()
    if cancel.button("Cancel", key="trades-cancel"):
        del st.session_state["trades"]
        st.rerun()


def against_nifty() -> None:
    show = {"Shares": shares_against_nifty, "Mutual funds": funds_against_nifty}
    if not have_trades or not funds.holdings():
        show["Shares" if have_trades else "Mutual funds"]()
        return
    show[st.segmented_control("What to compare", list(show), default="Shares", required=True, key="nifty-what",
                              label_visibility="collapsed")]()


def the_answer(r: dict) -> None:
    """The four figures and the sentence, the same for shares and for funds."""
    rate = lambda value: "–" if value is None else f"{value:+.1f}%"  # noqa: E731
    mine, index, gain, ahead = st.columns(4)
    mine.metric("Your return a year", rate(r["yearly_pct"]))
    index.metric("Nifty 50 a year, same money", rate(r["nifty_yearly_pct"]))
    gain.metric("Your profit", ui.signed(r["gain"], places=0))
    ahead.metric("Nifty 50 profit, same money", ui.signed(r["nifty_gain"], places=0))
    word = "more" if r["ahead_by"] >= 0 else "less"
    ahead_by = ui.text(ui.money(abs(r["ahead_by"]), "INR", 0))
    st.markdown(f"Since {ui.day(r['since'])}, you made **{ahead_by} {word}** than if you had put the same money "
                "into the Nifty 50 on the same days, and taken it out when you sold.")
    if r["too_short"]:
        st.caption(returns.TOO_SHORT)
    elif r["yearly_pct"] is None or r["nifty_yearly_pct"] is None:
        st.caption("There is no single return a year for this pattern of buying and selling.")


def funds_against_nifty() -> None:
    with st.spinner("Comparing your funds with the Nifty 50…"):
        market.freshen(["NIFTY50"])
        funds.latest()
        r = fund_returns.against_nifty()
    if r["funds"]:
        the_answer(r)
        st.markdown("**By fund**")
        ui.table([{
            "Name": f["name"], "Kind": f["kind"] or "–", "Held": "Yes" if f["held"] else "Sold", "Since": f["since"],
            "Put in": f["put_in"], "Profit": f["gain"], "Nifty 50, same money": f["nifty_gain"],
            "Difference": f["ahead_by"], "A year": f["yearly_pct"], "Nifty 50 a year": f["nifty_yearly_pct"]}
            for f in r["funds"]],
            {"Since": "date", "Put in": "money0", "Profit": "gain0", "Nifty 50, same money": "gain0",
             "Difference": "gain0", "A year": "change", "Nifty 50 a year": "change"},
            column_config={"Name": st.column_config.TextColumn(width=300)}, key="nifty-funds")
        if any(f["too_short"] for f in r["funds"]) and not r["too_short"]:
            st.caption("No return a year is shown for a fund until your money has been in it long enough to mean "
                       "something.")
        st.caption(f"Up to {ui.day(r['until'])}, the newest fund price. " + " ".join(r["notes"]))
    else:
        st.info("This needs the dates and amounts of your instalments. Import a detailed fund statement on the Money "
                "leaks page, or add a fund there with its buy date and the amount you paid.")
        if st.button("Open Money leaks", type="tertiary", icon=":material/water_drop:"):
            st.switch_page("screens/leaks_page.py")
    left_out([{"symbol": f["name"], "reason": f["reason"]} for f in r["left_out"]])


def shares_against_nifty() -> None:
    with st.spinner("Comparing with the Nifty 50…"):
        r = returns.against_nifty()
        past = returns.history() if r["stocks"] else {"days": []}
    if not r["stocks"]:
        st.info("This needs the dates you bought. Download your tradebook from Zerodha Console and use "
                "“Import CSV or Excel” on the “Add or import” tab.")
    else:
        the_answer(r)
        if len(past["days"]) > 1:
            colors = ui.PALETTE[ui.theme()]
            profit = lambda key: [(d["date"], round(d[key] - d["put_in"], 2)) for d in past["days"]]  # noqa: E731
            st.markdown("**Profit, day by day**")
            ui.line_chart([{"name": "Yours", "color": colors[ui.YOURS], "points": profit("yours")},
                           {"name": "Same money in the Nifty 50", "color": colors[ui.NIFTY],
                            "points": profit("nifty")}], unit="₹")
        st.markdown("**By stock**")
        ui.table([{
            "Name": s["name"], "Held": "Yes" if s["held"] else "Sold", "First bought": s["since"],
            "Bought for": s["put_in"], "Profit": s["gain"], "Dividends in it": s["dividends"],
            "Nifty 50, same money": s["nifty_gain"], "Difference": s["ahead_by"],
            "A year": s["yearly_pct"], "Nifty 50 a year": s["nifty_yearly_pct"]} for s in r["stocks"]],
            {"First bought": "date", "Bought for": "money0", "Profit": "gain0", "Dividends in it": "money0",
             "Nifty 50, same money": "gain0", "Difference": "gain0", "A year": "change", "Nifty 50 a year": "change"},
            symbols=[s["symbol"] for s in r["stocks"]], key="nifty-stocks")
        if r["unknown_dividends"]:
            st.warning(f"Dividends could not be looked up for {', '.join(r['unknown_dividends'])}, so your return may "
                       "be too low. Try again later.")
        st.caption(" ".join(r["notes"]))
    left_out(r["left_out"])


def left_out(stocks: list[dict]) -> None:
    if stocks:
        with st.expander(f"Not counted here: {len(stocks)}"):
            for s in stocks:
                st.markdown(ui.text(f"{s['symbol']}: {s['reason']}."))


def dividends() -> None:
    with st.spinner("Looking up dividends…"):
        d = returns.dividends()
    if d["payments"]:
        a, b, _ = st.columns([1, 1, 2])
        a.metric("Dividends in the past year", ui.money(d["past_year"], "INR", 0))
        b.metric("Dividends since you started", ui.money(d["total"], "INR", 0))
        st.markdown("**By year** (₹)")
        ui.bar_chart([{"Year": year, "Dividends, ₹": amount} for year, amount in d["by_year"].items()],
                     "Year", "Dividends, ₹", color=ui.PALETTE[ui.theme()][ui.YOURS])
        ui.table([{
            "Ex-dividend date": p["date"], "Name": p["name"], "Your units": p["units"],
            "Paid on one": ui.money(p["per_share"], p["currency"]), "You got": p["amount"]} for p in d["payments"]],
            {"Ex-dividend date": "date", "Your units": "number", "You got": "money"},
            column_config={"Paid on one": st.column_config.TextColumn(alignment="right")})
        st.caption("Worked out from your trades and Yahoo's list, before tax. The money usually arrives a few weeks "
                   "after the ex-dividend date. Check your bank statement for the exact amount.")
    elif d["left_out"]:
        st.info("This needs the dates you bought. Import your tradebook on the “Add or import” tab.")
    else:
        st.write("None of your stocks has paid a dividend while you held it.")
    if d["unknown"]:
        st.warning(f"Could not look up {', '.join(d['unknown'])}. Try again later.")
    left_out(d["left_out"])


def taxes() -> None:
    with st.spinner("Matching your sales to what you bought…"):
        found = tax.summary()
    if found["questions"]:
        with st.container(border=True):
            st.markdown("**Were these extra shares a bonus or a split?**")
            st.markdown("Tax treats them differently, and the tradebook does not say. After a split, the face value on "
                        "your statement is smaller. After a bonus, it is the same.")
            for q in found["questions"]:
                words, bonus, split = st.columns([4, 1, 1], vertical_alignment="center")
                words.markdown(ui.text(f"{q['name']}, {ui.day(q['date'])}: each share became {q['new_for_each_old']}"))
                for column, kind in ((bonus, "bonus"), (split, "split")):
                    if column.button(kind.capitalize(), key=f"tax-{q['symbol']}-{q['date']}-{kind}", width="stretch"):
                        tax.answer(q["symbol"], q["date"], kind)
                        st.rerun()
    years = {y["year"]: y for y in found["years"]}
    pick, save = st.columns([3, 1], vertical_alignment="bottom")
    name = pick.selectbox("Financial year, April to March", list(years), key="tax-year",
                          format_func=lambda y: y if years[y]["finished"] else f"{y}, so far")
    y = years[name]
    save.download_button("Save as Excel", tax.excel(name), f"capital-gains-{name}.xlsx", width="stretch")
    for line in tax.warnings(found, y):
        st.warning(ui.text(line))
    short, long, same, paid = st.columns(4)
    short.metric("Short-term gains", ui.signed(y["short"]["net"], places=0), help="Held for 12 months or less")
    long.metric("Long-term gains", ui.signed(y["long"]["net"], places=0), help="Held for more than 12 months")
    same.metric("Same-day trades", ui.signed(y["same_day"]["net"], places=0),
                help="Bought and sold on one day. This is business income, taxed at your own slab rate")
    paid.metric("Dividends", ui.money(y["dividends"], "INR", 0),
                help="Taxed at your own slab rate" if y["dividends_taxed"] else "Tax-free for you before April 2020")
    inr = lambda amount: ui.text(ui.money(amount, "INR", 0))  # noqa: E731
    if y["short_loss_used_on_long"]:
        st.markdown(f"{inr(y['short_loss_used_on_long'])} of your short-term loss lowers your long-term gains.")
    if y["limit"] is None:
        st.markdown("Long-term gains on shares sold on an exchange were tax-free before April 2018.")
    else:
        st.progress(float(y["limit_used"] / y["limit"]),
                    text=f"{inr(y['limit_used'])} of the {inr(y['limit'])} tax-free limit for long-term gains is used")
        if y["long_above_limit"]:
            st.markdown(f"**{inr(y['long_above_limit'])}** of your long-term gains is above the limit.")
    lost = [f"{inr(y[f'{k}_loss_left'])} {word}" for k, word in (("short", "short-term"), ("long", "long-term"))
            if y[f"{k}_loss_left"]]
    if lost:
        st.markdown(f"Loss left over: {' and '.join(lost)}. It can lower gains in the next eight years, if you file "
                    "your return on time.")
    if y["by_rate"]:
        st.caption("Rates by day of sale, before using losses: " + ", ".join(
            f"{tax.KINDS[r['kind']].lower()} {r['rate_pct'].normalize():f}% on {ui.text(ui.signed(r['net'], places=0))}"
            for r in y["by_rate"]) + ". Surcharge and cess come on top.")
    if y["sales"]:
        st.markdown("**Every sale**, with the oldest shares counted as sold first")
        ui.table([{
            "Kind": tax.KINDS[s["kind"]], "Name": s["name"], "Units": s["units"], "Bought": s["bought"],
            "Sold": s["sold"], "Days held": s["days"], "Cost": s["cost"], "Received": s["received"], "Gain": s["gain"],
            "Remark": s["remark"]} for s in y["sales"]],
            {"Units": "number", "Bought": "date", "Sold": "date", "Cost": "money0", "Received": "money0",
             "Gain": "gain0"})
    elif not y["waiting"]:
        st.write("You sold no Indian shares in this year.")
    settled = [(symbol, day, kind) for (symbol, day), kind in sorted(tax.answers().items())]
    if settled:
        with st.expander("Your answers about bonus shares and splits"):
            for symbol, day, kind in settled:
                words, change = st.columns([5, 1], vertical_alignment="center")
                other = "split" if kind == "bonus" else "bonus"
                words.markdown(ui.text(f"{symbol}, {ui.day(day)}: {kind}"))
                if change.button(f"It was a {other}", key=f"tax-change-{symbol}-{day}"):
                    try:
                        tax.answer(symbol, day, other)
                    except database.NotFound as e:
                        st.error(str(e))
                    else:
                        st.rerun()
    left_out(found["left_out"])
    with st.expander("How this is worked out"):
        st.markdown("\n".join(f"- {n}" for n in found["notes"]))
        st.markdown(f"Rules checked on {ui.day(found['rules_checked'])}: "
                    + ", ".join(f"[{title}]({link})" for title, link in found["sources"].items()) + ".")
    st.caption("A summary to check against your broker's tax report. It is not a tax return, and it does not work out "
               "the tax you owe.")


def add_or_import() -> None:
    if st.button("Add mutual funds", type="tertiary", icon=":material/add:",
                 help="Import a fund statement or add one fund, on the Money leaks page."):
        st.switch_page("screens/leaks_page.py")
    add, load, broker = st.columns(3)
    with broker.container(border=True):
        st.markdown("**Load from Zerodha**")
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
    with add.container(border=True):
        st.markdown("**Add a transaction**")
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
    with load.container(border=True):
        st.markdown("**Import CSV or Excel**")
        st.caption("Columns: symbol, quantity, price, date. Optional: type, note. Dates like 2024-03-05 or 05/03/2024 "
                   "(day first). Importing the same file twice does not double your holdings.")
        st.caption("Zerodha: in Console, open Reports, then Tradebook, and download Equity as CSV. One file covers at "
                   "most a year, so add a file for every year here together.")
        uploads = st.file_uploader("Files", type=["csv", "xlsx"], max_upload_size=5, accept_multiple_files=True)
        files = [(u.getvalue(), u.name) for u in uploads]
        from_zerodha = bool(files) and all(tradebook.is_tradebook(*f) for f in files)
        if from_zerodha:
            if st.button("Check these trades", type="primary"):
                try:
                    with st.spinner("Checking your trades, and looking up splits and bonus shares…"):
                        st.session_state["trades"] = tradebook.plan(files)
                except csv_import.ImportProblem as e:
                    st.error("Nothing was imported.\n\n" + "\n\n".join(ui.text(line) for line in e.errors[:10]))
                else:
                    st.rerun()
        elif len(files) > 1:
            st.info("Import one file at a time, unless they are all Zerodha tradebooks.")
        else:
            import_account = st.text_input("Account for these trades", "Main")
        if len(files) == 1 and not from_zerodha and st.button("Import", type="primary"):
            try:
                result = csv_import.load(*files[0], import_account)
            except csv_import.ImportProblem as e:
                st.error("Nothing was imported.\n\n" + "\n\n".join(ui.text(line) for line in e.errors[:10]))
            else:
                st.session_state["portfolio_message"] = (
                    f"Imported {result['added']} trades, skipped {result['skipped_duplicates']} already imported.")
                st.rerun()


def holdings() -> None:
    with st.spinner("Checking prices…"):
        market.freshen(["NIFTY50", *portfolio.owned_symbols()])
        problems = funds.latest() if funds.holdings() else []
    summary = portfolio.summary()
    whole = wealth.build(summary)
    with st.container(key="hero"):
        ui.total_hero(whole)
    for line in problems:
        st.warning(f"{line}.")
    for m in summary["not_in_total"]:
        st.warning(f"{m['symbol']}: {m['reason']}")

    open_holdings = [h for h in summary["holdings"] if h["quantity"]]
    open_holdings.sort(key=lambda h: -(h["value_inr"] or 0))
    priced = [h for h in open_holdings if h["price"]]
    status = {f"{h['price_status']}, {ui.when({'time': h['price_time']})}" for h in priced}
    if open_holdings:
        if whole["mutual_funds"]:
            st.subheader("Shares and crypto" if any(h["market"] == "CRYPTO" for h in open_holdings) else "Shares")
        ui.table([{
            "Name": h["name"], "Quantity": h["quantity"], "Average price": h["average_price"], "Price": h["price"],
            "3 months": ui.trend(h["symbol"]), "Value": h["value"], "Latest session": h["today_change"],
            "Paper profit": h["paper_profit"], "Paper profit, %": h["paper_profit_pct"],
            "Booked profit": h["booked_profit"],
            **({"Price is": f"{h['price_status']}, {ui.when({'time': h['price_time']})}" if h["price"] else "missing"}
               if len(status) > 1 or len(priced) < len(open_holdings) else {}),
        } for h in open_holdings],
            {"Quantity": "number", "Average price": "money", "Price": "money", "3 months": "trend", "Value": "money0",
             "Latest session": "gain0", "Paper profit": "gain0", "Paper profit, %": "change",
             "Booked profit": "gain0"}, currency=[h["currency"] for h in open_holdings],
            symbols=[h["symbol"] for h in open_holdings], key="holdings")
        st.caption("Click a row to open the stock."
                   + (f" Prices: {status.pop()}." if len(status) == 1 and len(priced) == len(open_holdings) else ""))

    if whole["mutual_funds"]:
        fund_holdings(whole)
    parts = {label: split for label, split in summary["split_pct"].items() if len(split) > 1}  # 100% says nothing
    for column, (label, split) in zip(st.columns(max(len(parts), 1), gap="large"), parts.items(), strict=False):
        with column:
            st.subheader(f"By {label}" + (", without mutual funds" if whole["mutual_funds"] else ""))
            ui.shares([(config.MARKETS.get(name, name), float(share)) for name, share in split.items()])
    rate = summary["usd_inr"]
    if open_holdings:
        st.caption(" ".join(summary["notes"])
                   + (f" 1 USD = ₹{rate['rate']} on {ui.day(rate['date'])} ({rate['source']})." if rate else ""))


def fund_holdings(whole: dict) -> None:
    f, total = whole["mutual_funds"], whole["total"]["value"]
    st.subheader("Mutual funds")
    if f["funds"]:
        ui.table([{"Name": h["name"], "Kind": h["kind"] or "–", "Units": h["units"], "Price": h["nav"],
                   "Value": h["value"], "Newest day": h["change"], "Paper profit": h["paper_profit"],
                   "Paper profit, %": h["paper_profit_pct"], "Share of all": h["value"] / total * 100}
                  for h in f["funds"]],
                 {"Units": "number", "Price": "money", "Value": "money0", "Newest day": "gain0",
                  "Paper profit": "gain0", "Paper profit, %": "change", "Share of all": "percent"},
                 column_config={"Name": st.column_config.TextColumn(width=370)}, key="fund-holdings")
        late = [h["name"] for h in f["funds"] if h["nav_date"] < (
            date.fromisoformat(f["date"]) - timedelta(days=wealth.OLD_DAYS)).isoformat()]
        st.caption(f"Prices from {ui.day(f['date'])}. Funds have one price a day, published at night."
                   + (f" Older price: {'; '.join(late)}." if late else "")
                   + (f" No buy price is known, so no profit is counted, for {'; '.join(f['no_cost'])}."
                      if f["no_cost"] else ""))
    for m in f["not_in_total"]:
        st.warning(ui.text(f"Not in the total: {m['name']}. {m['reason']}."))
    if st.button("See what your funds cost you", type="tertiary", icon=":material/water_drop:"):
        st.switch_page("screens/leaks_page.py")


def check_up() -> None:
    ui.shares_only()
    with st.spinner("Looking at how your holdings move…"):
        market.freshen(portfolio.owned_symbols())
        c = checkup.build()
    if not c["holdings"]:
        st.info("None of your holdings has a price yet. Open the Data tab and press “Download data”.")
        return
    inr = lambda amount: ui.money(abs(amount), "INR", 0)  # noqa: E731
    top, swing, alike, worst = c["holdings"][0], c["swing"], c["alike"], c["worst"]
    first, second, third, fourth = st.columns(4)
    first.metric("Largest holding", f"{top['share_pct']:.0f}%", help=top["name"])
    if alike:
        second.metric(f"Your {alike['holdings']} holdings move like", f"{alike['like_separate']:.1f} separate ones",
                      help="As many unrelated holdings of equal size would swing this much. It is lower when your "
                           "holdings rise and fall together, or when one is much larger than the rest.")
    if swing:
        third.metric("A usual week, up or down", inr(swing["usual_week"]),
                     help=f"In half of the past {swing['weeks']} weeks it moved less than this. The worst week lost "
                          f"{inr(swing['worst_week'])}.")
    if worst:
        fourth.metric("Worst fall since " + ui.day(c["tested_since"]).split(" ", 1)[1], f"-{inr(worst['amount'])}",
                      help=f"If you had held today's mix: {worst['pct']:.0f}% from {ui.day(worst['from'])} to "
                           f"{ui.day(worst['to'])}")

    st.subheader("Where your money is")
    big = c["sectors"] and max(c["sectors"].items(), key=lambda kv: kv[1])
    st.markdown(ui.text(f"{top['name']} is {top['share_pct']:.0f}% of your {funds.shares_or_money()}. " + (
        f"Your three largest holdings are {c['top_three_pct']:.0f}%. " if len(c["holdings"]) > 3 else "")
        + f"The largest sector is {big[0]}, with {big[1]:.0f}%."))
    caused = swing["caused_pct"] if swing else {}
    ui.table([{"Name": h["name"], "Sector": h["sector"], "Value": h["value"],
               "Share": h["share_pct"],
               **({"Share of the ups and downs": caused.get(h["symbol"])} if swing else {})} for h in c["holdings"]],
             {"Value": "money0", "Share": "percent",
              **({"Share of the ups and downs": "percent"} if swing else {})},
             symbols=[h["symbol"] for h in c["holdings"]], key="checkup-holdings")
    if swing:
        st.caption("Ups and downs: how much of the weekly swings of your total each holding caused. A minus means it "
                   "usually moved the other way and made them smaller.")

    if c["falls"]:
        st.subheader("If a bad market came again")
        st.markdown("The Nifty 50's deepest falls in the prices saved here, and what the holdings you have today would "
                    "have done in the same days.")
        ui.table([{"From": f["from"], "To": f["to"], "Nifty 50": f["nifty_pct"], "Your holdings": f["pct"],
                   "In rupees": f["amount"], "Lost most": f["hardest"][0]["name"] if f["hardest"] else "–"}
                  for f in c["falls"]],
                 {"From": "date", "To": "date", "Nifty 50": "change", "Your holdings": "change", "In rupees": "gain0"})
        if new := sorted({name for f in [*c["falls"], worst] if f for name in f["assumed"]}):
            st.caption(f"{', '.join(new)} had no prices for some of these days. There, it is counted as moving with "
                       "the Nifty 50.")

    if alike:
        st.subheader("What moves together")
        if alike["pairs"]:
            ui.table([{"One": p["a_name"], "Other": p["b_name"], "How alike": p["match"]} for p in alike["pairs"]],
                     {"How alike": "number"})
            st.caption("1 means they always rose and fell together, 0 means no link. Pairs from "
                       f"{checkup.ALIKE} up are listed.")
        else:
            st.write("No two of your holdings moved closely together in the past two years.")

    st.subheader("Tell me when one stock gets large")
    share, save, _ = st.columns([2, 1, 3], vertical_alignment="bottom")
    chosen = share.number_input(f"Largest holding, % of your {funds.shares_or_money()}", 1, 99,
                                int(c["limit_pct"]) if c["limit_pct"] else None,
                                placeholder="Off", help="You get a message when a stock grows past this. Clear it to "
                                                        "turn it off. Index funds are not counted.")
    if save.button("Save", key="save-limit", width="stretch"):
        checkup.set_limit(chosen)
        st.session_state["portfolio_message"] = (
            f"You will get a message when a stock is above {chosen}% of your "
            f"{funds.shares_or_money()}." if chosen else
            "The message about large holdings is off.")
        st.rerun()
    for m in c["not_counted"]:
        st.warning(f"{m['symbol']}: {m['reason']}")
    st.caption(" ".join(c["notes"]) + " This describes your portfolio. It is not advice.")


def trades() -> None:
    history = portfolio.transactions()[::-1]
    pick, save = st.columns([3, 1], vertical_alignment="bottom")
    only = pick.selectbox("Stock", ["All", *sorted({t["symbol"] for t in history})], width=320)
    save.download_button("Save all as Excel", backup.trades_excel, f"my-trades-{date.today()}.xlsx", width="stretch",
                         help="Your trades and holdings. You can import the file again on “Add or import”.")
    history = [t for t in history if only in ("All", t["symbol"])]
    names = {t["symbol"]: database.instrument(t["symbol"]) for t in history}
    traded = lambda t: t["type"] in ("buy", "sell")  # noqa: E731
    row = ui.table([{
        "Date": t["date"], "Type": t["type"].capitalize(), "Name": names[t["symbol"]]["name"],
        "Quantity": t["quantity"], "Price": t["price"] if traded(t) else None,
        "Amount": Decimal(str(t["quantity"])) * Decimal(str(t["price"])) if traded(t) else None,
        "Account": t["account"] + (" (date loaded, not bought)" if t["source"] == "zerodha" else ""),
        "Note": t["note"] or ""} for t in history],
        {"Date": "date", "Quantity": "number", "Price": "money", "Amount": "money0"},
        currency=[names[t["symbol"]]["currency"] for t in history], pick=True, key=f"trades-{only}-{len(history)}")
    if row is None:
        st.caption("Tick a row to delete it.")
        return
    t = history[row]
    words, button = st.columns([5, 1], vertical_alignment="center")
    words.markdown(ui.text(f"Delete this trade? {ui.day(t['date'])}: {t['type']} {t['quantity']} {t['symbol']}"))
    if button.button("Delete", key="delete-trade", width="stretch"):
        try:
            portfolio.delete(t["id"])
        except ValueError as e:
            st.error(f"Cannot delete this. {e}")
        else:
            st.session_state["portfolio_message"] = "Deleted."
            st.rerun()


finish_login()
if "trades" in st.session_state:
    review_trades(st.session_state["trades"])
    st.stop()
if "zerodha" in st.session_state:
    review(st.session_state["zerodha"])
    st.stop()

have_trades = bool(portfolio.transactions())
if not have_trades and not funds.holdings():
    st.write("Add what you own to see its value, your return and your dividends.")
    add_or_import()
    st.stop()
names = {"Holdings": holdings, "Check-up": check_up, "Against the Nifty 50": against_nifty, "Dividends": dividends,
         "Tax": taxes, "Trades": trades, "Add or import": add_or_import}
if not have_trades:  # the other tabs are about trades in shares
    names = {k: names[k] for k in ("Holdings", "Against the Nifty 50", "Add or import")}
key = "portfolio-tab" if have_trades else "portfolio-tab-funds"
for tab, draw in zip(st.tabs(list(names), on_change="rerun", key=key), names.values(), strict=True):
    if tab.open:  # the others are not worked out until they are looked at
        with tab:
            draw()
