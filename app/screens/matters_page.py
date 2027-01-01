import streamlit as st

from app import ui
from engine import funds, portfolio, redflags, tax, taxwatch
from leo import detective, monthly, mywhy, worry

ui.page("What matters")
inr = lambda amount: ui.money(amount, "INR", 0)  # noqa: E731
if not portfolio.owned_symbols():
    st.write("This tab watches what you own, so it needs your trades first.")
    if st.button("Add what you own", type="primary"):
        st.switch_page("screens/portfolio.py")
    st.stop()


def item(i: dict, key: str) -> None:
    """One thing to look at: what, why, and where it was said."""
    with st.container(border=True):
        serious = i.get("level") == redflags.SERIOUS
        top = st.container(horizontal=True, horizontal_alignment="distribute", vertical_alignment="center")
        name = f"**{ui.text(ui.nice_days(i['title']))}**"
        if i["symbol"] and top.button(name, key=f"item-{key}", type="tertiary", help="Open this stock",
                                      icon=":material/warning:" if serious else ":material/visibility:"):
            ui.open_stock(i["symbol"])
        if not i["symbol"]:
            top.markdown(name)
        if serious:
            top.markdown(":red-badge[Serious]", width="content")
        if i["text"]:
            st.markdown(ui.text(ui.nice_days(i["text"])))
        if (i["url"] or "").startswith("https://"):
            st.markdown(f"[Open the notice]({i['url']}) :gray[{ui.text(i['source'])}]")


def look() -> None:
    with st.spinner("Checking what you own…"):
        found = worry.build()
    st.subheader(worry.headline(found))
    if found["prices_old"]:
        st.info("Your prices are more than four days old. Open the Data tab and press “Download data”.")
    else:
        st.markdown(ui.text(found["today"]))
    for n, i in enumerate(found["look"]):
        item(i, f"look-{n}")
    st.caption(f"{found['notices_checked']} notices from companies you own were checked for the past week.")
    if found["aside"]:
        with st.expander(f"Put aside: {len(found['aside'])}"):
            for i in found["aside"]:
                st.markdown(f"{ui.text(ui.nice_days(i['title']))}  \n:gray[{ui.text(i['aside'].capitalize())}]")
    on = st.toggle("One message a day", value=found["one_message"],
                   help="Unusual moves, tax dates, large holdings and tomorrow's dates come as one message at 8 in the "
                        "evening, and only if there is something to say. Your own price alerts and serious warnings "
                        "still come at once.")
    if on != found["one_message"]:
        worry.set_one_message(on)
        st.rerun()


def why() -> None:
    ui.shares_only()
    with st.spinner("Working out what moved your money…"):
        found = mywhy.build()
    if not found["holdings"]:
        st.write("Nothing you own has a price for the latest session yet.")
        return
    st.markdown(ui.text(mywhy.line(found)))
    st.caption(f"Latest session: {ui.day(found['date'])}")
    cells = st.columns(4)
    for cell, (label, key, words) in zip(cells, (
            ("Your holdings", "total", "All of it together"),
            ("The market", "market", "If each share had moved like the typical stock of its market"),
            ("Sectors", "sectors", "The extra that their sectors moved"),
            ("The stocks themselves", "own", "What is left")), strict=True):
        known = key != "sectors" or any(h["sector_known"] for h in found["holdings"])
        cell.metric(label, ui.signed(found[key], places=0) if known else "–", help=words)
    ui.table([{"Name": h["name"], "Change": h["change_pct"], "For you": h["change"], "The market": h["market"],
               "Its sector": h["sector_part"] if h["sector_known"] else None, "Itself": h["own"]}
              for h in found["holdings"]],
             {"Change": "change", **dict.fromkeys(("For you", "The market", "Its sector", "Itself"), "gain0")},
             symbols=[h["symbol"] for h in found["holdings"]], key="why")
    if not any(h["sector_known"] for h in found["holdings"]):
        st.caption("Sectors are worked out once the closing prices of that day are downloaded for most stocks.")
    st.subheader("What was reported at the same time")
    for n, h in enumerate(h for h in found["holdings"] if h["reason"]):
        with st.container(border=True):
            if st.button(f"**{ui.text(h['name'])}** {ui.text(ui.signed(h['change'], places=0))}", key=f"why-{n}",
                         type="tertiary", icon=":material/candlestick_chart:", help="Open this stock"):
                ui.open_stock(h["symbol"])
            for e in h["evidence"]:
                ui.evidence_line(e)
            st.caption(ui.text(h["reason"] if h["reason"] in (detective.NO_REASON, detective.NOT_SAVED)
                               else f"Evidence: {h['strength']}. {h['reason']}"))
    for name in sorted({m["symbol"] for m in found["not_counted"]}):
        st.caption(f"Not counted: {ui.text(name)}.")
    st.caption(" ".join(found["notes"]))


