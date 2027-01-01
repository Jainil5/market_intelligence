"""A backtest as a report to keep or print: one web page without any outside files, or an Excel file."""

import re
from datetime import date
from decimal import Decimal
from html import escape

from engine import backtest, database, sheets
from engine.text import money

COLORS = {"rule": "#1a9c7b", "hold": "#6b7a99", "index": "#4050c8"}
WARNING = "What worked in the past may not work again. This is not advice."


def build(symbol: str, rule: str, given: dict[str, int] | None = None, cost_pct: float = backtest.COST_PCT) -> dict:
    """The chosen test, the other rules with their usual numbers, and the chosen rule on every followed stock."""
    found = backtest.run(symbol, rule, given, cost_pct)
    others = []
    for name in backtest.RULES:
        try:
            r = found if name == rule else backtest.run(symbol, name, None, cost_pct)
        except ValueError:  # another rule can need more days than there are
            continue
        others.append({"rule": backtest.RULES[name].name, "text": r["rule_text"], "since": r["since"],
                       "became": r["results"]["rule"]["became"], "hold": r["results"]["hold"]["became"],
                       "fall": r["results"]["rule"]["biggest_fall_pct"], "trades": r["trades_finished"]})
    code = database.instrument(symbol)["market"]
    wide = backtest.everywhere(code, rule, given, cost_pct) if code in backtest.INDEX else None
    return {"test": found, "rules": others, "wide": wide if wide and wide["stocks"] else None}


def verdict(found: dict) -> str:
    """The result in one or two sentences, with the doubt that belongs to it."""
    r, w, unit = found["test"], found["wide"], found["test"]["currency"]
    ruled, held = r["results"]["rule"], r["results"]["hold"]
    gap = ruled["became"] - held["became"]
    text = (f"{money(r['started_with'], unit, 0)} became {money(ruled['became'], unit, 0)} with the rule and "
            f"{money(held['became'], unit, 0)} by just holding. That is {money(abs(gap), unit, 0)} "
            f"{'more' if gap >= 0 else 'less'} with the rule.")
    if r["too_few_trades"]:
        text += f" It finished only {r['trades_finished']} trades, too few to tell a good rule from luck."
    if w:
        text += f" On all {w['stocks']} stocks tested, the rule beat holding on {w['beat_holding']}."
    return text


def _day(iso: str) -> str:
    """Never broken over two lines."""
    d = date.fromisoformat(iso)
    return f"{d.day} {d:%b %Y}".replace(" ", "\u00a0")


def _names(r: dict) -> dict[str, str]:
    return {"rule": "The rule", "hold": "Just holding", "index": r["index_name"]}


def _chart(r: dict) -> str:
    """The three lines as a drawing. A point for each week is enough on paper."""
    width, height, left, foot = 900, 300, 86, 24
    lines = {k: [*points[::5], points[-1]] for k, points in r["lines"].items()}
    values = [v for points in lines.values() for _, v in points]
    low, high = min(values), max(values)
    first, last = (date.fromisoformat(r[k]).toordinal() for k in ("since", "until"))
    x = lambda d: left + (date.fromisoformat(d).toordinal() - first) / (last - first) * (width - left)  # noqa: E731
    y = lambda v: 8 + (high - v) / ((high - low) or 1) * (height - foot - 16)  # noqa: E731
    marks = "".join(f'<line x1="{left}" x2="{width}" y1="{y(v):.1f}" y2="{y(v):.1f}" stroke="#dfe3ee"/>'
                    f'<text x="{left - 8}" y="{y(v) + 4:.1f}" text-anchor="end">{money(v, r["currency"], 0)}</text>'
                    for v in (low + (high - low) * i / 4 for i in range(5)))
    years = "".join(f'<text x="{x(f"{n}-01-01"):.1f}" y="{height - 4}">{n}</text>'
                    for n in range(int(r["since"][:4]) + 1, int(r["until"][:4]) + 1))
    drawn = "".join('<polyline fill="none" stroke-width="2" stroke="{}" points="{}"/>'.format(
        COLORS[k], " ".join(f"{x(d):.1f},{y(v):.1f}" for d, v in points)) for k, points in lines.items())
    key = "".join(f'<span><i style="border-color:{COLORS[k]}"></i>{escape(_names(r)[k])}</span>' for k in lines)
    return (f'<p class="key">{key}</p><svg viewBox="0 0 {width} {height}" role="img" '
            f'aria-label="What the money became, day by day">{marks}{years}{drawn}</svg>')


