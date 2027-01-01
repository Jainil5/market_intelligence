"""Leo, the lead agent. Asks the data, news and research agents for facts, then has the local AI explain them.

Python decides which agents to ask and how strong the evidence is. The AI only turns evidence into sentences,
and its answer is shown only if it passes leo/checks.py. Without the AI, the evidence itself is the answer.
"""

import json
import re
from datetime import date

from engine import (
    backtest,
    checkup,
    config,
    database,
    events,
    fund_returns,
    funds,
    habits,
    holdings_research,
    leaks,
    market,
    outside,
    portfolio,
    redflags,
    results_day,
    returns,
    tax,
    taxwatch,
    whatif,
)
from engine import research as company_research
from engine.evidence import Evidence, as_dicts, number
from engine.text import money, moved
from leo import checks, client, detective, monthly, mywhy, prompts, worry
from leo.agents import DataAgent, NewsAgent, ResearchAgent
from leo.agents import strength as _strength
from sources import news as news_source

NO_REASON = "No clear reason found."
NO_ADVICE = "I can't tell you whether to buy, sell or keep anything, but here are the facts."

data, news, research = DataAgent(), NewsAgent(), ResearchAgent()


def _explain(question: str, evidence: list[Evidence], length: str = "two or three",
             use_ai: bool = True) -> tuple[str, str]:
    """(text, who wrote it). Two tries, then plain evidence."""
    issues: list[str] = []
    for _ in range(2 if use_ai else 0):
        answer = client.write(prompts.SYSTEM.format(length=length), prompts.user(question, evidence, issues))
        if answer is None:
            break
        issues = checks.problems(answer, evidence)
        if not issues:
            return answer, "ai"
    return " ".join(f"{e.text} [{e.id}]" for e in evidence), "evidence only"


def _answer(question: str, evidence: list[Evidence], strength: str | None = None, length: str = "two or three",
            empty: str = "I have no saved data about that yet. Refresh prices and news, then ask again.",
            use_ai: bool = True) -> dict:
    if not evidence:
        return {"text": empty, "strength": strength, "written_by": "evidence only", "evidence": []}
    number(evidence)
    text, author = _explain(question, evidence, length, use_ai)
    return {"text": text, "strength": strength, "written_by": author, "evidence": as_dicts(evidence)}


def try_ai(question: str, evidence: list[Evidence]) -> dict:
    """The local AI's answer to a test question, held to the same rules as every answer, and what was wrong with it."""
    number(evidence)
    answer = client.write(prompts.SYSTEM.format(length="two or three"), prompts.user(question, evidence, []))
    if answer is None:
        return {"text": "", "problem": "It gave an error or took more than three minutes."}
    return {"text": answer, "problem": "; ".join(checks.problems(answer, evidence)) or None}


def why_moved(symbol: str, use_ai: bool = True) -> dict:
    """Why did it move? With a strength label worked out in Python."""
    info = database.instrument(symbol)
    symbol = info["symbol"]
    move = data.move(symbol)
    if not move:
        return {"symbol": symbol, **_answer("", [], "Unclear")}
    facts, stories = data.price(symbol), news.around(symbol, move["date"])
    strength, reason = _strength(move, stories)
    if strength == "Unclear":
        number(facts)
        result = {"text": f"{NO_REASON} " + " ".join(f"{e.text} [{e.id}]" for e in facts),
                  "strength": strength, "written_by": "evidence only", "evidence": as_dicts(facts)}
    else:
        result = _answer(f"Why did {info['name']} move on {move['date']}?", facts + stories, strength,
                         use_ai=use_ai)
    with database.connect() as db:
        db.execute("INSERT INTO explanations (symbol,date,text,strength,evidence,created_at) VALUES (?,?,?,?,?,?)",
                   (symbol, move["date"], result["text"], strength, json.dumps(result["evidence"]), database.now()))
    return {"symbol": symbol, "date": move["date"], "strength_reason": reason, **result}


def explain_chart(symbol: str) -> dict:
    info = database.instrument(symbol)
    market.fresh_quote(info["symbol"])
    return {"symbol": info["symbol"], **_answer(f"Explain the chart of {info['name']} in simple words.",
                                                data.chart(info["symbol"]), length="three or four")}


def analyse(symbol: str) -> dict:
    """Trend, levels, volume, news and risk, plus fundamentals and the model's estimate."""
    info = database.instrument(symbol)
    s = info["symbol"]
    evidence = data.price(s) + data.chart(s) + data.fundamentals(s) + news.recent([s], limit=4) + data.forecast(s)
    return {"symbol": s, **_answer(f"Walk through {info['name']}: trend, levels, volume, news and risk.",
                                   evidence, length="five or six")}


