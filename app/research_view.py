"""The Research tab on the Stock page: both sides of a company, what could go wrong, and the user's own reason."""

import time

import streamlit as st

from app import ui
from engine import outside, portfolio, report, research
from engine.text import money
from leo import debate

TOPIC = {"profit_margin_pct": "Profit margin", "return_on_equity_pct": "Return on equity",
         "revenue_growth_pct": "Revenue growth"}


def _big(value: float, currency: str) -> str:
    size, word = (1e7, "crore") if currency == "INR" else (1e9, "billion")
    return f"{money(value / size, currency, 0 if abs(value / size) >= 100 else 1)} {word}"


def _side(title: str, points: list[dict], empty: str) -> None:
    st.subheader(title)
    if not points:
        st.write(empty)
    for p in points:
        source = f"[{ui.text(p['source'])}]({p['url']})" if p["url"] else ui.text(p["source"])
        when = f", {ui.day(p['time'])}" if p["time"] else ""
        st.markdown(f"{ui.text(ui.nice_days(p['text']))}  \n:gray[{source}{when}]")


def _argue(r: dict) -> None:
    key = ("debate", r["symbol"], r["day"], r["reason"])
    st.subheader("Let both sides argue")
    if (said := st.session_state.get("debate")) is None or said[0] != key:
        st.write("The AI on your computer speaks for the company, then against it, and each answers the other. It can "
                 "only use the facts on this page, the chart and saved news. It takes a few minutes.")
        if not st.button("Start", type="primary", icon=":material/forum:", key="start-debate"):
            return
        with st.status("Reading the facts…") as status:
            said = st.session_state["debate"] = (key, debate.run(r, lambda words: status.update(label=words)))
            status.update(label="Finished", state="complete")
        st.rerun()
    found = said[1]
    if not found["ai"]:
        st.info("The AI on your computer is not running, so there is no debate. The two lists above are what it would "
                "have argued from. The README tells you how to turn it on.")
        del st.session_state["debate"]
        return
    for turn in found["turns"]:
        st.markdown(f"**{turn['who']}**")
        st.markdown(ui.text(ui.nice_days(turn["text"])))
    if found["left_out"]:
        st.caption(f"Left out, because they failed our checks: {found['left_out']}.")
    if found["turns"]:
        with st.expander("Evidence"):
            for e in found["evidence"]:
                link = f" [Open original]({e['url']})" if e["url"] else ""
                st.markdown(f"**{e['id']}** {ui.text(ui.nice_days(e['text']))}  \n:gray[{ui.text(e['source'])}]{link}")


def _results(r: dict) -> None:
    if not r["results"]:
        return
    st.subheader("Newest results")
    rows = []
    for name, label in (("quarter", "Quarter to"), ("year", "Year to")):
        for what in ("revenue", "profit"):
            if (found := r["results"].get(name)) and (c := found[what]):
                rows.append({"Period": f"{label} {ui.day(found['end'])}", "What": "Revenue" if what == "revenue" else
                             "Net profit", "Now": _big(c["now"], r["currency"]),
                             "A year before": _big(c["before"], r["currency"]), "Change": c["change_pct"]})
    ui.table(rows, {"Change": "change"}, key="research-results")


def _peers(r: dict) -> None:
    if not (p := r["peers"]):
        return
    st.subheader("Next to similar companies")
    line = lambda name, c: {  # noqa: E731
        "Name": name, "Market value": _big(c["market_cap"], r["currency"]) if c.get("market_cap") else "–",
        "PE": c["pe_ratio"], "Price to book": c["price_to_book"], "Profit margin": c["profit_margin_pct"],
        "Return on equity": c["return_on_equity_pct"], "Revenue growth": c["revenue_growth_pct"],
        "1 year": c["change_1y_pct"]}
    ui.table([line(r["name"], p["me"]), line("Typical of the others", p["typical"]),
              *(line(c["name"], c) for c in p["others"])],
             {"PE": "number", "Price to book": "number", "Profit margin": "percent", "Return on equity": "percent",
              "Revenue growth": "change", "1 year": "change"},
             symbols=[r["symbol"], None, *(c["symbol"] for c in p["others"])], key="research-peers")


def _price(r: dict) -> None:
    st.subheader("What today's price takes for granted")
    usual = r["price_assumes"]
    if usual["growth_pct"] is None and "price_of_all" not in usual:
        st.write(f"{usual['reason']}.")
        return
    a, b, c = st.columns([1, 1, 2], vertical_alignment="bottom")
    wanted = a.number_input("Return you want a year, %", 4.0, 30.0, usual["wanted_pct"], .5, key="research-wanted")
    after = b.number_input(f"Growth after {usual['years']} years, %", 0.0, 8.0, usual["after_pct"], .5,
                           key="research-after", help="A business cannot outgrow its whole country for ever, so this "
                                                      "is usually below the growth of the economy.")
    if after >= wanted:
        st.warning("The return you want must be higher than the growth afterwards.")
        return
    growth = research.assumed_growth(usual["cash"], usual["price_of_all"], wanted, after)
    c.metric(f"Cash flow must grow, each year for {usual['years']} years",
             "Outside -50% to 100%" if growth is None else f"{growth:.0f}%")
    past = usual["past_growth_pct"]
    st.caption(ui.text(f"It starts from {_big(usual['cash'], r['currency'])} a year, the average free cash flow of the "
                       "last three years. " + (f"For comparison, revenue changed by {past:+.0f}% a year over the last "
                                               f"{usual['past_years']} years. " if past is not None else "")
                       + "This turns the price into a question about the future. It is not a value for the share, and "
                         "a small change in either box moves it a lot."))


