"""Leo, the lead agent. Asks the data, news and research agents for facts, then has the local AI explain them.

Python decides which agents to ask and how strong the evidence is. The AI only turns evidence into sentences,
and its answer is shown only if it passes leo/checks.py. Without the AI, the evidence itself is the answer.
"""

import json
import re

from engine import backtest, checkup, config, database, events, market, portfolio, returns, tax
from engine.evidence import Evidence, as_dicts, number
from engine.text import money, moved
from leo import checks, client, detective, prompts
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
    """Why is my portfolio up or down today?"""
    summary = portfolio.summary()
    held = [h for h in summary["holdings"] if h["value_inr"] is not None and h["today_change"] is not None]
    if not held:
        return _answer("", [], empty="There are no priced holdings yet.")
    rate = {"INR": 1, "USD": summary["usd_inr"]["rate"] if summary["usd_inr"] else None}
    change = lambda h: h["today_change"] * rate[h["currency"]]  # noqa: E731
    total = summary["total"]["today_change"]
    word = "gained" if total > 0 else "lost" if total < 0 else "changed by"
    evidence = [Evidence("portfolio", f"The portfolio {word} {money(abs(total), 'INR')} in the latest session. "
                         f"It is worth {money(summary['total']['value'], 'INR')}.", "Your holdings")]
    for h in sorted(held, key=lambda h: -abs(change(h)))[:3]:
        quote = market.quote(h["symbol"])
        amount = change(h)
        part = "added" if amount > 0 else "took away" if amount < 0 else "changed it by"
        evidence.append(Evidence("portfolio", f"{h['name']} {moved(quote['change_pct'])} and {part} "
                                 f"{money(abs(amount), 'INR')}.", quote["source"], quote["time"], symbol=h["symbol"]))
        evidence += news.around(h["symbol"], quote["date"], limit=2)
    return _answer("Why did my portfolio change today?", evidence, length="three or four")


def my_return() -> dict:
    """How has my money done against the Nifty 50?"""
    market.freshen(["NIFTY50", *portfolio.owned_symbols()])
    r = returns.against_nifty()
    if not r["stocks"]:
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
    if r["left_out"]:
        facts.append(f"Not counted, because something is missing: {', '.join(x['symbol'] for x in r['left_out'])}.")
    return _answer("How has my money done against the Nifty 50?",
                   [Evidence("portfolio", f, "Your trades and Nifty 50 closes") for f in facts])


def my_checkup() -> dict:
    """How is my money spread, and what would a bad market do to it?"""
    market.freshen(portfolio.owned_symbols())
    c = checkup.build()
    if not c["holdings"]:
        return _answer("", [], empty="There are no priced holdings yet.")
    inr = lambda amount: money(abs(amount), "INR", 0)  # noqa: E731
    top = c["holdings"][0]
    sector, share = max(c["sectors"].items(), key=lambda kv: kv[1])
    facts = [f"{top['name']} is {top['share_pct']:.0f}% of your money. The largest sector is {sector}, with "
             f"{share:.0f}%."]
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


# --- Chat ---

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
_TAX = re.compile(r"\b(?:tax\w*|capital gains?|ltcg|stcg)\b", re.I)
_MARKET = {"IN": r"\b(?:india\w*|nifty|sensex|nse|bse)\b", "US": r"\b(?:us|usa|america\w*|wall street|s&p|nasdaq)\b",
           "CRYPTO": r"\bcrypto\w*\b"}
_FORECAST = re.compile(r"\b(?:predict\w*|forecast\w*|estimate|tomorrow|next week|will it|going to)\b", re.I)
_GENERAL = re.compile(r"\b(?:markets?|stocks?|shares?|prices?|index|indices|news|headlines?|sectors?|gain\w*|los\w+|"
                      r"fell|fall\w*|rose|ris\w+|mov\w+|up|down|today|economy)\b", re.I)
_WHY = re.compile(r"\bwhy\b", re.I)
_ADVICE = re.compile(r"\b(?:should i|buy|sell|hold|invest in|worth it|recommend\w*)\b", re.I)
_COMMON_WORDS = {"IDEA", "COST", "TITAN", "TRENT", "ETERNAL", "BEL", "HAL", "BSE", "META", "DIS", "IOC", "ENRIN",
                 "ACE", "AMBER", "CLEAN", "CUB", "CUPID", "FACT", "REC", "RITES", "SAIL"}


def find_symbols(question: str) -> list[str]:
    """Symbols a question mentions, in any letter case, as long as they are not everyday words."""
    found = set(news_source.match(question))
    typed = set(re.findall(r"[A-Z0-9&-]+", question.upper()))
    exact = set(re.findall(r"[A-Z0-9&-]+", question))
    for row in database.rows("SELECT symbol, name FROM instruments"):
        symbol, first = row["symbol"], news_source._short(row["name"])
        if (symbol in exact and len(symbol) > 1 or
                symbol in typed and len(symbol) > 2 and symbol not in _COMMON_WORDS or
                len(first) > 4 and re.search(rf"\b{re.escape(first)}\b", question, re.I)):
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

    if _COMING.search(question) and not _WHY.search(question):
        days = 7 if re.search(r"this week|tomorrow", question, re.I) else 14 if "next week" in question.lower() else 30
        about = {w for w, words in {"results": r"\bresults?\b|\bearnings\b", "dividend": r"\bdividend"}.items()
                 if re.search(words, question, re.I)}
        about = about.pop() if len(about) == 1 else ""
        wanted = stocks or (events.mine() if _MINE.search(question) else None)
        used, result = ["research"], coming_up(wanted, 120 if stocks else days, about)
    elif _TEST.search(question) and not _WHY.search(question) and not _MINE.search(question):
        found = next(iter([*stocks, *symbols]), None)
        used, result = ["data"], try_rule(question, found, next((c for c in markets if c in backtest.INDEX), "IN"))
    elif not stocks and _UNUSUAL.search(question):
        codes = [c for c in markets if c in detective.MARKETS] or list(detective.MARKETS)
        used, result = ["research", "news"], unusual_moves(codes)
    elif stocks:
        used, evidence = ["data", "news"], []
        if len(stocks) == 1 and _WHY.search(question) and not _FORECAST.search(question):
            result = why_moved(stocks[0])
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
            used, result = ["data"], my_tax()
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