def portfolio_today() -> dict:
    """Why is my portfolio up or down today? Split into the market, sectors and the stocks themselves."""
    found = mywhy.build()
    if not found["holdings"]:
        return _answer("", [], empty="There are no priced holdings yet.")
    evidence = [Evidence("portfolio", mywhy.line(found), "Your holdings", found["date"])]
    for h in [h for h in found["holdings"] if h["reason"]]:
        part = "added" if h["change"] > 0 else "took away" if h["change"] < 0 else "changed it by"
        evidence.append(Evidence("portfolio", f"{h['name']} {moved(float(h['change_pct']))} and {part} "
                                 f"{money(abs(h['change']), 'INR')}.", "Your holdings", h["date"], symbol=h["symbol"]))
        evidence += [Evidence("news", e["text"], e["source"], e["time"], e["url"], h["symbol"])
                     for e in h["evidence"][:2]]
        if not h["evidence"]:
            evidence.append(Evidence("news", f"{h['name']}: {h['reason']}", "Saved filings and news",
                                     symbol=h["symbol"]))
    return _answer("Why did my portfolio change today?", evidence, length="three or four")


def should_i_worry() -> dict:
    """What needs a look today among what the user owns, and what was put aside."""
    if not portfolio.owned_symbols():
        return _answer("", [], empty="Add what you own on the Portfolio page first.")
    found = worry.build()
    facts = [Evidence("portfolio", worry.headline(found), "Your holdings, their notices and prices")]
    if not found["prices_old"]:
        facts.append(Evidence("portfolio", found["today"], "Your holdings"))
    facts += [Evidence("news", f"{i['title']}. {i['text']}", i["source"], url=i["url"], symbol=i["symbol"])
              for i in found["look"]]
    return _answer("Is there something in my portfolio that needs a look?", facts, length="three or four")


def warning_signs(symbols: list[str], days: int = 90) -> dict:
    """Warning signs in the titles of company notices."""
    found = redflags.find(symbols, days)
    facts = [Evidence("filing", f"{f['name']}: {f['label'].lower()}. {f['meaning']} The notice says: {f['title']}",
                      f["source"], f["date"], f["url"], f["symbol"]) for f in found[:6]]
    if len(found) > 6:
        facts.append(Evidence("filing", f"There are {len(found) - 6} more on the What matters page.", "Red flags"))
    return _answer("Are there warning signs in the notices?", facts, length="three or four",
                   empty=f"I found no warning signs in the titles of the {redflags.checked(symbols, days)} notices "
                         f"saved for the past {days} days. A title can leave things out.")


def money_leaks() -> dict:
    """What the user's mutual funds cost without being noticed. It never says to switch."""
    found = leaks.build()
    if not found:
        return _answer("", [], empty="I know of no mutual funds that you own. Import a statement on the Money leaks "
                                     "page.")
    inr = lambda amount: money(amount, "INR", 0)  # noqa: E731
    facts, regular = [], [h for h in found["holdings"] if h["plan"] == "regular"]
    if regular:
        facts.append(f"Your regular plans cost about {inr(found['yearly'])} a year more than the direct plans of the "
                     f"same funds, and {inr(found['so_far'])} more so far.")
        facts += [f"{h['name']}: {h['yearly_pct']:.2f}% a year, which is {inr(h['yearly'])} on {inr(h['value'])}."
                  for h in regular[:3]]
        if (m := found["moving"]) and m["funds"]:
            facts.append(f"Moving counts as a sale. On all of it, tax today would be about {inr(m['tax'])}.")
    elif all(h["plan"] in ("direct", "exchange") for h in found["holdings"]):
        facts.append("None of your mutual funds is in a regular plan, so there is no extra plan cost.")
    else:
        facts.append("Your mutual funds could not be compared with a direct plan yet.")
    facts += [f"You own {len(g['funds'])} funds of the same kind, {g['kind']}, worth {inr(g['value'])}."
              for g in found["same_kind"][:2]]
    return _answer("What do my mutual funds cost me?", [
        Evidence("portfolio", f, "Your funds and AMFI prices", found["prices_from"] or None) for f in facts],
        length="three or four")


def tax_dates() -> dict:
    """What a tax date would change for the shares the user owns. It never says to sell."""
    found = taxwatch.build()
    if not found["owns_shares"]:
        return _answer("", [], empty="I know of no Indian shares that you own. Import your trades on the Portfolio "
                                     "page.")
    inr = lambda amount: money(amount, "INR", 0)  # noqa: E731
    facts = [f"{found['days_left']} days are left in the tax year {found['year']}. {inr(found['limit_left'])} of the "
             f"tax-free limit for long-term gains is unused, and you have {inr(found['long_on_paper'])} of such "
             "gains on paper."]
    facts += [f"{t['name']} turns long-term on {t['long_from']}. Tax on a sale would be about {inr(t['tax_before'])} "
              f"before that day, and at most {inr(t['tax_from_then'])} from it." for t in found["turning_long"][:3]]
    facts += [f"{x['name']} has a loss on paper that would lower this year's tax by about {inr(x['less_tax'])}."
              for x in found["losses"][:2]]
    facts.append(f"The next date is {found['dates'][0]['date']}. {found['dates'][0]['what']}.")
    return _answer("Which tax dates matter for my shares?",
                   [Evidence("portfolio", f, "Your trades and the tax rates") for f in facts], length="three or four")