def flags() -> None:
    owned = portfolio.owned_symbols()
    top = st.container(horizontal=True, vertical_alignment="bottom")
    whose = top.segmented_control("Companies", ["What I own", "All I follow"], default="What I own", required=True)
    days = top.selectbox("Period", [30, 90, 365], format_func=lambda d: f"Past {d} days", width=180)
    found = redflags.find(owned if whose == "What I own" else None, days)
    if whose == "What I own":
        st.caption(f"{redflags.checked(owned, days)} notices from {len(owned)} companies were checked.")
    if not found:
        st.write("No warning signs in the titles of their notices.")
    for level, name in redflags.LEVELS.items():
        rows = [f for f in found if f["level"] == level]
        if not rows:
            continue
        st.subheader(f"{name}: {len(rows)}")
        if level == redflags.SERIOUS:
            for n, f in enumerate(rows[:20]):
                item({**f, "title": f"{f['name']}: {f['label'].lower()}",
                      "text": f"{f['meaning']} Notice of {f['date']}: {f['title']}"}, f"flag-{n}")
        else:
            ui.table([{"Day": ui.day(f["date"]), "Name": f["name"], "What": f["label"], "Title": f["title"],
                       "Notice": f["url"]} for f in rows], {}, symbols=[f["symbol"] for f in rows], key="flags",
                     column_config={"Title": st.column_config.TextColumn(width="large"),
                                    "Notice": st.column_config.LinkColumn(display_text="Open", width=70)})
    with st.expander("What is looked for"):
        for r in redflags.RULES:
            st.markdown(f"**{r.label}.** {r.meaning}")
        st.markdown("**A large seller.** One name sold shares worth ₹1 crore or more in NSE's lists of large trades. "
                    "These are saved from the day you start the app.")
    st.caption("Found by the words in each title, so some things are missed and some flags mean little. Open the "
               "notice before you believe a flag. Companies only started being checked when you first downloaded data.")