def _risk(r: dict) -> None:
    if not (k := r["risk"]):
        return
    st.subheader("What could go wrong with the price")
    a, b, c, d = st.columns(4)
    a.metric("Deepest fall in a year", f"{k['fall_pct']:.0f}%",
             help=f"From {ui.day(k['fall_from'])} to {ui.day(k['fall_to'])}. "
                  + (f"It was back on {ui.day(k['recovered'])}." if k["recovered"] else "It is not back yet."))
    b.metric("A bad day", f"{k['bad_day_pct']:.1f}%", help="On 1 day in 20 it fell this much or more.")
    c.metric("Worst day", f"{k['worst_day_pct']:.1f}%", help=ui.day(k["worst_day"]))
    if k["with_index"] is not None:
        d.metric(f"For each 1% of the {k['index']}", f"{k['with_index']:.1f}%",
                 help="How much it usually moves when the whole market moves by 1%.")


def _outside(r: dict) -> None:
    around = r["outside"]
    mood = around["mood"]
    if not mood and not around["bets"] and not around["problems"]:
        return
    st.subheader("What people say and bet")
    if line := outside.mood_line(mood):
        st.write(line)
    elif mood:
        st.write("Too few people on StockTwits said in the past week whether they expect the price to rise or fall.")
    for b in around["bets"]:
        st.markdown(ui.text(outside.bet_line(b)))
    for problem in around["problems"]:
        st.caption(ui.text(problem) + ".")
    st.caption("This is background, so it is on neither side. A crowd that agrees is often wrong.")


def _reason(r: dict) -> None:
    held = any(p["symbol"] == r["symbol"] and p["quantity"] for p in portfolio.positions())
    st.subheader("Why you own it" if held else "What makes it interesting to you")
    with st.form("research-reason", border=False):
        words = st.text_area("In your own words", r["reason"], max_chars=2000, key=f"reason-{r['symbol']}",
                             placeholder="Such as: sales will grow because it is opening new factories",
                             help="Kept on this computer and in your backups.")
        if st.form_submit_button("Save"):
            research.save_reason(r["symbol"], words)
            st.session_state.pop("research", None)
            st.rerun()
    if b := r["since_bought"]:
        for c in b["changes"]:
            st.markdown(ui.text(f"- {c['what']}: {_big(c['then'], r['currency'])} in the last report before you first "
                                f"bought ({ui.day(c['then_end'])}), {_big(c['now'], r['currency'])} now "
                                f"({ui.day(c['now_end'])})."))
    if r["reason"]:
        st.markdown("Three questions to test it:\n"
                    "1. Which point under “Against it” would hurt this reason most?\n"
                    "2. Suppose the price is a third lower in a year. What is the likeliest cause?\n"
                    "3. What would you have to see in the next results to change your mind?")


def draw(symbol: str) -> None:
    key = (symbol, int(time.time()) // 300)  # comparing with every company takes seconds, so keep it five minutes
    if (kept := st.session_state.get("research")) is None or kept[0] != key:
        with st.spinner("Looking at both sides…"):
            kept = st.session_state["research"] = (key, research.build(symbol, remember=True))
    r = kept[1]
    left, right = st.columns(2, gap="large")
    with left:
        _side("For it", r["for"], "None of our rules found anything for it.")
    with right:
        _side("Against it", r["against"], "None of our rules found anything against it. That does not mean there is "
                                          "nothing.")
    if (s := r["since_last"]) and (s["new"] or s["gone"]):
        with st.container(border=True):
            st.markdown(f"**Since you looked on {ui.day(s['day'])}**")
            for word, points in (("New", s["new"]), ("No longer true", s["gone"])):
                for p in points:
                    st.markdown(f"- {word}, {p['side']} it: {ui.text(ui.nice_days(p['text']))}")
    _argue(r)
    _results(r)
    _peers(r)
    _price(r)
    _risk(r)
    _outside(r)
    _reason(r)
    if r["missing"]:
        st.caption("Not covered: " + ui.nice_days("; ".join(r["missing"])) + ".")
    with st.expander("How this is worked out"):
        st.markdown("\n".join(f"- {n}" for n in r["notes"]))
    said = st.session_state.get("debate")
    turns = said[1]["turns"] if said and said[0][1] == r["symbol"] else []
    st.download_button("Save as a page", lambda: report.research_html(r, turns), f"{r['symbol']}-{r['day']}.html",
                       "text/html", help="One web page to keep or print.")
    st.caption("Both sides, for you to weigh. It is not advice.")