def last_month() -> dict:
    """The review of the last finished month."""
    text = monthly.write(date.today())
    lines = [line.removeprefix("• ") for line in text.splitlines() if not line.endswith(":")]
    return _answer("How did my last month go?", [Evidence("portfolio", line, "Your trades and saved prices")
                                                  for line in lines], length="four or five",
                   empty="There is no finished month to review yet.")


def my_return() -> dict:
    """How has my money done against the Nifty 50?"""
    market.freshen(["NIFTY50", *portfolio.owned_symbols()])
    r = returns.against_nifty()
    if not r["stocks"]:
        if funds.holdings():
            return my_fund_return()
        return _answer("", [], empty="I need your buy dates for this. Import your trades on the Portfolio page.")
    inr = lambda amount: money(abs(amount), "INR", 0)  # noqa: E731
    made = lambda amount: f"{'made' if amount >= 0 else 'lost'} {inr(amount)}"  # noqa: E731
    counted = ("Dividends are counted on both sides, charges are not." if r["with_dividends"] else
               "Dividends and charges are not counted on either side.")
    facts = [f"Since {r['since']}, your trades {made(r['gain'])}. The same money in the Nifty 50 on the same days "
             f"would have {made(r['nifty_gain'])}. {counted}"]
    if r["yearly_pct"] is not None and r["nifty_yearly_pct"] is not None:
        facts.append(f"That is {r['yearly_pct']:+.1f}% a year for you and {r['nifty_yearly_pct']:+.1f}% a year for "
                     "the Nifty 50.")
    if funds.holdings():
        facts += _fund_facts()[0]
    if r["left_out"]:
        facts.append(f"Not counted, because something is missing: {', '.join(x['symbol'] for x in r['left_out'])}.")
    return _answer("How has my money done against the Nifty 50?",
                   [Evidence("portfolio", f, "Your trades and Nifty 50 closes") for f in facts])


def _fund_facts() -> tuple[list[str], dict]:
    market.freshen(["NIFTY50"])
    funds.latest()
    r = fund_returns.against_nifty()
    if not r["funds"]:
        return [], r
    inr = lambda amount: money(abs(amount), "INR", 0)  # noqa: E731
    made = lambda amount: f"{'made' if amount >= 0 else 'lost'} {inr(amount)}"  # noqa: E731
    facts = [f"Your mutual funds {made(r['gain'])} since {r['since']}. The same money in the Nifty 50 on the same days "
             f"would have {made(r['nifty_gain'])}."]
    if r["yearly_pct"] is not None and r["nifty_yearly_pct"] is not None:
        facts.append(f"That is {r['yearly_pct']:+.1f}% a year for your funds and {r['nifty_yearly_pct']:+.1f}% a year "
                     "for the Nifty 50.")
    return facts, r


def my_fund_return() -> dict:
    """How have my mutual funds done against the Nifty 50?"""
    facts, r = _fund_facts()
    if not facts:
        return _answer("", [], empty="I need the dates and amounts of your instalments for this. Import a detailed "
                                     "fund statement on the Money leaks page.")
    best, worst = r["funds"][0], r["funds"][-1]
    line = lambda f: (f"{f['name']} made {money(abs(f['ahead_by']), 'INR', 0)} "  # noqa: E731
                      f"{'more' if f['ahead_by'] >= 0 else 'less'} than the Nifty 50.")
    facts += [line(f) for f in ([best, worst] if len(r["funds"]) > 1 else [])]
    if not r["with_dividends"]:
        facts.append(fund_returns.PLAIN_INDEX)
    if r["left_out"]:
        facts.append(f"Not counted, because something is missing: {', '.join(x['name'] for x in r['left_out'])}.")
    return _answer("How have my mutual funds done against the Nifty 50?",
                   [Evidence("portfolio", f, "Your fund statement, AMFI prices and Nifty 50 closes", r["until"])
                    for f in facts], length="three or four")


def my_checkup() -> dict:
    """How is my money spread, and what would a bad market do to it?"""
    market.freshen(portfolio.owned_symbols())
    c = checkup.build()
    if not c["holdings"]:
        return _answer("", [], empty="There are no priced holdings yet.")
    inr = lambda amount: money(abs(amount), "INR", 0)  # noqa: E731
    top = c["holdings"][0]
    sector, share = max(c["sectors"].items(), key=lambda kv: kv[1])
    facts = [f"{top['name']} is {top['share_pct']:.0f}% of your {funds.shares_or_money()}. "
             f"The largest sector is {sector}, with {share:.0f}%."]
    if c["alike"]:
        facts.append(f"Your {c['alike']['holdings']} holdings swing like about {c['alike']['like_separate']:.1f} "
                     "unrelated ones of equal size.")
    if c["swing"]:
        symbol, part = max(c["swing"]["caused_pct"].items(), key=lambda kv: kv[1])
        name = next(h["name"] for h in c["holdings"] if h["symbol"] == symbol)
        facts.append(f"In a usual week your total moves by about {inr(c['swing']['usual_week'])}. {name} caused "
                     f"{part:.0f}% of the ups and downs.")
    if c["falls"]:
        f = c["falls"][0]
        facts.append(f"From {f['from']} to {f['to']} the Nifty 50 changed by {f['nifty_pct']:.0f}%. Today's holdings "
                     f"would have {'lost' if f['amount'] < 0 else 'gained'} {inr(f['amount'])} "
                     f"({f['pct']:+.0f}%).")
    return _answer("How risky is my portfolio?",
                   [Evidence("portfolio", f, "Your holdings and saved prices") for f in facts], length="three or four")


