from datetime import date

import streamlit as st

from app import ui
from brokers import cas
from engine import database, funds, leaks

ui.page("Money leaks")
inr = lambda amount: ui.money(amount, "INR", 0)  # noqa: E731
plural = lambda n, word: f"{n} {word}{'' if n == 1 else 's'}"  # noqa: E731
if message := st.session_state.pop("leaks_message", None):
    st.success(message)


def review(found: dict) -> None:
    """What the statement says. Nothing is saved until the user agrees."""
    st.subheader("Check your funds")
    held = [h for h in found["holdings"] if h["units"]]
    st.markdown(f"{plural(len(held), 'fund')} held on {ui.day(found['to'])}, and "
                f"{len(found['holdings']) - len(held)} sold before then.")
    if held:
        ui.table([{"Fund": h["name"], "Folio": h["folio"] or "–", "Units": h["units"],
                   "Value": h["units"] * h["nav"] if h["nav"] else None,
                   "Entries": sum(1 for e in h["entries"] if e["date"])} for h in held],
                 {"Units": "number", "Value": "money0", "Entries": "number"})
    if found["kind"] == "summary":
        st.info("This statement has no purchases in it, so only the yearly cost can be worked out. Ask for a detailed "
                "one to see what it has cost so far.")
    if found["doubts"]:
        st.warning(f"{plural(found['doubts'], 'line')} in this statement did not add up. Compare the units above with "
                   "the PDF.")
    if funds.statement():
        st.caption("This takes the place of your last statement. Funds added by hand stay.")
    save, cancel, _ = st.columns([1, 1, 4])
    if save.button("Save", type="primary", width="stretch"):
        funds.save_statement(found)
        del st.session_state["statement"]
        st.rerun()
    if cancel.button("Cancel", width="stretch"):
        del st.session_state["statement"]
        st.rerun()


def load() -> None:
    left, right = st.columns([3, 2], gap="large")
    with left:
        st.subheader("Import a statement")
        st.markdown(f"1. Open [the CAMS statement page]({cas.ORDER}). It covers KFintech's funds too.\n"
                    "2. Choose **Detailed**, a period from before your first purchase until today, and **with zero "
                    "balance folios**.\n3. Pick a password. The PDF comes by email.")
        with st.form("statement-form", border=False):
            file = st.file_uploader("Statement (PDF)", type="pdf", max_upload_size=15)
            password = st.text_input("Its password", type="password")
            if st.form_submit_button("Read statement", type="primary") and file:
                try:
                    with st.spinner("Reading your statement…"):
                        st.session_state["statement"] = cas.read(file.getvalue(), password)
                except cas.StatementError as e:
                    st.error(f"{e}.")
                else:
                    st.rerun()
        st.caption("It is read on this computer. The PDF, its password, your name and your PAN are not saved. "
                   "Statements from NSDL and CDSL work too, without the past cost.")
    with right:
        st.subheader("Or add one fund")
        words = st.text_input("Fund name", placeholder="Such as flexi cap growth")
        found = []
        if words.strip():
            with st.spinner("Looking for funds…"):
                problems = [] if database.rows("SELECT 1 FROM funds LIMIT 1") else funds.refresh()
            found = funds.search(words)
            if not found:
                st.info(problems[0] + "." if problems else "No fund has these words in its name.")
        if found:
            with st.form("one-fund", border=False):
                fund = st.selectbox("Fund", found, format_func=lambda f: f["name"])
                units = st.text_input("Units")
                paid = st.text_input("Amount paid, ₹ (optional)", help="Needed to work out your profit.")
                bought = st.date_input("Bought on (optional)", None, min_value=date(1990, 1, 1), max_value=date.today(),
                                       format="DD/MM/YYYY")
                if st.form_submit_button("Add fund"):
                    try:
                        funds.add(fund["code"], units.replace(",", ""), bought.isoformat() if bought else "",
                                  paid.replace(",", ""))
                    except ValueError as e:
                        st.error(f"{e}.")
                    else:
                        st.session_state["leaks_message"] = f"Added {fund['name']}."
                        st.rerun()


