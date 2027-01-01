# Market Intelligence

**What moved, why it moved, and what it means for what you own.**

An API and app that run on your own laptop. They cover Indian stocks, US stocks, Bitcoin and Ethereum, and include an
agent called Leo. The app explains and never advises: it cannot trade, and it gives no buy, sell or hold calls.

## Start

You need Python 3.11 or newer. The price model also needs Java 17 or newer, because it runs on Spark.

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -e .
```

On Windows, PowerShell already uses `mi` for moving files. Type `mi.exe` there wherever it says `mi`, such as
`mi.exe start`.

Try it with made-up data, no internet needed:

```bash
mi --demo start
```

Use real prices (no keys needed):

```bash
mi download --top 100  # fetch prices, company reports, filings and news
mi start               # the app, the API and the daily worker together. Ctrl+C stops all three
```

Then see if every part works on your computer:

```bash
mi check               # tries each part and says what to fix. The Data page has it too, under Setup check
```

`mi start` opens the app in your browser, at http://127.0.0.1:8501. You can also run the parts one by one:

```bash
mi app                 # screens
mi api                 # API; docs at http://127.0.0.1:8000/docs
mi worker              # downloads and forecasts for you every day, and checks alerts
mi pipeline            # Spark: check old forecasts, retrain if needed, make new ones
```

### Start by itself

Alerts, results messages and briefs need the worker. It can start whenever you sign in to your computer, with no window
to keep open:

```bash
mi autostart on        # off removes it again, and status says how it is
```

It works on Mac, Windows and Linux with a desktop, and needs no administrator. If the worker stops, it starts again after
a minute. `mi start` then only opens the app and the API. Nothing can arrive while the computer is off or asleep; the
worker catches up when it is back. After you move the project or change its Python, run `mi autostart on` again.

`mi --demo` works in front of every command. Demo and real data are kept in separate folders under `data/`.

**Windows:** Spark cannot easily save files on plain Windows. Run `mi pipeline` inside WSL. The rest works normally.

### The app

| Tab | What is in it |
|---|---|
| Today | Your profit against the Nifty 50, markets, biggest moves, watchlist, news about what you own |
| What matters | The few things to look at today, why your money moved, red flags in company notices, tax dates, a monthly review |
| Investigate | Give Leo a question to look into step by step, or a task it repeats every day, every week or after results |
| What if | What a fall of the market, a dearer dollar or dearer oil might do to your holdings |
| My companies | Every company you own in one list: what changed, your own reasons, and problems they share |
| Money leaks | What your mutual funds cost without being noticed, in rupees |
| Portfolio | Shares, crypto and mutual funds in one total, a check-up of how your money is spread, return against the Nifty 50, dividends, capital gains for tax, trades, adding and importing |
| Stock | Chart, why it moved, company numbers, research (both sides of a company), price habits (deep falls, and what holding it brought), dividends, news, forecast |
| Results | The newest quarterly results of what you own or watch, what they changed, and how the share price took them |
| Economy | The rupee, oil, US interest and other outside numbers, and the odds on what central banks do next |
| Compare | Up to five stocks, indices or coins on one chart, and whether they move together |
| Screener | Stocks that match your filters |
| News | Headlines and filings, filtered by what you own, what you watch or market |
| Ask Leo | Questions in plain words |
| Forecasts | Model estimates and how often they were right |
| Detective | Stocks that moved far more than usual, and what was filed or reported around that time |
| Backtest | How a simple rule would have done on past prices, on one stock and on every stock |
| Replay | Practice on old charts: guess what came next, and see how often you were right |
| Calendar | Results, board meetings, dividends, bonuses and splits that are coming up |
| Alerts | Alerts, morning briefs, weekly reports and reminders |
| Data | Which stocks to follow, downloads, what is running, connections |

The app and the API use the same engine and the same database, so they always show the same numbers. The app does not
need the API to be running.

### Choose your stocks

Follow the Nifty 50, 100 or 500. The app remembers your choice, and you can change it at any time:

```bash
mi download --top 500
```

or pick it on the app's **Data** tab and press **Download data**.

| Choice | First download, roughly |
|---|---|
| `--top 50` | 2 minutes |
| `--top 100` (default) | 3 minutes |
| `--top 500` | 10 minutes |

- Prices go back 5 years. Later runs fetch only what is missing, so you can stop and carry on.
- 30 US stocks, Bitcoin, Ethereum and anything you own, watch or have an alert on are always followed.
- Choosing fewer stocks later deletes nothing. It only stops following the others.
- The lists come from NSE and are kept in `sources/nifty500.csv`. NSE changes them about twice a year: run `mi lists`.
- Downloaded data stays in `data/` on your computer. It is not put in the repo, because it is large, changes daily
  and Yahoo's prices are for personal use.

### Find stocks with the screener

Open **Screener** in the app. Filter Indian or US stocks by company numbers (market value, PE, price to book, profit
margin, return on equity, growth, debt, dividend yield) and by price (change over a day to a year, distance from the yearly high or
low, 50-day average, RSI, volume). Start from an example, or add your own filters. You can open a match on the chart
or save the list as CSV. The API has it at `POST /screener`, and Claude can use it through the connector.

- It searches the stocks you follow, so choose the Nifty 500 to search widely.
- A stock with a missing number is left out of that filter, and the screen says how many were.
- Company numbers are from the last yearly report. Some companies, such as Infosys, report in dollars, so their PE is
  left empty.
- For a stock that split two to four months ago, market value and PE can be empty, because Yahoo's number of shares
  cannot be trusted then.
- It lists what matches your filters. It does not tell you what to buy.

### Connect Claude

Claude can use this system for research on your saved prices, indicators, fundamentals, filings, news and forecasts.

```bash
mi connect
```

This prints what to paste into Claude Desktop, or the command to run for Claude Code. Claude starts the connector
itself, so nothing needs to be left running. It then has these tools, all read-only:

| Tool | What Claude gets |
|---|---|
| `search_instruments` | Symbols by name |
| `get_price_habits` | Past deep falls, how long they lasted, and what holding a share brought |
| `backtest_rule` | How a simple rule would have done on past prices |
| `get_unusual_moves` | Stocks that moved far more than usual, and the filings and news around that time |
| `get_results` | The newest quarterly results of a company and what they changed |
| `get_company_research` | Facts for and against a company, similar companies, what the price assumes, risks |
| `get_red_flags` | Warning signs in the titles of company notices |
| `get_calendar` | Results, dividends, bonuses and splits that are coming up |
| `get_quote`, `get_price_history` | Latest price; daily, weekly or monthly candles with indicators |
| `research_stock` | One stock: move, trend, fundamentals, news, forecasts |
| `why_did_it_move` | The latest move with evidence and a strength label |
| `get_market`, `scan_market` | A whole market: summary, or the stock screener |
| `get_news`, `get_forecast` | Headlines and filings; model estimates with their track record |
| `get_data_status` | What is saved and how fresh it is |
| `get_portfolio`, `get_portfolio_checkup`, `get_portfolio_research`, `get_what_matters`, `get_tax_dates`, `get_monthly_review`, `get_money_leaks`, `what_if`, `get_leo_reports` | Your holdings, how they are spread, what changed at the companies you own and your own reasons, what needs a look, tax dates, the monthly review what your mutual funds cost, what a shock might do, and Leo's reports. **Off** unless you set `MI_MCP_PORTFOLIO` to `1` |

What Claude reads is sent to Anthropic. That is why the portfolio is off by default. The connector works with Claude
on this computer (Claude Desktop and Claude Code), not with claude.ai in a browser.

### What is coming up

The Calendar tab shows announced dates for the stocks you own or watch, or for all of them. At 20:00 (Indian time) the
worker sends one reminder about the next day's events in your stocks. The same list is in the morning brief, and Leo can
answer "When are TCS results?".

- Indian dates come from the file NSE publishes after each trading day, and from BSE's notices during the day. The first
  time, 35 days of notices are read. If a company moves its results, the newest notice counts and the old day is shown.
- For US companies there is no free official list of future dates. The app only says when the same results came last year,
  from SEC filings, and marks it "around". US dividends are not listed.

### Market Detective

The Detective tab lists stocks that moved at least 3 times their usual daily move, and at least 2%, after taking out what
the whole market did. For each it shows filings, results and headlines from around the same time, or says "No clear reason
found". News at the same time is a clue, not proof.

After 19:10 (Indian time) the worker sends one message if a stock you own or watch is on the list. US stocks follow the
next morning. The list of filings comes from the file NSE publishes each trading day. It gives the day of a filing but not
the hour. Moves from before you first ran the app can only be checked for the past 35 days.

### What matters

- **Look at:** at most three things a day, and what was put aside with the reason. Serious warnings are always shown. The
  day's move is compared with a usual day for your holdings.
- **Why it moved:** each holding's change in rupees, split into the market, its sector and the stock itself.
- **Red flags:** an auditor leaving, a missed payment, pledged shares, a rating cut, fraud, late results, fines, managers
  leaving, and large sellers from NSE's lists. They are found by the words in the title of each notice, so some are missed.
  A flag is a reason to open the notice, not proof.
- **Tax dates:** shares that turn long-term soon, the unused tax-free limit, losses on paper, and advance tax dates. The
  amounts are estimates at the plain rates. It does not tell you to sell.
- **Monthly review:** three things that changed and one to check. The last month of a quarter shows all three months.

A serious warning about something you own is sent at once. Turn on **One message a day** to get the rest in one evening
message, and none when there is nothing to say.

### Both sides of a company

The Research tab on the Stock page puts the facts on two sides, for the company and against it. Fixed rules in
`engine/research.py` do the sorting. The tab also has:

- the newest quarter and year next to the same time a year before
- the company next to others of its sector and size
- how fast its cash must grow for today's price to make sense, with numbers you can change
- how far and how suddenly the price has fallen
- what people say on StockTwits and bet on Polymarket, kept apart from both sides
- your own reason for owning it, and what the reports have said since you bought
- what is new since the last day you looked

With the AI on your computer turned on, two sides can argue about it. One speaks for the company, one against, and each
answers the other. They can only use the facts on the page, and every turn is checked before you see it. There is no
winner, because this app does not say what to buy or sell.

The way of working, with analysts who gather facts and two sides who argue, comes from
[TradingAgents](https://github.com/TauricResearch/TradingAgents) by Tauric Research. The code here is our own.

### Let Leo investigate

Ask something wide on **Investigate**, such as "How does HDFC Bank compare with State Bank of India?".

- With the local AI on, Leo picks each lookup after reading what the last one brought, up to 7 steps. Without it, fixed
  rules pick them, up to 10.
- It can only use the lookups in `leo/toolbox.py`. They all read: none can trade, change your data or open a web page
  that a headline names.
- The report shows every step, its evidence, and what was looked for but not found.

**Tasks** are questions Leo repeats by itself: every evening (19:45 Indian time), every Saturday morning, or after a
company's results. You get a message only if a run finds a fact that no earlier run had. Daily prices do not count as
new. The worker must be running.

### What if

Each holding's weekly moves over two years are compared with those of its market, oil and the dollar. The same link is
then applied to the shock you choose. A link to oil or the dollar counts only if it is clear in the numbers. It is an
estimate from past habits, and does not say how likely the shock is.

### My companies

The same facts as on each stock's Research tab, for everything you own at once.

- **What changed** compares each company with the last day you looked, here or on its Research tab. The first visit only
  saves the starting point.
- **What they share** lists a problem only if two or more of your companies have it, and how much of your money they are.
- **Your reasons** puts what you wrote next to the weightiest fact on each side. It is saved on your computer.
- Crypto and mutual funds have no company behind them, so they are left out.

### Results day

The Results tab has a report for each company you own or watch. When new results come out, you get a message.

- For Indian companies, the figures come from the data file each company files with NSE. NSE's list only holds the newest
  20 filings, so the background worker reads it every five minutes on a day your company gives results. If it still
  misses one, the figures come from Yahoo, usually some days later.
- Yahoo lacks a quarter for many Indian companies. That quarter is worked out as the whole year less the other three,
  and the report says so.
- A company's own filing is only compared with Yahoo's older numbers when both agree on an earlier period.
- US figures come from Yahoo. The day comes from SEC EDGAR.

### Money leaks

Import your mutual fund statement (CAS) as a PDF, or add a fund by hand. The report shows:

- **Regular plans:** what they cost you more than the direct plans of the same funds, a year and so far. This comes from
  both plans' real prices, published by AMFI, and not from an estimate of the fee.
- **Moving:** the tax it would bring today, and how long the saved cost takes to make up for it.
- **Funds that do the same job,** funds behind the typical one of their kind over three and five years, your SIPs, and
  small funds you may have forgotten.

A CAS from CAMS covers KFintech's funds too. Ask for **Detailed** and **with zero balance folios**, from before your
first purchase. Statements from NSDL and CDSL work without the past cost. The PDF, its password, your name and your PAN
are never saved. Which shares your funds have in common is not checked, because no official source has it in one place.
The app explains costs. It never says to switch.

Your funds are also in the total on **Today** and **Portfolio**. Shares and funds are shown next to each other, because
fund prices come once a day, at night. The profit of a fund needs what you paid: a CAS has it, and there is a box for it
when you add a fund by hand. ETFs trade like shares, so they count with your shares and not with your funds. The
check-up, the tax pages and the monthly review are about your shares only.

### Portfolio check-up

**Portfolio**, then **Check-up**, describes the mix you own now. It never says what to do about it.

- **Where your money is:** the share of each stock and sector, and how much of the weekly ups and downs each one causes.
- **What moves together:** pairs of holdings that rise and fall at the same time, over the past two years.
- **If a bad market came again:** what today's holdings would have done in the Nifty 50's three deepest falls in the
  saved prices. A stock that was not listed yet is counted as moving with the index, and named.
- **When one stock gets large:** choose a share, and the worker sends one message when a stock grows past it.

These are estimates from past prices. The next fall can be worse.

### Corrected prices

Yahoo's history has some false jumps in Indian stocks. After each download, suspicious days are compared with the prices
NSE itself published. Older prices are then restated where a split or bonus was missed, or where the company was broken up.
The Data tab lists every correction. Break-ups that move the price by less than 20% are not noticed. US prices are not
checked.

### Backtesting

The Backtest tab tests a simple rule on saved prices and compares it with just holding the stock and with the Nifty 50 (or
the S&P 500). There are three rules: follow the trend, buy the dip, and buy new highs. You can change their numbers.

- A rule decides on the closing price and trades at the next day's opening price, so it never uses the future.
- Each buy and each sale costs 0.2%, which you can change. Dividends are counted for one stock, tax is not.
- "On every stock" runs the same rule on everything you follow. One good result is easy to find by luck.
- "Report" saves the whole test as a web page you can print to PDF, or as Excel.
- Leo answers questions such as "Would buying the dip have worked on TCS?"
- Companies that dropped out of the index are missing, so results look better than they really were.
- If a price jumps by more than any real move, because a split is missing at the source, the test starts after it.

### Back up what you entered

Prices can be downloaded again. Your trades, notes, alerts and choices cannot. The worker saves them once a day in the
`backups` folder next to the database, and keeps the last 14 days and one for each month. A backup on the same computer
is lost with it, so open **Data**, then **Backup**, and add a folder on a USB drive or one that syncs to the cloud.

```bash
mi backup
```

```bash
mi restore path/to/market-intelligence-2026-12-30.json
```

Restoring shows what is in the file, asks first, and saves what is there now. A backup has no API keys, and it is not
encrypted. **Portfolio**, then **Trades**, saves your trades as Excel.

### Alerts and briefs

Create alerts on the Alerts page, by form or by typing "Tell me when Reliance goes above 3000". Then keep `mi start` (or `mi worker`) running.

The worker checks alerts every minute, and writes a morning brief at 08:00 and a weekly report on Saturday at 09:00 (Indian
time). Each alert fires once, then waits for the value to move back before it can fire again. Alerts stop while the
laptop sleeps, and stock prices can be about 15 minutes late.

Messages appear as laptop pop-ups and on the Alerts page. To also get them on Telegram:

```bash
mi telegram on
```

This sends your alerts, and your portfolio value in the briefs, to Telegram's servers. `mi telegram off` stops it.

### Turn on the AI (optional)

Install [Ollama](https://ollama.com), then:

```bash
ollama pull nemotron-3.5-bolt:e2b
```

Without it, Leo shows the evidence instead of a written answer. Everything else is unaffected.

## Load your holdings from Zerodha

```bash
mi zerodha on
```

It tells you how to get a Kite Connect key. Then open **Portfolio** in the app and choose **Load from Zerodha**.

- You log in on Zerodha's own page, and check the list before anything is saved.
- Zerodha needs a fresh login each time you load. The app logs out as soon as it has read your holdings, and never
  saves the login.
- It only reads holdings. It has no code to place orders.
- Zerodha sends your average price, not your buy dates or past sales.
- To get booked profit and your return a year, import your tradebook too (below).
- Pledged, margin and sold-today shares are pointed out for you to check, because Zerodha does not document how it
  counts them.
- Run the app on its usual port, 8501. Zerodha sends you back to that address.

## How it fits together

```text
 Binance/Coinbase   Yahoo Finance   BSE + publisher RSS   Zerodha / CSV / typed
         \               |                 |                 /
          +--------------+--------+--------+----------------+
                                  |
                      engine (prices, portfolio) --- SQLite
                       /          |          \
          Spark pipeline     Leo + 3 agents    worker
          train, forecast    data, news,       daily jobs
                             research
                       \          |          /
                        API  and  Streamlit app