def try_rule(question: str, symbol: str | None, code: str = "IN") -> dict:
    """Would a simple rule have worked? On one stock, or on every followed stock of a market."""
    rule = next((r for r, words in _RULES.items() if re.search(words, question, re.I)), "trend")
    facts = []
    try:
        if symbol:
            r = backtest.run(symbol, rule)
            code, unit = database.instrument(symbol)["market"], r["currency"]
            became = lambda k: money(r["results"][k]["became"], unit, 0)  # noqa: E731
            facts += [f"The rule tested: {r['rule_text']}",
                      f"From {r['since']} to {r['until']}, {money(r['started_with'], unit, 0)} in {r['name']} became "
                      f"{became('rule')} with the rule and {became('hold')} by just holding"
                      + (f". In the {r['index_name']} it became {became('index')}." if r["index_name"] else "."),
                      f"The rule finished {r['trades_finished']} trades, {r['trades_with_profit']} of them with a "
                      "profit." + (" That is too few to tell a good rule from luck." if r["too_few_trades"] else "")]
        if code in backtest.INDEX and (w := backtest.everywhere(code, rule))["stocks"]:
            if not symbol:
                facts.append(f"The rule tested: {w['rule_text']}")
            facts.append(f"The rule beat just holding on {w['beat_holding']} of the {w['stocks']} stocks tested in "
                         f"{config.MARKETS[code]}. This leaves out companies that dropped out of the index, so it "
                         "looks better than it was.")
        if facts:
            facts.append("This is the past only. Costs are counted, tax is not. The Backtest tab has every trade.")
    except ValueError as e:
        return _answer("", [], empty=f"{e}.")
    return _answer(question, [Evidence("backtest", f, "Saved prices") for f in facts], length="three or four")


def my_dividends() -> dict:
    d = returns.dividends()
    if not d["payments"]:
        return _answer("", [], empty="I know of no dividends on your shares. Import your trades on the Portfolio page, "
                                     "because this needs your buy dates.")
    facts = [f"Your shares paid {money(d['past_year'], 'INR', 0)} in dividends in the past year, and "
             f"{money(d['total'], 'INR', 0)} since you started, before tax."]
    facts += [f"{p['name']} paid {money(p['amount'], 'INR', 0)} on {p['units'].normalize():f} units, with the "
              f"ex-dividend date {p['date']}." for p in d["payments"][:3]]
    return _answer("What dividends did I get?",
                   [Evidence("portfolio", f, "Your trades and Yahoo's dividend list") for f in facts])


def my_tax() -> dict:
    """Gains in the current financial year, and the last one if nothing was sold in this one."""
    found = tax.summary()
    y = next((y for y in found["years"] if y["sales"] or y["waiting"]), None)
    if not y:
        return _answer("", [], empty="I know of no sales of Indian shares. Import your trades on the Portfolio page.")
    inr = lambda amount: money(abs(amount), "INR", 0)  # noqa: E731
    word = lambda amount: f"a {'gain' if amount >= 0 else 'loss'} of {inr(amount)}"  # noqa: E731
    facts = [f"In {y['year']}{'' if y['finished'] else ' so far'}, you have {word(y['short']['net'])} on shares held "
             f"for 12 months or less, and {word(y['long']['net'])} on shares held for longer."]
    if y["limit"] is not None:
        facts.append(f"{inr(y['limit_used'])} of the {inr(y['limit'])} tax-free limit for long-term gains is used, and "
                     f"{inr(y['long_above_limit'])} is above it.")
    facts += tax.warnings(found, y)
    facts.append("I do not work out the tax you owe. The Tax tab on the Portfolio page has every sale.")
    return _answer("What are my capital gains?",
                   [Evidence("portfolio", f, "Your trades", y["to"] if y["finished"] else "") for f in facts])


def coming_up(symbols: list[str] | None = None, days: int = 30, about: str = "") -> dict:
    """Announced dates. With no symbols, for every stock that is followed. `about` keeps only results or dividends."""
    found = [e for e in events.upcoming(symbols, days) if about in e["what"].lower()]
    held = events.holdings()
    facts = [Evidence("event", f"{events.day_name(e['date'])}: {events.line(e, held)}.", e["source"], e["announced"],
                      e["url"], e["symbol"]) for e in found[:12]]
    if len(found) > 12:
        facts.append(Evidence("event", f"There are {len(found) - 12} more on the Calendar page.", "Calendar"))
    return _answer("What is coming up, and on which days?", facts, empty="I know of no announced date for that. "
                   f"I looked {days} days ahead. Companies usually give notice a few days to a month before.")


