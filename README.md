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

Try it with made-up data, no internet needed:

```bash
mi --demo app
```

Use real prices (no keys needed):

```bash
mi app                 # screens
mi api                 # API; docs at http://127.0.0.1:8000/docs
mi refresh             # fetch all prices and news now
mi pipeline            # Spark: check old forecasts, retrain if needed, make new ones
mi worker              # does the last two for you, every day
```

`mi --demo` works in front of every command. Demo and real data are kept in separate folders under `data/`.

**Windows:** Spark cannot easily save files on plain Windows. Run `mi pipeline` inside WSL. The rest works normally.

### Turn on the AI (optional)

Install [Ollama](https://ollama.com), then:

```bash
ollama pull nemotron-3.5-bolt:e2b
```

Without it, Leo shows the evidence instead of a written answer. Everything else is unaffected.

## How it fits together

```text
 Binance/Coinbase   Yahoo Finance   BSE + publisher RSS   CSV / Excel / typed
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
| `brokers/` | CSV and Excel import |
| `pipeline/` | Spark: features, training, forecasting |
| `leo/` | The agents, prompts and safety checks |
| `api/`, `app/`, `worker/` | API, screens, background jobs |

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
| `MI_API_KEY` | none | If set, the API needs it in an `X-API-Key` header. Required to serve other computers |
| `MI_SPARK_MASTER` | `local[*]` | Set to use a Spark cluster |
| `MI_SPARK_MEMORY` | `2g` | Memory for Spark |

## Good to know

- Brokerage and charges are not in the profit figures.
- Dollar holdings are converted to rupees at the latest rate, not the rate on the day you bought.
- 1 USDT is treated as 1 USD for Binance prices.
- Yahoo Finance is an unofficial source for personal use. Replace `sources/yahoo.py` with a licensed one before
  offering this to other people. Check BSE's terms too.
- News comes from BSE filings, Economic Times, Mint and CoinDesk. There is no news source for US stocks yet, so
  "Why did it move?" will usually answer "No clear reason found" for them.
- Routine paperwork, such as trading-window notices, is saved but never counted as a reason for a move.
- Get legal advice on SEBI rules before a public launch, especially about showing price forecasts.

## Not built yet

- MCP connector, so Claude can use this system for research
- Alerts, Telegram, morning brief and weekly report
- Angel One and Zerodha sync, SEC filings, more stocks, comparison charts, XIRR
- Market Detective, screener, backtesting, chart replay

## Development

```bash
pip install -e ".[dev]"
ruff check .
pytest -m "not spark"    # seconds
pytest -m spark          # under a minute, needs Java
```

`app/static/lightweight-charts.js` is TradingView Lightweight Charts, under the Apache 2.0 licence. Keep its credit
visible.