def _table(heads: list[str], rows: list[list], text: int = 1) -> str:
    """The first `text` columns are words, the rest are numbers."""
    side = lambda i: "" if i < text else ' class="n"'  # noqa: E731
    head = "".join(f"<th{side(i)}>{escape(h)}</th>" for i, h in enumerate(heads))
    body = "".join("<tr>" + "".join(f"<td{side(i)}>{escape(str(v))}</td>" for i, v in enumerate(row)) + "</tr>"
                   for row in rows)
    return f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"


def _page(title: str, parts: list[str]) -> str:
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(title)}</title><style>
body{{font:16px/1.5 system-ui,sans-serif;color:#121a33;background:#fff;max-width:900px;margin:32px auto;padding:0 20px}}
h1{{font-size:30px;margin:0}} h2{{font-size:20px;margin:32px 0 8px}} h3{{font-size:16px;margin:20px 0 6px}}
.lead{{font-size:19px}} svg{{width:100%;height:auto;font-size:12px;fill:#55607c}} .key span{{margin-right:20px}}
.key i{{display:inline-block;width:18px;border-top:3px solid;margin-right:7px;vertical-align:middle}}
table{{border-collapse:collapse;width:100%;font-size:14px;font-variant-numeric:tabular-nums}}
th,td{{text-align:left;padding:6px 10px 6px 0;border-bottom:1px solid #dfe3ee;vertical-align:top}}
.n{{text-align:right;white-space:nowrap}} tr{{break-inside:avoid}} h2,h3{{break-after:avoid}}
@media(max-width:600px){{table{{display:block;overflow-x:auto}}}}</style></head><body>{"".join(parts)}</body></html>"""


def research_html(r: dict, debate: list[dict]) -> str:
    """The Research tab as one page. `debate` is what the two sides said, if they were asked."""
    say = lambda words: escape(re.sub(r"\d{4}-\d\d-\d\d", lambda m: _day(m.group()), words))  # noqa: E731
    pct = lambda v: "–" if v is None else f"{v:+.1f}%"  # noqa: E731
    num = lambda v, unit="": "–" if v is None else f"{v:,.1f}{unit}"  # noqa: E731
    parts = [f"<h1>{escape(r['name'])}: both sides</h1>", f"<p>{escape(r['market'])}, {escape(r['sector'])}. "
             f"{_day(r['day'])}.</p>"]
    for title, side in (("For it", "for"), ("Against it", "against")):
        items = "".join("<li>{}<br><small>{}{}</small></li>".format(
            say(p["text"]), f'<a href="{escape(p["url"])}">{escape(p["source"])}</a>' if p["url"] else
            escape(p["source"]), f", {_day(p['time'])}" if p["time"] else "") for p in r[side])
        parts.append(f"<h2>{title}</h2>" + (f"<ul>{items}</ul>" if items else "<p>Our rules found nothing.</p>"))
    if debate:
        parts.append("<h2>The debate</h2><p>Written by the AI on this computer from the facts it was given.</p>"
                     + "".join(f"<h3>{escape(t['who'])}</h3><p>{say(t['text'])}</p>" for t in debate))
    if p := r["peers"]:
        row = lambda name, c: [name, num(c["pe_ratio"]), num(c["price_to_book"]), num(c["profit_margin_pct"], "%"),  # noqa: E731
                               num(c["return_on_equity_pct"], "%"), pct(c["revenue_growth_pct"])]
        parts += ["<h2>Next to similar companies</h2>", _table(
            ["Name", "PE", "Price to book", "Profit margin", "Return on equity", "Revenue growth"],
            [row(r["name"], p["me"]), row("Typical of the others", p["typical"]),
             *(row(c["name"], c) for c in p["others"])])]
    if (a := r["price_assumes"])["growth_pct"] is not None:
        parts.append(f"<h2>What the price takes for granted</h2><p>For an owner who wants {a['wanted_pct']:.0f}% a "
                     f"year, cash flow must grow {a['growth_pct']:.0f}% a year for {a['years']} years. This is not a "
                     "value for the share.</p>")
    if k := r["risk"]:
        parts.append(f"<h2>Its price over the past year</h2><p>The deepest fall was {k['fall_pct']:.0f}%, from "
                     f"{_day(k['fall_from'])} to {_day(k['fall_to'])}. On 1 day in 20 it lost {-k['bad_day_pct']:.1f}% "
                     "or more.</p>")
    if r["reason"]:
        parts.append(f"<h2>Your own reason</h2><p>{escape(r['reason'])}</p>")
    left = [f"Not covered: {'; '.join(r['missing'])}."] if r["missing"] else []
    parts += ["<h2>How this was worked out</h2><ul>" + "".join(f"<li>{say(n)}</li>" for n in [*r["notes"], *left])
              + "</ul>", "<p>Made by Market Intelligence. Both sides, for you to weigh. It is not advice.</p>"]
    return _page(f"{r['name']}: both sides", parts)


def html(found: dict) -> str:
    r, w = found["test"], found["wide"]
    names, results = _names(r), r["results"]
    whole = lambda v: money(v, r["currency"], 0)  # noqa: E731
    pct = lambda v: f"{v:+.1f}%"  # noqa: E731
    parts = [
        f"<h1>Backtest: {escape(r['name'])}</h1>",
        f"<p><b>{backtest.RULES[r['rule']].name}.</b> {escape(r['rule_text'])} Tested from {_day(r['since'])} to "
        f"{_day(r['until'])}.</p>", f'<p class="lead">{escape(verdict(found))}</p>', _chart(r),
        _table(["", "Became", "A year", "Biggest fall from a high"],
               [[names[k], whole(v["became"]), pct(v["yearly_pct"]), pct(v["biggest_fall_pct"])]
                for k, v in results.items()]),
        f"<p>The rule owned the stock {r['time_owned_pct']}% of the time. It finished {r['trades_finished']} trades, "
        f"{r['trades_with_profit']} of them with a profit.</p>"]
    if (near := r["similar_settings"])["tests"]:
        parts.append(f"<p>With slightly different numbers, it became {whole(near['lowest'])} to "
                     f"{whole(near['highest'])}. A wide gap means the result depends on luck with the numbers.</p>")
    parts += ["<h2>Year by year</h2>", _table(["Year", *(names[k] for k in results)], [
        [y, *(pct(v["by_year"][y]) for v in results.values())] for y in results["rule"]["by_year"]]),
        "<p>The first and the last year are not whole years.</p>",
        "<h2>The three rules on this stock</h2>", _table(
            ["Rule", "How", "From", "Became", "Just holding", "Biggest fall", "Trades"],
            [[o["rule"], o["text"], _day(o["since"]), whole(o["became"]), whole(o["hold"]), pct(o["fall"]), o["trades"]]
             for o in found["rules"]], text=3),
        "<p>Each rule is compared with holding from its own first day, because some need more days to begin.</p>"]
    if w:
        t = w["typical"]
        row = lambda x: [x["name"], pct(x["rule_pct"]), pct(x["hold_pct"]), x["trades"]]  # noqa: E731
        heads = ["Name", "The rule", "Just holding", "Trades"]
        parts += ["<h2>The same rule on every stock you follow</h2>",
                  f"<p>It beat just holding on {w['beat_holding']} of {w['stocks']} stocks, made a profit on "
                  f"{w['made_money']}, and had a smaller biggest fall on {w['smaller_fall']}. For the typical stock, "
                  f"the rule made {pct(t['rule_pct'])} and holding made {pct(t['hold_pct'])}.</p>"]
        if len(w["rows"]) > 20:
            parts += ["<h3>Where the rule did best against holding</h3>",
                      _table(heads, [row(x) for x in w["rows"][:10]]),
                      "<h3>Where it did worst</h3>", _table(heads, [row(x) for x in w["rows"][:-11:-1]])]
        else:
            parts.append(_table(heads, [row(x) for x in w["rows"]]))
        parts.append(f"<p>{escape(' '.join(w['notes']))}</p>")
    price = lambda v: "–" if v is None else money(v, r["currency"])  # noqa: E731
    sold = lambda t: _day(t["sold"]) if t["sold"] else "still owned"  # noqa: E731
    trades = [[_day(t["bought"]), sold(t), price(t["bought_at"]), price(t["sold_at"]), t["days"], pct(t["result_pct"])]
              for t in r["trades"]]
    parts += [
        "<h2>Every trade</h2>", _table(["Bought", "Sold", "At", "Sold at", "Days", "Result"], trades, text=2)
        if trades else "<p>The rule never bought.</p>",
        "<h2>How this was worked out</h2>", "<ul>" + "".join(f"<li>{escape(n)}</li>" for n in [*r["notes"], WARNING])
        + "</ul>", f"<p>Made on {_day(str(date.today()))} by Market Intelligence.</p>"]
    return _page(f"Backtest: {r['name']}", parts)


def excel(found: dict) -> bytes:
    r, w = found["test"], found["wide"]
    names, results = _names(r), r["results"]
    cash = lambda v: None if v is None else Decimal(str(v))  # noqa: E731
    pages = {
        "Summary": ([["Stock", r["name"]], ["Rule", r["rule_text"]], ["From", r["since"]], ["To", r["until"]],
                     ["Cost of each buy or sell, %", r["cost_pct"]], [], [verdict(found)], [],
                     ["", f"Became, {r['currency']}", "A year, %", "Biggest fall, %"],
                     *[[names[k], cash(v["became"]), float(v["yearly_pct"]), float(v["biggest_fall_pct"])]
                       for k, v in results.items()], [],
                     *[[n] for n in [*r["notes"], WARNING]]], [30, 18, 14, 18]),
        "Years": ([["Year", *(f"{names[k]}, %" for k in results)],
                   *[[y, *(float(v["by_year"][y]) for v in results.values())] for y in results["rule"]["by_year"]]],
                  [10, 16, 18, 18]),
        "Trades": ([["Bought", "At", "Sold", "Sold at", "Days", "Result, %"],
                    *[[t["bought"], cash(t["bought_at"]), t["sold"], cash(t["sold_at"]), t["days"],
                       float(t["result_pct"])] for t in r["trades"]]], [12, 14, 12, 14, 8, 12]),
        "Rules": ([["Rule", "How", "From", "Became", "Just holding", "Biggest fall, %", "Trades"],
                   *[[o["rule"], o["text"], o["since"], cash(o["became"]), cash(o["hold"]), float(o["fall"]),
                      o["trades"]] for o in found["rules"]]], [18, 70, 12, 14, 14, 16, 8]),
        "Day by day": ([["Day", *(names[k] for k in r["lines"])],
                        *[[d, *(cash(points[i][1]) for points in r["lines"].values())]
                          for i, (d, _) in enumerate(r["lines"]["rule"])]], [12, 16, 16, 16])}
    if w:
        pages["Every stock"] = (
            [["Symbol", "Name", "From", "The rule, %", "Just holding, %", "Biggest fall, rule, %",
              "Biggest fall, holding, %", "Trades"],
             *[[x["symbol"], x["name"], x["since"], *(float(x[k]) for k in
                ("rule_pct", "hold_pct", "rule_fall_pct", "hold_fall_pct")), x["trades"]] for x in w["rows"]],
             [], *[[n] for n in w["notes"]]], [14, 34, 12, 14, 16, 20, 22, 8])
    return sheets.book(pages, plain=("Summary",))