def unusual_moves(codes: list[str]) -> dict:
    """What moved in an unusual way in the newest session, and what was reported at the same time."""
    found = [c for code in codes for c in detective.cases(code)["cases"]]
    facts = []
    for c in found[:6]:
        facts.append(Evidence("price", detective.line(c), "Calculated from daily prices", c["date"],
                              symbol=c["symbol"]))
        facts += [Evidence("news", e["text"], e["source"], e["time"], e["url"], c["symbol"]) for e in c["evidence"][:1]]
        if not c["evidence"]:
            facts.append(Evidence("news", f"{c['name']}: {c['reason']}", "Saved filings and news", symbol=c["symbol"]))
    if len(found) > 6:
        facts.append(Evidence("market", f"There are {len(found) - 6} more on the Detective page.", "Detective"))
    return _answer("Which stocks moved in an unusual way?", facts, length="four or five",
                   empty="No stock moved in an unusual way in the newest session.")


def both_sides(symbol: str) -> dict:
    """The strongest facts for and against a company."""
    found = company_research.build(symbol)
    facts = [Evidence("fundamental", f"{word} it: {p['text']}", p["source"], p["time"], p["url"], found["symbol"])
             for word, side in (("For", company_research.FOR), ("Against", company_research.AGAINST))
             for p in found[side][:5]]
    return _answer(f"What speaks for {found['name']} and what speaks against it? Give both sides and no verdict.",
                   facts, length="four or five", empty="I have no company numbers to build either side from. "
                                                "Download prices and company numbers on the Data page.")


def my_companies() -> dict:
    """What changed at the companies the user owns, and what they have in common."""
    found, facts = holdings_research.build(), []
    say = lambda text, symbol=None: facts.append(  # noqa: E731
        Evidence("fundamental", text, "Company reports, prices and notices", found["day"], None, symbol))
    for c in found["changed"][:4]:
        for word, points in (("New", c["since_last"]["new"]), ("No longer true", c["since_last"]["gone"])):
            for p in points[:2]:
                say(f"{c['name']}, since {c['since_last']['day']}: {word}, {p['side']} it: {p['text']}", c["symbol"])
    for t in found["shared"][:3]:
        say(f"{t['label']} at {len(t['companies'])} of the companies owned: "
            f"{', '.join(c['name'] for c in t['companies'])}."
            + (f" Together they are {t['share_pct']:.0f}% of {found['share_of']}." if t["share_pct"] else ""))
    for c in found["companies"][:3]:
        for side in ("for", "against"):
            if c[side]:
                say(f"{c['name']}, {side} it: {c[side][0]['text']}", c["symbol"])
    return _answer("What do the newest facts say about the companies the user owns, and what do they have in common?",
                   facts, length="four or five", empty="You own no company that I have numbers for. Add your trades on "
                                                       "the Portfolio page, then download company numbers.")


def results(symbol: str) -> dict:
    """The newest quarterly results, with the user's own reason next to them."""
    info = database.instrument(symbol)
    r, facts = results_day.build(symbol), []
    if r:
        day = r["announced"]["day"] if r["announced"] else r["end"]
        about = lambda text: facts.append(  # noqa: E731
            Evidence("fundamental", text, r["source"], day, r["url"], r["symbol"]))
        about(f"{r['name']}, quarter to {r['end']}: {results_day.summary(r)}")
        if r["margin_pct"]["now"] is not None and r["margin_pct"]["year_before"] is not None:
            about(f"Its profit margin was {r['margin_pct']['now']:.1f}%, against {r['margin_pct']['year_before']:.1f}% "
                  "a year before.")
        if r["one_time"]:
            about(f"This includes a one-time {'gain' if r['one_time'] > 0 else 'cost'} of "
                  f"{company_research.big(abs(r['one_time']), r['currency'])} before tax.")
        for word, points in (("New", (r["changed"] or {}).get("new", [])),
                             ("No longer true", (r["changed"] or {}).get("gone", []))):
            for p in points[:4]:
                about(f"{word}, {p['side']} the company: {p['text']}")
        if r["reason"]:
            facts.append(Evidence("portfolio", f"The owner's own reason, which is an opinion: {r['reason']}", "You",
                                  symbol=r["symbol"]))
    return _answer(f"What do the newest results of {info['name']} say, and what did they change?", facts,
                   length="four or five", empty=f"I have no quarterly figures for {info['name']} yet.")


def _shock(question: str) -> str | None:
    """Which of the factors of engine/whatif.py a question is about. "us" the pronoun is not the country."""
    return next((k for k, words in _WHAT_MOVES.items() if re.search(words, question, 0 if k == "us" else re.I)), None)


