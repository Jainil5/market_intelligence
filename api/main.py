"""The Market Intelligence API. Runs on this computer; interactive docs are at /docs.

Money is returned as text (for example "3520.50") so no precision is lost on the way.
"""

import subprocess
import sys
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from functools import partial
from hmac import compare_digest
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from brokers import cas, csv_import, tradebook
from engine import (
    alerts,
    backtest,
    backup,
    checkup,
    compare,
    config,
    database,
    download,
    events,
    forecasts,
    fund_returns,
    funds,
    habits,
    holdings_research,
    indicators,
    leaks,
    market,
    notify,
    outside,
    portfolio,
    redflags,
    report,
    research,
    results_day,
    returns,
    screener,
    tax,
    taxwatch,
    wealth,
    whatif,
)
from leo import briefs, client, detective, draft_alert, investigate, leo, monthly, mywhy, tasks, worry
from sources import news

LOCAL = {"127.0.0.1", "localhost", "::1"}
MAX_UPLOAD = 5_000_000
Market = Literal["IN", "US", "CRYPTO"]
Limit = Annotated[int, Query(ge=1, le=500)]


def guard(request: Request) -> None:
    """Keep other people and other websites out of the user's portfolio."""
    key = config.api_key()
    if key:
        if not compare_digest(request.headers.get("x-api-key", "").encode(), key.encode()):
            raise HTTPException(401, "Send the right X-API-Key header")
        return
    # Without a key, only this computer may ask. Checking the Host and Origin names stops a web page
    # open in the user's browser from reaching this API behind their back.
    origin = request.headers.get("origin")
    if request.url.hostname not in LOCAL or (origin and urlsplit(origin).hostname not in LOCAL):
        raise HTTPException(403, "Only this computer can use the API. Set MI_API_KEY to allow others.")


app = FastAPI(title="Market Intelligence", version="0.1.0", dependencies=[Depends(guard)],
              description="What moved, why it moved, and what it means for what you own. Explains, never advises.")


@app.exception_handler(database.NotFound)
def _not_found(_: Request, e: Exception):
    return JSONResponse({"detail": str(e)}, 404)


@app.exception_handler(csv_import.ImportProblem)
def _bad_import(_: Request, e: csv_import.ImportProblem):
    return JSONResponse({"detail": "Nothing was imported", "errors": e.errors[:100]}, 422)


@app.exception_handler(ValueError)
def _bad_value(_: Request, e: Exception):
    return JSONResponse({"detail": str(e)}, 422)


@app.exception_handler(database.AlreadyRunning)
def _busy(_: Request, e: Exception):
    return JSONResponse({"detail": str(e)}, 409)


# --- Status ---

@app.get("/health", tags=["status"])
def health():
    return {"status": "ok", "mode": config.mode(), "ai": client.status()}


@app.get("/jobs", tags=["status"])
def jobs(limit: Limit = 20):
    return database.rows("SELECT * FROM job_runs ORDER BY id DESC LIMIT ?", (limit,))


@app.get("/jobs/{run_id}", tags=["status"])
def job(run_id: int):
    found = database.rows("SELECT * FROM job_runs WHERE id = ?", (run_id,))
    if not found:
        raise database.NotFound(f"No job {run_id}")
    return found[0]


# --- Markets ---

class Reason(BaseModel):
    text: str = Field(max_length=2000)


class NewInstrument(BaseModel):
    symbol: str = Field(min_length=1, max_length=30)
    name: str = Field(min_length=1, max_length=200)
    market: Literal["IN", "US"]
    sector: str = "Unknown"
    yahoo: str = Field("", description="Yahoo Finance symbol, if it is not the usual one")


@app.get("/instruments", tags=["markets"])
def search(q: str = "", market: Market | None = None, limit: Limit = 50):
    return database.search(q, market, limit)


@app.post("/instruments", status_code=201, tags=["markets"])
def add_instrument(body: NewInstrument):
    return database.add_instrument(**body.model_dump())


@app.get("/quotes/{symbol}", tags=["markets"])
def quote(symbol: str):
    found = market.fresh_quote(symbol)
    if not found:
        raise database.NotFound(f"No price for {symbol.upper()} yet")
    return market.plain(found)