```

| Folder | What is in it |
|---|---|
| `engine/` | Database, portfolio maths, indicators, market numbers, forecast checking |
| `sources/` | One file per price or news source |
| `brokers/` | Zerodha sync, CSV and Excel import |
| `pipeline/` | Spark: features, training, forecasting |
| `leo/` | The agents, prompts and safety checks |
| `api/`, `app/`, `worker/` | API, screens, background jobs |
| `connector/` | MCP connector for Claude |

### The agents

| Agent | Gathers |
|---|---|
| Data | Price, volume, indicators, company fundamentals, model forecasts |
| News | Filings and headlines from around the time of a move |
| Research | A whole market: how many rose or fell, indices, leaders, sectors |
| **Leo** | Picks which agents to ask, then has the local AI explain what they found |

Python does all the maths and decides how strong the evidence is. The AI only writes sentences. An answer is thrown
away if it has a number or source that is not in the evidence, or if it sounds like advice.

### The price model, and checking if it was right

1. Spark builds features from daily prices. A test proves they never use future data.
2. Two kinds of model compete. The winner is tested once on recent days it has never seen.
3. Each day it estimates every price 1 and 5 trading days ahead, with a likely range. Estimates are never edited.
4. When the day arrives, the real price is filled in and the miss is recorded.
5. The model retrains after 30 days, or sooner if its real forecasts are worse than assuming no change.

The verdict always compares the model with the simplest guess, "the price will not change". Expect it to often say
**"No better than assuming no change"**. Daily prices are close to random, and the app says so rather than hiding it.

## Settings

| Variable | Default | Meaning |
|---|---|---|
| `MI_MODE` | `live` | `demo` uses made-up data |
| `MI_DATA_DIR` | `data/` | Where your data is kept |
| `MI_MODEL` | `nemotron-3.5-bolt:e2b` | Ollama model |
| `OLLAMA_URL` | `http://127.0.0.1:11434` | Where Ollama runs |
| `MI_MCP_PORTFOLIO` | off | `1` lets Claude read your portfolio through the connector |
| `MI_SEC_CONTACT` | none | Your name and email, sent only to SEC with each request |
| `MI_API_KEY` | none | If set, the API needs it in an `X-API-Key` header. Required to serve other computers |
| `MI_SPARK_MASTER` | `local[*]` | Set to use a Spark cluster |
| `MI_SPARK_MEMORY` | `2g` | Memory for Spark |