def what_if(question: str) -> dict:
    """What a fall or rise named in the question might do to the user's holdings."""
    size = re.search(r"(\d+(?:\.\d+)?)\s*(?:%|per ?cent)", question)
    factor = _shock(question) or "india"
    way = -1 if _DOWN.search(question) else 1
    if factor == "dollar" and re.search(r"\brupee\b", question, re.I) and not re.search(r"\bdollar\b", question, re.I):
        way = -way  # a weaker rupee is a dearer dollar
    change = way * float(size[1] if size else 20 if factor in ("india", "us") else 10)
    try:
        found = whatif.build({factor: change})
    except ValueError as e:
        return _answer("", [], empty=f"{e}.")
    if not found["holdings"]:
        return _answer("", [], empty="There are no priced holdings yet. Add your trades on the Portfolio page.")
    if found["missing"]:
        return _answer("", [], empty=f"I have no price history for {found['missing'][0]} to work this out from.")
    inr = lambda amount: money(abs(amount), "INR", 0)  # noqa: E731
    did = lambda amount: f"{'lose' if amount < 0 else 'gain'} about {inr(amount)}"  # noqa: E731
    source = "Your holdings and their weekly moves over two years"
    if found["no_link"]:
        facts = [f"If this happens: {whatif.words(found)}. None of your holdings has a clear link to it in the past "
                 "two years of prices. That does not mean it would have no effect."]
    else:
        facts = [f"If this happens: {whatif.words(found)}. Going by past habits, your holdings would "
                 f"{did(found['amount'])}, which is {abs(found['change_pct']):.1f}%."]
        facts += [f"{h['name']} would {did(h['amount'])} ({h['change_pct']:+.1f}%)." for h in
                  sorted(found["holdings"], key=lambda h: -abs(h["amount"]))[:3] if h["parts"]]
    facts.append("This uses how each holding moved in the past two years. It is not a forecast, and a real panic is "
                 "usually worse.")
    return _answer("What would this do to my holdings?", [Evidence("portfolio", f, source) for f in facts],
                   length="three or four")


def habits_of(symbol: str) -> dict:
    """The share's past falls, and what holding it for a while brought."""
    return _answer(f"How has the price of {database.instrument(symbol)['name']} behaved in the past?",
                   [Evidence("price", t, "Calculated from daily prices", symbol=symbol)
                    for t in habits.lines(habits.build(symbol))], length="three or four")


def the_economy() -> dict:
    """The rupee, oil, interest and the odds on central banks."""
    found, facts = outside.economy(), []
    for n in found["numbers"]:
        ago = "" if n["month"] is None else f", against {outside.show(n, n['month'])} a month before"
        facts.append(Evidence("market", f"{n['name']}: {outside.show(n, n['now'])}{ago}. {n['meaning']}",
                              "Yahoo Finance", n["date"]))
    facts += [Evidence("odds", outside.bet_line(b), "Polymarket", b["at"]) for b in found["bets"]]
    return _answer("How are the rupee, oil and interest doing, and what is expected of central banks?", facts,
                   length="four or five", empty="I could not fetch any figures about the economy.")


# --- Chat ---

_ECONOMY = re.compile(r"\b(?:economy|rupee|oil prices?|crude|interest rates?|inflation|recession|rbi|fed|repo|vix)\b",
                      re.I)

_RESULTS = re.compile(r"\b(?:results?|earnings|quarter\w*)\b", re.I)
_SIDES = re.compile(r"\b(?:for and against|pros and cons|bull\w*|bear\w*|strengths?|weakness\w*|both sides|research|"
                    r"good company|should i (?:buy|sell|keep|hold)|worth (?:buying|it)|risks?)\b", re.I)

_COMPANIES = re.compile(r"\b(?:compan(?:y|ies)|research|results?|earnings|chang\w+|new|in common|strengths?|"
                        r"weakness\w*)\b", re.I)
_WHAT_IF = re.compile(r"\bwhat (?:if|happens (?:if|when|to my)|would happen)\b|"
                      r"\bif (?:the )?(?:\w+ ){0,3}(?:falls?|drops?|crash\w*|rises?|jumps?|weakens?)\b", re.I)
_WHAT_MOVES = {"oil": r"\b(?:oil|crude|brent)\b", "dollar": r"\b(?:dollar|rupee)\b",
               "us": r"\b(?:US|USA|America\w*|Wall Street|S&P|Nasdaq)\b",
               "india": r"\b(?:nifty|sensex|market|india\w*)\b"}
_DOWN = re.compile(r"\b(?:fall\w*|fell|drop\w*|crash\w*|down|lower|los\w+|weak\w*|correct\w*)\b", re.I)
_HABITS = re.compile(r"\b(?:worst|deepest|biggest) (?:falls?|drops?|crash\w*)\b|\brecover\w*\b|\bhabits?\b|"
                     r"\b(?:hold|held|holding|keep\w*) .*\b(?:years?|months?|long)\b", re.I)
