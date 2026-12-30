from html import escape

import streamlit as st

from app import ui
from engine import backtest, config, report

ui.page("Backtest")
st.write("Pick a simple rule and see how it would have done on past prices, next to just holding the stock.")
stock, which = st.columns([1, 1], gap="large", vertical_alignment="bottom")
with stock:
    info = ui.pick_symbol("RELIANCE")
rule = which.segmented_control("Rule", list(backtest.RULES), default="trend", required=True,
                               format_func=lambda r: backtest.RULES[r].name)
given = {}
*boxes, cost_box = st.columns(3)
for box, (name, s) in zip(boxes, backtest.RULES[rule].settings.items(), strict=True):
    given[name] = box.number_input(s.label, s.low, s.high, s.default, key=f"backtest-{rule}-{name}")
cost = cost_box.number_input("Cost of each buy or sell, %", 0.0, 5.0, backtest.COST_PCT, 0.05, format="%.2f",
                             help="Taxes and charges on a delivery trade in India are a little over 0.1% each way. The "
                                  "rest is for not getting the exact opening price.")
try:
    with st.spinner("Testing…"):
        r = backtest.run(info["symbol"], rule, given, cost)
except ValueError as e:
    st.info(f"{e}.")
    st.stop()

whole = lambda amount: ui.money(amount, r["currency"], 0)  # noqa: E731
results, ruled, held, index = r["results"], r["results"]["rule"], r["results"]["hold"], r["results"].get("index")
names = {"rule": "The rule", "hold": "Just holding", "index": r["index_name"]}
gap = ruled["became"] - held["became"]
with st.container(key="hero"):
    ui.hero(f"With the rule, {whole(r['started_with'])} became", whole(ruled["became"]),
            f"{whole(abs(gap))} {'more' if gap >= 0 else 'less'}", gap, "than just holding", [
                ("Just holding", whole(held["became"]), "", None),
                *([(r["index_name"], whole(index["became"]), "", None)] if index else [])])
    st.html(f'<div class="story">{r["rule_text"]} Tested on {escape(r["name"])}, {ui.day(r["since"])} to '
            f'{ui.day(r["until"])}.</div>')
    colors = {"rule": "#35b98f", "hold": "#c3cbe0", "index": ui.PALETTE["dark"][ui.NIFTY]}
    ui.line_chart([{"name": names[k], "color": colors[k], "points": points, "fill": k == "rule"}
                   for k, points in r["lines"].items()], unit="₹" if r["currency"] == "INR" else "$", panel=True)

if r["too_few_trades"]:
    count = r["trades_finished"]
    st.warning(f"The rule finished only {count or 'no'} trade{'' if count == 1 else 's'}. That is too few to tell a "
               "good rule from luck.")


def summary() -> None:
    ui.table([{"": names[k], "Became": v["became"], "A year": v["yearly_pct"], "Biggest fall from a high":
               v["biggest_fall_pct"]} for k, v in results.items()],
             {"Became": "money0", "A year": "change", "Biggest fall from a high": "percent"}, currency=r["currency"])
    st.markdown(f"The rule owned the stock {r['time_owned_pct']}% of the time. It finished {r['trades_finished']} "
                f"trades, {r['trades_with_profit']} of them with a profit.")
    if (near := r["similar_settings"])["tests"]:
        st.markdown(ui.text(f"With slightly different numbers, it became {whole(near['lowest'])} to "
                            f"{whole(near['highest'])}. A wide gap means the result depends on luck with the numbers."))


def years() -> None:
    ui.table([{"Year": y, **{names[k]: v["by_year"][y] for k, v in results.items()}} for y in ruled["by_year"]],
             {names[k]: "change" for k in results})
    st.caption("The first and the last year are not whole years.")