## Compare your return with the Nifty 50

This is about shares. Mutual funds have the same comparison, described at the end.

**Portfolio**, then **Against the Nifty 50**, shows your return a year (XIRR) next to the index, day by day and by stock. Each time you bought, the same rupees go into
the index at that day's close. When you sold, that index holding is sold too.

It needs your buy dates. In Zerodha Console, open **Reports**, then **Tradebook**, and download **Equity** as CSV. One
file covers at most a year, so download every year. On the **Add or import** tab, add all the files together under
**Import CSV or Excel**, check the list, and save.

- The tradebook has no splits or bonus shares, so they are added from Yahoo's list.
- If you loaded your holdings from Zerodha first, each stock is checked against them. A stock that does not add up is
  left out, and the page says why. Usually an IPO, a transfer or an older file is missing.
- Trades take the place of the holding loaded from Zerodha, so nothing is counted twice.
- Importing again later only adds what is new.
- Dividends are counted on both sides, before tax. Yours are worked out from Yahoo's list and the shares you held before
  each ex-dividend date, and count as cash. The Nifty 50's are put back into the index, measured by a real index fund
  (Nifty BeES), whose small yearly fee is therefore included.
- If dividends cannot be looked up, the page says so. Your brokerage and taxes are left out.
- A return a year is only shown once your first trade is a year old, and your money has been in for six months on
  average.