_UNUSUAL = re.compile(r"\b(?:unusual\w*|strange\w*|detective|abnormal\w*)\b", re.I)
# Needs a word for an event and a word for the future, or "coming up" on its own.
_EVENT = r"(?:results?|earnings|dividends?|board meetings?|bonus|split|events?)"
_COMING = re.compile(rf"\b(?:coming up|calendar|upcoming)\b|\b(?:next|this week|this month|tomorrow|when (?:is|are|do|"
                     rf"does|will))\b.*\b{_EVENT}\b|\b{_EVENT}\b.*\b(?:next|this|coming) (?:week|month)\b", re.I)

_MINE = re.compile(r"\b(?:my|portfolio|holdings?|i own|did i|have i|i got|am i|do i|i beat|i made)\b", re.I)
_RETURN = re.compile(r"\b(?:returns?|xirr|cagr|beat\w*|against|versus|vs|compared?|outperform\w*)\b", re.I)
_TEST = re.compile(r"\bback-?\s?test\w*|\bwould\b.*\b(?:have )?(?:work\w*|done|made|paid off|beat\w*)\b"
                   r"|\b(?:strategy|trading rule)\b", re.I)
_RULES = {"dip": r"\bdips?\b|\brsi\b|oversold", "breakout": r"break-?\s?outs?|\bhighs?\b", "trend": r"trend|average"}
_RISK = re.compile(r"\b(?:risk\w*|diversif\w*|concentrat\w*|spread|crash\w*|bear market|bad market|check-?\s?up|"
                   r"too much|safe)\b", re.I)
_WORRY = re.compile(r"\b(?:worr\w*|need\w* (?:a look|my attention)|what matters|anything wrong|look at today)\b", re.I)
_FLAGS = re.compile(r"\b(?:red flags?|warning signs?|pledge\w*|auditors?)\b", re.I)
_LEAKS = re.compile(r"\b(?:leak\w*|mutual funds?|regular plans?|direct plans?|expense ratio|sips?)\b", re.I)
_FUND_RETURN = re.compile(r"\b(?:nifty|index|market|returns?|xirr|cagr|beat\w*|outperform\w*|perform\w*|doing|done)\b",
                          re.I)
_REVIEW = re.compile(r"\b(?:last|past|previous) month\b|\bmonthly review\b", re.I)
_TAX_DATES = re.compile(r"\b(?:sav\w+|harvest\w*|dates?|deadlines?|limit|advance|before march)\b",
                        re.I)
_TAX = re.compile(r"\b(?:tax\w*|capital gains?|ltcg|stcg)\b", re.I)
_MARKET = {"IN": r"\b(?:india\w*|nifty|sensex|nse|bse)\b", "US": r"\b(?:us|usa|america\w*|wall street|s&p|nasdaq)\b",
           "CRYPTO": r"\bcrypto\w*\b"}
_FORECAST = re.compile(r"\b(?:predict\w*|forecast\w*|estimate|tomorrow|next week|will it|going to)\b", re.I)
_GENERAL = re.compile(r"\b(?:markets?|stocks?|shares?|prices?|index|indices|news|headlines?|sectors?|gain\w*|los\w+|"
                      r"fell|fall\w*|rose|ris\w+|mov\w+|up|down|today|economy)\b", re.I)
_WHY = re.compile(r"\bwhy\b", re.I)
_ADVICE = re.compile(r"\b(?:should i|buy|sell|hold|invest in|worth it|recommend\w*)\b", re.I)
_COMMON_WORDS = {"IDEA", "COST", "TITAN", "TRENT", "ETERNAL", "BEL", "HAL", "BSE", "META", "DIS", "IOC", "ENRIN",
                 "OIL", "ACE", "AMBER", "CLEAN", "CUB", "CUPID", "FACT", "REC", "RITES", "SAIL"}


def _named(name: str, longest: list[str], question: str) -> bool:
    """True if the question has this name by itself. "State Bank of India" does not name Bank of India."""
    for other in longest:
        if len(other) > len(name) and name.lower() in other.lower():
            question = re.sub(rf"\b{re.escape(other)}\b", " ", question, flags=re.I)
    return bool(re.search(rf"\b{re.escape(name)}\b", question, re.I))


def find_symbols(question: str) -> list[str]:
    """Symbols a question mentions, in any letter case, as long as they are not everyday words."""
    found = set(news_source.match(question))
    typed = set(re.findall(r"[A-Z0-9&-]+", question.upper()))
    exact = set(re.findall(r"[A-Z0-9&-]+", question))
    names = {r["symbol"]: news_source._short(r["name"]) for r in database.rows("SELECT symbol, name FROM instruments")}
    longest = sorted((n for n in names.values() if len(n) > 4 and re.search(rf"\b{re.escape(n)}\b", question, re.I)),
                     key=len, reverse=True)
    for symbol, first in names.items():
        if (symbol in exact and len(symbol) > 1 or
                symbol in typed and len(symbol) > 2 and symbol not in _COMMON_WORDS or
                len(first) > 4 and _named(first, longest, question)):
            found.add(symbol)
    if "reliance" in question.lower():
        found.add("RELIANCE")
    return sorted(found)