def taxes() -> None:
    found = taxwatch.build()
    if not found["owns_shares"]:
        st.write("This is about Indian shares, and you own none now.")
        return
    a, b, c = st.columns(3)
    a.metric(f"Tax on sales so far, {found['year']}", inr(found["tax_so_far"]),
             help="At the plain rates, on Indian shares only")
    b.metric("Tax-free limit left", inr(found["limit_left"]),
             help=f"Long-term gains up to {inr(found['limit'])} a year are not taxed")
    c.metric("Days left in this tax year", found["days_left"], help=f"It ends on {ui.day(found['year_ends'])}")
    if found["waiting_sales"]:
        st.warning(f"Not complete: sales of {', '.join(found['waiting_sales'])} are not counted yet. See the Tax tab "
                   "on the Portfolio page.")
    if found["limit_worth"]:
        st.markdown(ui.text(f"You have {inr(found['long_on_paper'])} of long-term gains on paper. This year's unused "
                            f"limit would cover tax of up to {inr(found['limit_worth'])} on them. What is not used by "
                            f"{ui.day(found['year_ends'])} is gone."))
    st.subheader("Turning long-term soon")
    if found["turning_long"]:
        ui.table([{"From": ui.day(t["long_from"]), "Name": t["name"], "Units": t["units"], "Gain now": t["gain"],
                   "Tax if sold before": t["tax_before"], "Tax from that day": t["tax_from_then"],
                   "Difference": t["difference"]} for t in found["turning_long"]],
                 {"Units": "number", **dict.fromkeys(("Gain now", "Tax if sold before", "Tax from that day",
                                                     "Difference"), "money0")},
                 symbols=[t["symbol"] for t in found["turning_long"]], key="turning")
        st.caption("The later tax can be lower still, because part of it may fall under the yearly limit.")
    else:
        st.write(f"No shares with a gain pass 12 months in the next {taxwatch.SOON} days.")
    st.subheader("Losses on paper")
    if found["losses"]:
        ui.table([{"Name": x["name"], "Oldest units": x["units"], "Short-term": x["short"], "Long-term": x["long"],
                   "Less tax this year": x["less_tax"]} for x in found["losses"]],
                 {"Oldest units": "number", "Short-term": "gain0", "Long-term": "gain0",
                  "Less tax this year": "money0"},
                 symbols=[x["symbol"] for x in found["losses"]], key="losses")
        st.caption("Each row is on its own. Together they lower the tax by less than their sum once the gains are used "
                   "up.")
    else:
        st.write("None of your losses on paper would lower this year's tax, because you have booked no gains that are "
                 "taxed." if not found["tax_so_far"] else "None of your holdings has a loss that would lower it.")
    st.subheader("Dates")
    for d in found["dates"]:
        st.markdown(f"**{ui.day(d['date'])}** {d['what']}.")
    st.caption("Advance tax applies if your tax for the year, after TDS, is ₹10,000 or more. "
               f"[The rule]({found['source']})")
    for x in found["left_out"]:
        st.caption(ui.text(f"{x['symbol']} is not here. {x['reason']}."))
    if found["check_type"]:
        st.caption(f"Check what these are: {', '.join(found['check_type'])}. Gold, silver and debt funds are taxed in "
                   "other ways.")
    st.caption(" ".join(found["notes"]) + f" Rates checked on {ui.day(tax.RULES_CHECKED)}.")


def review() -> None:
    ui.shares_only()
    possible = monthly.months()
    if not possible:
        st.write("The first review comes after the month of your first trade has ended.")
        return
    month = st.selectbox("Month", possible, format_func=monthly.name, width=240)
    with st.spinner("Reading the month…"):
        found = monthly.build(month)
    st.markdown(ui.text(monthly.verdict(found)))
    if not (f := found["figures"]):
        return
    a, b, c = st.columns(3)
    a.metric(f"Your {funds.shares_or_money()}", ui.signed(f["gain"], places=0))
    b.metric("The same in the Nifty 50", ui.signed(f["nifty_gain"], places=0))
    c.metric("New money put in", inr(f["put_in"]))
    if found["changes"]:
        st.subheader("What changed")
        for n, change in enumerate(found["changes"]):
            item(change, f"change-{n}")
    if found["check"]:
        st.subheader("One thing to check")
        item(found["check"], "check")
    if len(found["quarter"]) == 3:
        st.subheader("The quarter")
        ui.table([{"Month": q["name"], "Yours": q["gain"], "Nifty 50": q["nifty_gain"],
                   "Difference": q["gain"] - q["nifty_gain"]} for q in found["quarter"]],
                 dict.fromkeys(("Yours", "Nifty 50", "Difference"), "gain0"))
    if found["not_counted"]:
        st.caption(f"Not counted: {', '.join(found['not_counted'])}.")
    st.caption("The review of the last month also comes as a message on the 1st, or on the first day the app is on.")


names = {"Look at": look, "Why it moved": why, "Red flags": flags, "Tax dates": taxes, "Monthly review": review}
for tab, draw in zip(st.tabs(list(names), on_change="rerun", key="matters-tab"), names.values(), strict=True):
    if tab.open:
        with tab:
            draw()