@app.get("/candles/{symbol}", tags=["markets"])
def candles(symbol: str, timeframe: Literal["1d", "1w", "1mo"] = "1d", with_indicators: bool = False,
            limit: Annotated[int, Query(ge=1, le=5000)] = 500):
    info = database.instrument(symbol)
    market.fresh_quote(symbol)
    bars = indicators.resample(market.candles(info["symbol"]), timeframe)
    if with_indicators and not bars.empty:
        bars = indicators.add_all(bars)
    bars = bars.tail(limit).astype(object)
    return {"symbol": info["symbol"], "currency": info["currency"], "timeframe": timeframe,
            "candles": bars.where(bars.notna(), None).to_dict("records")}


class ScreenRequest(BaseModel):
    market: Literal["IN", "US"] = "IN"
    filters: dict[str, tuple[float | None, float | None]] = Field(
        {}, description="Field to [at least, at most]; null means no limit. Fields: " + ", ".join(screener.FIELDS),
        examples=[{"pe_ratio": [None, 25], "return_on_equity_pct": [15, None]}])
    sectors: list[str] = []
    sort_by: str = "market_cap"
    highest_first: bool = True


@app.get("/habits/{symbol}", tags=["markets"])
def price_habits(symbol: str):
    """Deep falls and how long they lasted, what holding it for a while brought, and its good and bad weeks."""
    return habits.build(symbol)


@app.post("/screener", tags=["markets"])
def run_screener(body: ScreenRequest):
    """Stocks that pass every filter. A stock with no number for a filter is left out and counted in no_data."""
    return screener.screen(body.market, body.filters, body.sectors, body.sort_by, body.highest_first)


@app.get("/compare", tags=["markets"])
def compare_prices(symbols: Annotated[list[str], Query(description="1 to 5 symbols")],
                   days: Annotated[int, Query(ge=5, le=1825)] = 365):
    """How several stocks, indices or coins moved over the same time."""
    return compare.compare(symbols, days)


class RuleTest(BaseModel):
    rule: Literal["trend", "dip", "breakout"] = "trend"
    settings: dict[str, int] = Field({}, description="trend: short, long (days). dip: buy, sell (RSI). "
                                     "breakout: high, low (days). Leave out for the usual ones.")
    cost_pct: Annotated[float, Field(ge=0, le=5)] = backtest.COST_PCT


@app.post("/backtest/{symbol}", tags=["markets"])
def test_a_rule(symbol: str, body: RuleTest):
    """How a simple rule would have done on past prices, next to holding the stock and to the index."""
    return backtest.run(symbol, body.rule, body.settings, body.cost_pct)