def ask(question: str, symbol: str | None = None) -> dict:
    """Answer one question. `symbol` is what the user is looking at, used when they do not name one."""
    symbols = find_symbols(question)
    indices = {r["symbol"]: r["market"] for r in database.rows("SELECT * FROM instruments WHERE sector = 'Index'")}
    markets = [code for code, words in _MARKET.items() if re.search(words, question, re.I)
               and (code != "US" or re.search(r"\b(?:US|USA|America|Wall Street|S&P|Nasdaq)", question))]
    stocks = [s for s in symbols if s not in indices]
    if not symbols and symbol and not markets and not _MINE.search(question):
        stocks = [database.instrument(symbol)["symbol"]]

    if _WHAT_IF.search(question) and not stocks and _shock(question):
        used, result = ["data"], what_if(question)
    elif len(stocks) == 1 and _HABITS.search(question) and not _WHY.search(question):
        used, result = ["data"], habits_of(stocks[0])
    elif _COMING.search(question) and not _WHY.search(question):
        days = 7 if re.search(r"this week|tomorrow", question, re.I) else 14 if "next week" in question.lower() else 30
        about = {w for w, words in {"results": r"\bresults?\b|\bearnings\b", "dividend": r"\bdividend"}.items()
                 if re.search(words, question, re.I)}
        about = about.pop() if len(about) == 1 else ""
        wanted = stocks or (events.mine() if _MINE.search(question) else None)
        used, result = ["research"], coming_up(wanted, 120 if stocks else days, about)
    elif _TEST.search(question) and not _WHY.search(question) and not _MINE.search(question):
        found = next(iter([*stocks, *symbols]), None)
        used, result = ["data"], try_rule(question, found, next((c for c in markets if c in backtest.INDEX), "IN"))
    elif _LEAKS.search(question) and not stocks:
        used, result = ["data"], my_fund_return() if _FUND_RETURN.search(question) else money_leaks()
    elif _FLAGS.search(question):
        used, result = ["news"], warning_signs(stocks or portfolio.owned_symbols())
    elif not stocks and _WORRY.search(question):
        used, result = ["data", "news"], should_i_worry()
    elif not stocks and _MINE.search(question) and _COMPANIES.search(question) and not any(
            p.search(question) for p in (_WHY, _RETURN, _TAX, _RISK, _REVIEW, _FORECAST)):
        used, result = ["data", "news", "research"], my_companies()
    elif not stocks and _UNUSUAL.search(question):
        codes = [c for c in markets if c in detective.MARKETS] or list(detective.MARKETS)
        used, result = ["research", "news"], unusual_moves(codes)
    elif not stocks and not _MINE.search(question) and _ECONOMY.search(question):
        used, result = ["research"], the_economy()
    elif stocks:
        used, evidence = ["data", "news"], []
        if len(stocks) == 1 and _WHY.search(question) and not _FORECAST.search(question):
            result = why_moved(stocks[0])
        elif len(stocks) == 1 and _RESULTS.search(question) and not _FORECAST.search(question) \
                and results_day.companies(stocks):
            used, result = ["data", "research"], results(stocks[0])
        elif len(stocks) == 1 and _SIDES.search(question) and not _FORECAST.search(question) \
                and database.instrument(stocks[0])["market"] != "CRYPTO":
            used, result = ["data", "news", "research"], both_sides(stocks[0])
        else:
            for s in stocks[:3]:
                evidence += data.price(s) + news.recent([s], limit=3)
                if len(stocks) == 1:
                    evidence += data.chart(s) + data.fundamentals(s)
                if _FORECAST.search(question):
                    evidence += data.forecast(s)
            result = _answer(question, evidence, length="three or four")
    elif _MINE.search(question) or _TAX.search(question):
        if _TAX.search(question):
            used, result = ["data"], tax_dates() if _TAX_DATES.search(question) else my_tax()
        elif _REVIEW.search(question):
            used, result = ["data", "news"], last_month()
        elif re.search(r"\bdividends?\b", question, re.I):
            used, result = ["data"], my_dividends()
        elif _RISK.search(question):
            used, result = ["data"], my_checkup()
        elif _RETURN.search(question):
            used, result = ["data"], my_return()
        else:
            used, result = ["data", "news"], portfolio_today()
    elif not (markets or symbols or _GENERAL.search(question)):
        used, result = [], _answer(question, [], empty="I could not tell which stock or market you mean. Name one I "
                                                       "track, such as Reliance, Apple, Bitcoin or the Indian market.")
    else:
        used, evidence = ["research", "news"], []
        codes = markets or sorted({indices[s] for s in symbols}) or list(config.MARKETS)
        for code in codes:
            evidence += research.market(code)
        result = _answer(question, evidence + news.about_markets(codes), length="three or four")
    return {"question": question, "agents": used, "symbols": stocks,
            "note": NO_ADVICE if _ADVICE.search(question) else None, **result}