def cost(found: dict) -> None:
    regular = [h for h in found["holdings"] if h["plan"] == "regular"]
    unsure = [h for h in found["holdings"] if h["plan"] == "unknown"]
    with st.container(key="hero"):
        ui.hero("Extra cost of your regular plans", f"{inr(found['yearly'])} a year",
                note=f"Next to the direct plans of the same funds. Fund prices from {ui.day(found['prices_from'])}"
                if found["prices_from"] else "",
                facts=[("Extra cost so far", inr(found["so_far"]), "", None),
                       ("All your funds", inr(found["value"]), "", None),
                       ("In regular plans", inr(found["regular_value"]), "", None)])
    if not regular:
        st.success("None of your funds could be matched to a cheaper plan." if unsure else
                   "All your funds are already in the cheaper plan, so nothing leaks here.")
    else:
        st.subheader("Where it goes")
        ui.table([{"Fund": h["name"], "Value": h["value"], "Extra a year": h["yearly_pct"], "In rupees": h["yearly"],
                   "So far": h["so_far"], "SIP instalment": h["sip"]["amount"] if h["sip"] and h["sip"]["running"]
                   else None} for h in regular],
                 {"Value": "money0", "Extra a year": "percent", "In rupees": "money0", "So far": "money0",
                  "SIP instalment": "money0"},
                 column_config={"Fund": st.column_config.TextColumn(width="large")})
        if found["older_units"]:
            st.caption("Some units were bought before your statement begins, so their past cost is not counted.")
        ahead(regular)
        moving(found["moving"])
    if unsure:
        with st.expander(f"Not compared: {len(unsure)}"):
            st.write("No direct plan could be matched with certainty, or the fund is too new or has closed.")
            for h in unsure:
                st.markdown(f"- {ui.text(h['name'])}, {inr(h['value'])}")


def ahead(regular: list[dict]) -> None:
    st.subheader("If nothing changes")
    a, b, c = st.columns([1, 1, 2], vertical_alignment="bottom")
    years = a.number_input("Years", 1, 40, 10)
    growth = b.number_input("Growth a year, %", 0.0, 20.0, 8.0, step=1.0,
                            help="A number you choose. Nobody knows what funds will earn.")
    c.metric("Extra cost by then", inr(sum(leaks.later(h["yearly_pct"], h["value"], years, growth) for h in regular)),
             help="On the money you have in regular plans today, without new instalments, if the gap stays the same.")


def moving(m: dict | None) -> None:
    if not m:
        return
    st.subheader("What moving would cost")
    if m["funds"]:
        a, b, c = st.columns(3)
        a.metric("Tax if all moved today", inr(m["tax"]), help="Moving to a direct plan counts as a sale.")
        b.metric("Gains on paper", inr(m["long"] + m["short"]), help=f"{inr(m['long'])} long-term and "
                                                                     f"{inr(m['short'])} short-term.")
        c.metric("Time to earn the tax back", "None needed" if not m["tax"] else plural(m["months"], "month")
                 if m["months"] else "–", help="How long the saved cost takes to make up for the tax. Without a move, "
                                           "much of this tax would come later, on the day you sell.")
        st.markdown(f"{inr(m['limit_left'])} of this year's tax-free limit for long-term gains is unused. Gains below "
                    "it are not taxed, so the day and the amount change the tax.")
    if m["left_out"]:
        st.caption("No tax is worked out for: " + ui.text("; ".join(m["left_out"])) + ". The buy dates or prices are "
                   "missing, or the fund is not taxed like shares.")
    if m.get("locked"):
        st.caption("Partly locked for three years: " + ui.text("; ".join(m["locked"])) + ".")
    st.caption("Several reports say SEBI had fund houses stop charging an exit load on this kind of move. "
               f"[Read one]({leaks.SOURCES['No exit load on a switch to the direct plan of the same fund']}), and "
               "check with your fund house.")