Choose **Mutual funds** on the same tab to compare those, fund by fund. It needs a detailed statement (CAS), or the buy date
and amount for a fund you add by hand. Both sides stop at the newest fund price. Units from before the statement begins
count from its first day. A fund with a missing amount is left out, with the reason. There is no day-by-day chart,
because AMFI's old prices come one whole day at a time.

## Capital gains for your tax return

**Portfolio**, then **Tax**, lists every sale of Indian shares by financial year: short-term, long-term, same-day trades
and dividends, how much of the tax-free limit for long-term gains is used, and an Excel file. Check it against your
broker's tax report. It does not work out the tax you owe.

- The oldest shares in an account count as sold first. Shares bought and sold on one day are matched with each other.
- The tradebook does not say if extra shares were a bonus or a split, and tax treats them differently. The tab asks you,
  and leaves those sales out until you answer. The return against the Nifty 50 is the same either way.
- Shares bought before February 2018 can use the price of 31 January 2018 as their cost. It comes from BSE's price
  file for that day.
- Not included: brokerage, losses from earlier years, US shares, crypto, futures and options.
- Rates and limits are in `engine/tax.py`, with the day they were last checked. Check them again after each Budget.

## Good to know

- Brokerage and charges are not in the profit figures.
- Dollar holdings are converted to rupees at the latest rate, not the rate on the day you bought.
- 1 USDT is treated as 1 USD for Binance prices.
- Yahoo Finance is an unofficial source for personal use. Replace `sources/yahoo.py` with a licensed one before
  offering this to other people. Check BSE's terms too.
- Filings come from BSE (India) and SEC EDGAR (US). News comes from Economic Times, Mint, the Wall Street Journal,
  Yahoo Finance and CoinDesk.
- Some items are never counted as a reason for a move: routine paperwork such as trading-window notices, opinion
  pieces such as "Should you buy…?", and filings made after trading closed that day. SEC insider-trade forms are not
  saved at all.
- SEC asks programs to say who runs them. Set `MI_SEC_CONTACT` to your name and email if you like. It is sent only to
  SEC, and nothing is sent if you leave it empty.
- Get legal advice on SEBI rules before a public launch, especially about showing price forecasts.

## Not built yet

- Angel One sync
- Which shares your mutual funds have in common
- One view for a whole family, bank balances and subscriptions. These need consent and data that a private app cannot get.

## Development

Run `pip install -e .` again after pulling changes that add folders.

```bash
pip install -e ".[dev]"
ruff check .
pytest -m "not spark"    # seconds
pytest -m spark          # under a minute, needs Java
```

`app/static/lightweight-charts.js` is TradingView Lightweight Charts, under the Apache 2.0 licence. Keep its credit
visible. The font in the same folder is Anek Latin, under the SIL Open Font License.