@app.get("/backtest/{symbol}/report", tags=["markets"])
def backtest_report(symbol: str, rule: Literal["trend", "dip", "breakout"] = "trend",
                    file: Literal["html", "xlsx"] = "html"):
    """The whole test, with the usual settings, as a web page to print or an Excel file."""
    found = report.build(symbol, rule)
    if file == "html":
        return HTMLResponse(report.html(found))
    name = f'attachment; filename="backtest-{found["test"]["symbol"]}-{rule}.xlsx"'
    return Response(report.excel(found), headers={"Content-Disposition": name},
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


@app.post("/backtest-all/{code}", tags=["markets"])
def test_a_rule_everywhere(code: Literal["IN", "US"], body: RuleTest):
    """The same rule on every followed stock, to see if one good result was luck."""
    return backtest.everywhere(code, body.rule, body.settings, body.cost_pct)


@app.get("/dividends/{symbol}", tags=["markets"])
def get_dividends(symbol: str):
    market.actions_since({database.instrument(symbol)["symbol"]: market.days_ago(market.HISTORY_DAYS)})
    return {"symbol": symbol.upper(), "dividends": market.dividends(symbol)}


@app.get("/economy", tags=["markets"])
def economy():
    """The rupee, oil, US interest and other numbers outside companies, and the odds on central bank decisions."""
    return outside.economy()


@app.get("/results", tags=["markets"])
def newest_results(symbol: Annotated[list[str] | None, Query(max_length=50)] = None):
    """The newest quarterly results of the given companies, or of what you own and watch."""
    wanted = [database.instrument(s)["symbol"] for s in symbol] if symbol else None
    return {"reports": results_day.recent(wanted), "waiting": results_day.waiting(wanted)}


@app.get("/research/{symbol}", tags=["markets"])
def company_research(symbol: str):
    """The facts for and against a company, similar companies, what the price takes for granted, and its risks."""
    return market.plain(research.build(symbol))


@app.put("/research/{symbol}/reason", status_code=204, tags=["markets"])
def save_reason(symbol: str, body: Reason):
    """Why you own or watch it, in your own words. An empty text removes it."""
    research.save_reason(symbol, body.text)


@app.get("/fundamentals/{symbol}", tags=["markets"])
def fundamentals(symbol: str):
    return market.fundamentals(symbol)


@app.get("/markets/{code}", tags=["markets"])
def overview(code: Market, top: Annotated[int, Query(ge=1, le=50)] = 5):
    return market.overview(code, top)


@app.get("/watchlists/{name}", tags=["markets"])
def watchlist(name: str):
    items = database.rows("SELECT symbol FROM watchlist_items WHERE watchlist = ? ORDER BY symbol", (name,))
    return {"watchlist": name, "items": [{"symbol": i["symbol"], "quote": market.plain(market.quote(i["symbol"]))}
                                         for i in items]}


@app.put("/watchlists/{name}/{symbol}", status_code=204, tags=["markets"])
def watch(name: str, symbol: str):
    database.watch(name, symbol)


@app.delete("/watchlists/{name}/{symbol}", status_code=204, tags=["markets"])
def unwatch(name: str, symbol: str):
    database.watch(name, symbol, on=False)


# --- Portfolio ---

class NewTransaction(BaseModel):
    symbol: str
    type: Literal["buy", "sell", "bonus", "split"] = "buy"
    quantity: Decimal = Field(gt=0, description="Units. For a split: new units for each old one.")
    price: Decimal = Field(Decimal(0), ge=0, description="Price of one unit. Not used for bonus and split.")
    date: str = Field(description="YYYY-MM-DD", examples=["2024-03-05"])
    account: str = "Main"
    note: str = Field("", max_length=1000, description="Why I bought this")


@app.get("/portfolio", tags=["portfolio"])
def get_portfolio():
    """Your shares and crypto. `mutual_funds` holds the funds, and `with_mutual_funds` is the total of everything."""
    market.freshen(portfolio.owned_symbols())
    if funds.holdings():
        funds.latest()
    summary = portfolio.summary()
    whole = wealth.build(summary)
    return market.plain({**summary, "mutual_funds": whole["mutual_funds"], "with_mutual_funds": whole["total"]})


@app.get("/portfolio/transactions", tags=["portfolio"])
def transactions(symbol: str | None = None):
    return portfolio.transactions(symbol and symbol.upper())


@app.post("/portfolio/transactions", status_code=201, tags=["portfolio"])
def add_transaction(body: NewTransaction):
    return portfolio.add(**body.model_dump())


@app.delete("/portfolio/transactions/{transaction_id}", status_code=204, tags=["portfolio"])
def delete_transaction(transaction_id: int):
    portfolio.delete(transaction_id)


@app.post("/portfolio/import", tags=["portfolio"])
def import_file(file: Annotated[UploadFile, File()], account: Annotated[str, Form()] = "Main",
                dry_run: Annotated[bool, Form()] = False):
    content = file.file.read(MAX_UPLOAD + 1)
    if len(content) > MAX_UPLOAD:
        raise HTTPException(413, "The file is too large (limit 5 MB)")
    return csv_import.load(content, file.filename or "", account, dry_run)


@app.get("/portfolio/returns", tags=["portfolio"])
def portfolio_returns():
    """Your return a year, against the same money put into the Nifty 50 on the same days."""
    market.freshen(["NIFTY50", *portfolio.owned_symbols()])
    return market.plain(returns.against_nifty())


@app.get("/funds/returns", tags=["funds"])
def fund_returns_against_nifty():
    """Your return a year on mutual funds, against the same money put into the Nifty 50 on the same days."""
    market.freshen(["NIFTY50"])
    funds.latest()
    return market.plain(fund_returns.against_nifty())


@app.get("/portfolio/checkup", tags=["portfolio"])
def portfolio_checkup():
    """How the money is spread, what moves together, and what bad markets would have done to today's holdings."""
    market.freshen(portfolio.owned_symbols())
    return market.plain(checkup.build())


@app.get("/portfolio/research", tags=["portfolio"])
def portfolio_research():
    """Every company you own: what changed since you last looked, what they have in common, and your own reasons."""
    return market.plain(holdings_research.build())


class WhatIf(BaseModel):
    moves: dict[str, float] = Field({}, description="Percent, by factor: india, us, dollar, oil", max_length=4)
    stock: str | None = Field(None, description="One of your stocks with a change of its own")
    stock_change_pct: float = 0


@app.post("/portfolio/what-if", tags=["portfolio"])
def what_if(body: WhatIf):
    """What a move of the market, the dollar, oil or one stock might do to your holdings, going by past habits."""
    return market.plain(whatif.build(body.moves, body.stock, body.stock_change_pct))


@app.get("/portfolio/matters", tags=["portfolio"])
def portfolio_matters():
    """The few things that need a look today, and what was checked and put aside."""
    return market.plain(worry.build())


@app.put("/portfolio/one-message", status_code=204, tags=["portfolio"])
def portfolio_one_message(on: bool):
    """Turn several messages a day into one in the evening. Price alerts and serious warnings still come at once."""
    worry.set_one_message(on)


@app.get("/portfolio/why", tags=["portfolio"])
def portfolio_why():
    """The latest session in rupees: what the market, the sectors and the stocks themselves did to your holdings."""
    return market.plain(mywhy.build())


@app.get("/portfolio/tax-dates", tags=["portfolio"])
def portfolio_tax_dates():
    """What tax dates would change for the Indian shares you own. Estimates at the plain rates, and no advice."""
    return market.plain(taxwatch.build())


@app.get("/portfolio/review", tags=["portfolio"])
def portfolio_review(month: Annotated[str | None, Query(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")] = None):
    """A finished month, such as 2026-11: three things that changed and one to check. The default is the last one."""
    found = monthly.build(month)
    return market.plain({**found, "summary": monthly.verdict(found)})


@app.get("/red-flags", tags=["market"])
def red_flags(symbol: Annotated[list[str] | None, Query(max_length=50)] = None, mine: bool = False,
              days: Annotated[int, Query(ge=1, le=365)] = 30):
    """Warning signs in the titles of company notices. A flag is a reason to open the notice, not proof."""
    wanted = ([database.instrument(s)["symbol"] for s in symbol] if symbol else
              portfolio.owned_symbols() if mine else None)
    return redflags.find(wanted, days)


@app.put("/portfolio/limit", tags=["portfolio"])
def largest_share(percent: Annotated[Decimal | None, Query(ge=1, le=99)] = None):
    """Send a message when one stock grows past this share of the portfolio. Leave it out to turn that off."""
    return {"limit_pct": market.plain(checkup.set_limit(percent))}


@app.get("/portfolio/history", tags=["portfolio"])
def portfolio_history():
    """Day by day: money put in, what it became, and the same money in the Nifty 50."""
    return returns.history()


@app.get("/portfolio/dividends", tags=["portfolio"])
def portfolio_dividends():
    """Dividends on your shares, before tax."""
    return market.plain(returns.dividends())


@app.get("/unusual-moves", tags=["market"])
def unusual_moves(market_code: Annotated[Literal["IN", "US"], Query(alias="market")] = "IN",
                  days: Annotated[int, Query(ge=1, le=20)] = 1):
    """Moves far outside a stock's habit, and what was filed or reported at the same time. That is a clue, not proof."""
    return detective.cases(market_code, days)


@app.get("/calendar", tags=["market"])
def calendar(symbol: Annotated[list[str] | None, Query(max_length=50)] = None, mine: bool = False,
             days: Annotated[int, Query(ge=0, le=180)] = 14):
    """Results, board meetings, dividends, bonuses and splits that are coming up. `mine` is what you own or watch."""
    wanted = [database.instrument(s)["symbol"] for s in symbol] if symbol else events.mine() if mine else None
    return {"notices_up_to": events.read_up_to(), "events": events.upcoming(wanted, days)}


@app.post("/backup", tags=["portfolio"])
def make_backup():
    """Save what you entered to the backup folders. To bring it back, use the Data tab or `mi restore`."""
    problems = backup.save()
    return {"saved": [f.name for f in backup.saved()][:1], "problems": problems}


@app.get("/portfolio/tax", tags=["portfolio"])
def portfolio_tax(year: Annotated[str | None, Query(pattern=r"^\d{4}-\d{2}$")] = None):
    """Capital gains on Indian shares by financial year, such as 2025-26. It does not work out the tax owed."""
    found = tax.summary()
    if year:
        found["years"] = [y for y in found["years"] if y["year"] == year]
    return market.plain(found)


@app.get("/portfolio/tax.xlsx", tags=["portfolio"])
def portfolio_tax_file(year: Annotated[str, Query(pattern=r"^\d{4}-\d{2}$")]):
    name = f'attachment; filename="capital-gains-{year}.xlsx"'
    return Response(tax.excel(year), headers={"Content-Disposition": name},
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


class ShareChange(BaseModel):
    symbol: str
    date: str
    kind: Literal["bonus", "split"]


@app.post("/portfolio/tax/share-change", status_code=204, tags=["portfolio"])
def tell_share_change(body: ShareChange):
    """Say whether extra shares were a bonus or a split. The questions are in GET /portfolio/tax."""
    tax.answer(body.symbol, body.date, body.kind)


class NewFund(BaseModel):
    code: str = Field(min_length=1, max_length=20, description="AMFI's code, from GET /funds/search")
    units: str = Field(max_length=30)
    paid: str = Field("", max_length=30, description="Rupees. Without it no profit can be worked out")
    bought: str = Field("", max_length=10, description="Such as 2024-03-05. Leave it out if you do not know")


@app.get("/funds/leaks", tags=["funds"])
def money_leaks():
    """What your mutual funds cost without being noticed: regular plans, funds that do the same job, and more."""
    problems = funds.refresh() if funds.holdings() else []
    found = leaks.build()
    if not found:
        raise HTTPException(404, "There are no mutual funds yet. Send a statement to POST /funds/statement")
    return market.plain({**found, "problems": problems})


@app.get("/funds/leaks.xlsx", tags=["funds"])
def money_leaks_file():
    found = leaks.build()
    if not found:
        raise HTTPException(404, "There are no mutual funds yet. Send a statement to POST /funds/statement")
    return Response(leaks.excel(found), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": "attachment; filename=money-leaks.xlsx"})


@app.get("/funds/search", tags=["funds"])
def search_funds(q: Annotated[str, Query(min_length=2, max_length=100)]):
    funds.refresh()
    return funds.search(q)


@app.post("/funds", status_code=201, tags=["funds"])
def add_fund(body: NewFund):
    funds.add(body.code, body.units, body.bought, body.paid)


@app.delete("/funds/{number}", status_code=204, tags=["funds"])
def remove_fund(number: int):
    funds.remove(number)


@app.post("/funds/statement", tags=["funds"])
def import_statement(file: Annotated[UploadFile, File(description="CAS PDF from CAMS, KFintech, NSDL or CDSL")],
                     password: Annotated[str, Form()] = "", dry_run: Annotated[bool, Form()] = True):
    """Read a fund statement. It is saved only when dry_run is false, and takes the place of the last one."""
    content = file.file.read(cas.MAX_BYTES + 1)
    if len(content) > cas.MAX_BYTES:
        raise HTTPException(413, "The file is too large (limit 15 MB)")
    found = cas.read(content, password)
    if not dry_run:
        funds.save_statement(found)
    return market.plain({**{k: found[k] for k in ("from", "to", "kind", "doubts")}, "saved": not dry_run, "funds": [
        {**{k: h[k] for k in ("name", "folio", "units", "nav")}, "entries": len(h["entries"])}
        for h in found["holdings"]]})


@app.post("/portfolio/tradebook", tags=["portfolio"])
def import_tradebook(files: Annotated[list[UploadFile], File(description="Tradebooks from Zerodha Console")],
                     dry_run: Annotated[bool, Form()] = True):
    """Read Zerodha tradebooks. Shows what would be saved, and saves it only when dry_run is false."""
    read = [(f.file.read(MAX_UPLOAD + 1), f.filename or "") for f in files[:30]]
    if any(len(content) > MAX_UPLOAD for content, _ in read):
        raise HTTPException(413, "A file is too large (limit 5 MB)")
    found = tradebook.plan(read)
    if not dry_run:
        tradebook.save(found)
    return market.plain({**{k: found[k] for k in ("left_out", "skipped")}, "saved": not dry_run, "stocks": [
        {k: s[k] for k in ("symbol", "trades", "new", "held", "splits", "replaces")} for s in found["stocks"]]})


# --- News ---

@app.get("/news", tags=["news"])
def get_news(symbol: str | None = None, mine: bool = False, limit: Limit = 50):
    symbols = [database.instrument(symbol)["symbol"]] if symbol else None
    if mine:
        owned = portfolio.owned_symbols()
        symbols = [s for s in symbols if s in owned] if symbols else owned
    return news.latest(symbols, limit=limit)


# --- Forecasts ---

@app.get("/forecasts/track-record", tags=["forecasts"])
def track_record(symbol: str | None = None):
    """Was the model right? 'live' is real use. 'backtest' is the test on days the model never saw."""
    if symbol:
        symbol = database.instrument(symbol)["symbol"]
    return {kind: [forecasts.track_record(h, kind, symbol) for h in forecasts.HORIZONS]
            for kind in ("live", "backtest")}


@app.get("/forecasts/models", tags=["forecasts"])
def models():
    return forecasts.models()


@app.get("/forecasts/{symbol}", tags=["forecasts"])
def forecast(symbol: str):
    return {"symbol": symbol.upper(), "forecasts": forecasts.latest(symbol)}


@app.get("/forecasts/{symbol}/history", tags=["forecasts"])
def forecast_history(symbol: str, kind: Literal["live", "backtest"] = "live", limit: Limit = 100):
    return forecasts.history(symbol, kind, limit)


# --- Alerts and messages ---

class NewAlert(BaseModel):
    symbol: str
    condition: Literal["price_above", "price_below", "rsi_above", "rsi_below", "up_from_buy_price",
                       "down_from_buy_price"]
    value: Decimal = Field(gt=0, description="A price, an RSI level, or a percentage from your average buy price")


class Sentence(BaseModel):
    text: str = Field(min_length=3, max_length=300, examples=["Tell me when Reliance goes above 3000"])


@app.get("/alerts", tags=["alerts"])
def list_alerts():
    return alerts.every()


@app.post("/alerts", status_code=201, tags=["alerts"])
def create_alert(body: NewAlert):
    return alerts.create(body.symbol, body.condition, body.value)


@app.post("/alerts/draft", tags=["alerts"])
def draft(body: Sentence):
    """Read a sentence as an alert. Nothing is saved: show it to the user, then POST it to /alerts."""
    return draft_alert.draft(body.text)


@app.patch("/alerts/{alert_id}", tags=["alerts"])
def pause_alert(alert_id: int, active: bool):
    return alerts.set_active(alert_id, active)


@app.delete("/alerts/{alert_id}", status_code=204, tags=["alerts"])
def delete_alert(alert_id: int):
    alerts.delete(alert_id)


@app.get("/notifications", tags=["alerts"])
def notifications(limit: Limit = 50):
    return notify.latest(limit)


@app.get("/briefs/{kind}", tags=["alerts"])
def brief(kind: Literal["morning", "weekly", "monthly"]):
    """What the brief would say right now."""
    write = {"morning": briefs.morning, "weekly": briefs.weekly, "monthly": monthly.write}[kind]
    return {"kind": kind, "text": write(datetime.now(briefs.INDIA).date())}


# --- Leo and the agents ---

class Question(BaseModel):
    question: str = Field(min_length=2, max_length=500)
    symbol: str | None = Field(None, description="What the user is looking at now")


@app.post("/leo/ask", tags=["leo"])
def ask(body: Question):
    return leo.ask(body.question, body.symbol)


@app.post("/leo/investigate", tags=["leo"])
def investigation(body: Question):
    """Leo looks into a question step by step. Takes seconds without the local AI, and minutes with it."""
    report = investigate.run(body.question, body.symbol)
    return {**report, "id": investigate.save(report)}


@app.get("/leo/reports", tags=["leo"])
def leo_reports():
    return investigate.reports()


@app.get("/leo/reports/{number}", tags=["leo"])
def leo_report(number: int):
    return investigate.report(number)


@app.delete("/leo/reports/{number}", tags=["leo"], status_code=204)
def delete_leo_report(number: int):
    investigate.delete(number)


class NewTask(BaseModel):
    question: str = Field(min_length=5, max_length=500)
    repeat: Literal["daily", "weekly", "results"]
    symbol: str | None = None
    tell: Literal["new", "always"] = "new"


@app.get("/leo/tasks", tags=["leo"])
def leo_tasks():
    """Questions Leo looks into again and again."""
    return tasks.every()


@app.post("/leo/tasks", tags=["leo"], status_code=201)
def new_leo_task(body: NewTask):
    return tasks.add(body.question, body.repeat, body.symbol, body.tell)


@app.post("/leo/tasks/{number}/run", tags=["leo"])
def run_leo_task(number: int):
    """Run it now. The report says which facts no earlier run had found."""
    return tasks.run(number, message=False)


@app.put("/leo/tasks/{number}", tags=["leo"])
def switch_leo_task(number: int, active: bool):
    return tasks.set_active(number, active)


@app.delete("/leo/tasks/{number}", tags=["leo"], status_code=204)
def delete_leo_task(number: int):
    tasks.delete(number)


@app.get("/leo/why/{symbol}", tags=["leo"])
def why(symbol: str):
    return leo.why_moved(symbol)


@app.get("/leo/chart/{symbol}", tags=["leo"])
def chart(symbol: str):
    return leo.explain_chart(symbol)


@app.get("/leo/analysis/{symbol}", tags=["leo"])
def analysis(symbol: str):
    return leo.analyse(symbol)


@app.get("/leo/portfolio", tags=["leo"])
def portfolio_today():
    market.freshen(portfolio.owned_symbols())
    return leo.portfolio_today()


@app.get("/agents/data/{symbol}", tags=["agents"])
def data_agent(symbol: str):
    agent = leo.data
    return [e for part in (agent.price, agent.chart, agent.fundamentals, agent.forecast) for e in part(symbol)]


@app.get("/agents/news/{symbol}", tags=["agents"])
def news_agent(symbol: str, days: Annotated[int, Query(ge=1, le=90)] = 7, limit: Limit = 20):
    return leo.news.recent([database.instrument(symbol)["symbol"]], days, limit)


@app.get("/agents/research/{code}", tags=["agents"])
def research_agent(code: Market):
    return leo.research.market(code)


# --- Jobs ---

def _run(name: str, run_id: int, work: Callable[[], list[str]]) -> None:
    with database.job(name, run_id) as notes:
        notes += work()


@app.get("/coverage", tags=["markets"])
def get_coverage():
    """How many of the largest Indian stocks are followed. US stocks, crypto and anything you own always are."""
    return {"top": database.top(), "choices": database.TOPS,
            "following": database.rows("SELECT market, COUNT(*) AS count FROM tracked GROUP BY market")}


@app.put("/coverage", tags=["markets"])
def set_coverage(top: Literal["50", "100", "500"]):
    """Choose Nifty 50, 100 or 500. Then call POST /jobs/download."""
    database.set_top(int(top))
    return get_coverage()


@app.post("/jobs/download", status_code=202, tags=["jobs"])
def download_everything(tasks: BackgroundTasks):
    """Fetch prices and company reports that are missing or old. Follow it at /jobs/{run_id}."""
    run_id = database.start_job("prices")
    tasks.add_task(_run, "prices", run_id, download.run)
    return {"run_id": run_id}


@app.post("/jobs/prices", status_code=202, tags=["jobs"])
def refresh_prices(tasks: BackgroundTasks):
    """Fetch prices for everything. Follow it at /jobs/{run_id}."""
    run_id = database.start_job("prices")
    tasks.add_task(_run, "prices", run_id, partial(download.prices, everything=True))
    return {"run_id": run_id}


@app.post("/jobs/news", status_code=202, tags=["jobs"])
def refresh_news(tasks: BackgroundTasks):
    def work() -> list[str]:
        new, failures = news.refresh()
        return [f"{new} new items", *failures]
    run_id = database.start_job("news")
    tasks.add_task(_run, "news", run_id, work)
    return {"run_id": run_id}


@app.post("/jobs/pipeline", status_code=202, tags=["jobs"])
def run_pipeline(tasks: BackgroundTasks, step: Literal["all", "check", "train", "predict"] = "all"):
    """Run the Spark pipeline in its own process, so a heavy job can never take the API down."""
    run_id = database.start_job("pipeline")

    def work():
        done = subprocess.run([sys.executable, "-m", "pipeline.run", step, "--run-id", str(run_id)],
                              cwd=config.ROOT, capture_output=True, text=True)
        if job(run_id)["status"] == "running":  # it died before it could report
            database.finish_job(run_id, "failed", done.stderr or f"Stopped with code {done.returncode}")
    tasks.add_task(work)
    return {"run_id": run_id}