def trades() -> None:
    if not r["trades"]:
        st.write("The rule never bought.")
        return
    ui.table([{"Bought": t["bought"], "At": t["bought_at"], "Sold": t["sold"], "Sold at": t["sold_at"],
               "Days": t["days"], "Result": t["result_pct"]} for t in r["trades"][::-1]],
             {"Bought": "date", "At": "money", "Sold": "date", "Sold at": "money", "Result": "change"},
             currency=r["currency"])
    st.caption("Results are after costs. “–” means the rule still owns it. Prices are restated for later splits.")


@st.cache_data(ttl=600, show_spinner="Testing every stock you follow…")
def test_all(code: str, rule: str, given: dict, cost: float) -> dict:
    return backtest.everywhere(code, rule, given, cost)


def everywhere() -> None:
    code = info["market"]
    if code not in backtest.INDEX:
        st.write("This works for Indian and US stocks.")
        return
    w = test_all(code, rule, given, cost)
    if not w["stocks"]:
        st.write("Not enough saved prices. Open the Data tab and press “Download data”.")
        return
    a, b, c = st.columns(3)
    share = lambda n: f"{n / w['stocks'] * 100:.0f}%"  # noqa: E731
    a.metric("Beat just holding", share(w["beat_holding"]), help=f"{w['beat_holding']} of {w['stocks']} stocks")
    b.metric("Made a profit", share(w["made_money"]), help=f"{w['made_money']} of {w['stocks']} stocks")
    c.metric("Had a smaller biggest fall", share(w["smaller_fall"]),
             help=f"{w['smaller_fall']} of {w['stocks']} stocks")
    typical = w["typical"]
    st.markdown(f"Tested on {w['stocks']} stocks in {config.MARKETS[code]}. For the typical one, the rule made "
                f"{typical['rule_pct']:+.1f}% and holding made {typical['hold_pct']:+.1f}%.")
    ui.table([{"Name": x["name"], "The rule": x["rule_pct"], "Just holding": x["hold_pct"],
               "Biggest fall, rule": x["rule_fall_pct"], "Biggest fall, holding": x["hold_fall_pct"],
               "Trades": x["trades"]} for x in w["rows"]],
             {"The rule": "change", "Just holding": "change", "Biggest fall, rule": "percent",
              "Biggest fall, holding": "percent"}, symbols=[x["symbol"] for x in w["rows"]], key="backtest-everywhere")
    left = f" {w['skipped']} stocks were left out, because their saved prices are too short." if w["skipped"] else ""
    st.caption(" ".join(w["notes"]) + left)


def save_report() -> None:
    st.write("The whole test in one file: the result, the chart, all three rules side by side, every year, every "
             "trade, and the same rule on every stock you follow.")
    wanted = (info["symbol"], rule, tuple(given.items()), cost, r["until"])
    if st.button("Make the report", type="primary"):
        with st.spinner("Testing every rule and every stock…"):
            found = report.build(info["symbol"], rule, given, cost)
            state["report"] = (wanted, report.html(found), report.excel(found))
    if (made := state.get("report")) and made[0] == wanted:
        name = f"backtest-{info['symbol']}-{rule}-{r['until']}"
        web, sheet, _ = st.columns([1, 1, 2])
        web.download_button("Save as a web page", made[1], f"{name}.html", "text/html", width="stretch")
        sheet.download_button("Save as Excel", made[2], f"{name}.xlsx", width="stretch")
        st.caption("The web page opens in any browser. To get a PDF, print it and choose “Save as PDF”.")


state = st.session_state
tabs = {"Summary": summary, "On every stock": everywhere, "Year by year": years, "Every trade": trades,
        "Report": save_report}
for tab, draw in zip(st.tabs(list(tabs), on_change="rerun", key="backtest-tab"), tabs.values(), strict=True):
    if tab.open:
        with tab:
            draw()
st.caption(ui.text(" ".join(ui.nice_days(n) for n in r["notes"])
                   + " What worked in the past may not work again. This is not advice."))
ui.chart_credit()