def more(found: dict) -> None:
    nothing = True
    if found["same_kind"]:
        nothing = False
        st.subheader("Funds that do the same job")
        for g in found["same_kind"]:
            with st.container(border=True):
                st.markdown(f"**{ui.text(g['kind'])}:** {len(g['funds'])} funds, {inr(g['value'])}")
                for f in g["funds"]:
                    st.markdown(f"- {ui.text(f['name'])}, {inr(f['value'])}")
        st.caption("Funds of one kind choose from the same set of shares or bonds, so a second one often adds little "
                   "spread.")
    if found["behind"]:
        nothing = False
        st.subheader("Behind the typical fund")
        ui.table([{"Fund": b["name"], "Kind": b["kind"],
                   **{f"{p['years']} years, {who}": p[key] for p in b["periods"]
                      for who, key in (("yours", "own"), ("typical", "typical"))}} for b in found["behind"]],
                 {f"{y} years, {who}": "change" for y in (3, 5) for who in ("yours", "typical")},
                 column_config={"Fund": st.column_config.TextColumn(width="large")})
        st.caption("Growth a year, next to the middle fund of its kind in the same plan. Closed funds are not in it, "
                   "which makes the typical fund look a little better. Past growth says little about the future.")
    if found["sips"]:
        nothing = False
        st.subheader("Your SIPs")
        ui.table([{"Fund": s["name"], "Instalment": s["amount"], "Last paid": s["last"],
                   "Now": "Running" if s["running"] else "Stopped", "Plan": leaks.PLANS[s["plan"]]}
                  for s in sorted(found["sips"], key=lambda s: not s["running"])],
                 {"Instalment": "money0", "Last paid": "date"},
                 column_config={"Fund": st.column_config.TextColumn(width="large")})
        st.caption("A SIP counts as stopped when there was no instalment in the last "
                   f"{leaks.SIP_DAYS} days of your statement.")
    paid = found["charges"]
    if any(paid.values()):
        nothing = False
        st.subheader("Taken off in the last year of your statement")
        cells = st.columns(4)
        for cell, key, label, words in zip(
                cells, ("stamp_duty_tax", "stt_tax", "tds_tax", "dividend_payout"),
                ("Stamp duty", "Securities tax", "TDS", "Paid out to you"),
                ("0.005% of what you buy.", "Charged when you sell equity funds.",
                 "You can claim this against your income tax.",
                 "Payouts from IDCW options. They are added to your income and taxed at your own rate."), strict=True):
            cell.metric(label, inr(paid[key]), help=words)
    if found["small"]:
        nothing = False
        st.subheader("Small and forgotten")
        for h in found["small"]:
            st.markdown(f"- {ui.text(h['name'])}, {inr(h['value'])}. Last entry {ui.day(h['last'])}.")
    if nothing:
        st.write("Nothing else stood out.")
    st.subheader("Not checked")
    for line in found["not_checked"]:
        st.markdown(f"- {line}")


def manage(found: dict) -> None:
    load()
    st.divider()
    st.subheader("Your funds in the app")
    if s := found["statement"]:
        st.caption(f"Statement from {ui.day(s['from'])} to {ui.day(s['to'])}." if s["from"] else
                   f"Statement of {ui.day(s['to'])}.")
    row = ui.table([{"Fund": h["name"], "Folio": h["folio"] or "–", "Plan": leaks.PLANS[h["plan"]], "Units": h["units"],
                     "Value": h["value"], "From": "By hand" if h["source"] == "hand" else "Statement"}
                    for h in found["holdings"]], {"Units": "number", "Value": "money0"}, pick=True,
                   key=f"funds-{len(found['holdings'])}",
                   column_config={"Fund": st.column_config.TextColumn(width="large")}) if found["holdings"] else None
    a, b, _ = st.columns([2, 2, 3])
    if row is not None and a.button("Remove ticked fund", width="stretch"):
        funds.remove(found["holdings"][row]["id"])
        st.rerun()
    with b.popover("Remove everything", width="stretch"):
        st.write("This removes all funds and the statement from the app.")
        if st.button("Remove", key="remove-all"):
            funds.remove()
            st.rerun()


if "statement" in st.session_state:
    review(st.session_state["statement"])
    st.stop()
if not funds.holdings():
    st.write("Many mutual funds quietly cost more than they need to. Add yours to see how much, in rupees.")
    load()
    st.stop()
waiting = st.empty()
with waiting.status("Checking fund prices…") as status:
    problems = funds.refresh(lambda words: status.update(label=words))
    report = leaks.build()
waiting.empty()
for line in problems:
    st.warning(f"{line}.")
if not report["has_prices"]:
    st.info("The cost can be worked out once fund prices can be downloaded from AMFI.")
tabs = {"Cost": cost, "Other findings": more, "Funds": manage}
for tab, draw in zip(st.tabs(list(tabs), on_change="rerun", key="leaks-tab"), tabs.values(), strict=True):
    if tab.open:
        with tab:
            draw(report)
st.download_button("Save the report as Excel", lambda: leaks.excel(report), f"money-leaks-{date.today()}.xlsx")
with st.expander("How this is worked out"):
    for note in report["notes"]:
        st.markdown(f"- {note}")
    st.markdown(" ".join(f"[{name}]({url})." for name, url in report["sources"].items()))
