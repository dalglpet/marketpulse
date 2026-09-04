# Market Pulse

A locally-run, dark mode dashboard that summarizes today's stock market, cryptocurrency, and Kalshi prediction markets in plain English — built for someone new to investing.

Everything runs on your own machine: no API keys, no rate limits, no paid tiers.

## How it works

Market Pulse pulls from three data sources and narrates them with a local LLM:

- **yfinance** (via a local FastAPI server) — verified stock, index, sector ETF, and crypto prices
- **Kalshi's public API** — live prediction market data (top markets, categories, movers)
- **SearXNG** — news and narrative context, with full article text pulled via `trafilatura`
- **Ollama** (`gemma3:4b` by default) — turns verified data + context into plain-English summaries

### Pipelines

**API-backed sections** (Market Snapshot, Crypto Snapshot, Investor Mood, Kalshi Overview):
1. Fetch verified numbers from yfinance or Kalshi's API (cached 30 min).
2. Run SearXNG searches for narrative context.
3. Single LLM call narrates using verified data + search context.

**Search-only sections** (What Moved the Market, Sectors, Trends):
1. Run SearXNG searches and extract full article text.
2. Stage 1 LLM call extracts structured facts (JSON mode).
3. Grounding validation nulls out any number not actually found in the source text.
4. Stage 2 LLM call narrates using the validated facts + context.

Sections backed by verified data show a green **API** badge in the UI.

### Extras

- **Sector performance** — tracks all 11 S&P sector ETFs (XLK, XLF, XLE, XLV, etc.)
- **Watchlists** — quick-glance prices for AAPL, NVDA, MSFT, GOOGL, AMZN (stocks) and BTC, ETH, SOL, XRP, BNB (crypto)
- **Altcoin trends** — SOL, XRP, ADA, DOGE, BNB, AVAX alongside BTC/ETH

## Prerequisites

- Python 3.10+
- [SearXNG](https://github.com/searxng/searxng) running at `http://localhost:8080` with JSON output enabled
- [Ollama](https://ollama.com) running at `http://localhost:11434`, with `gemma3:4b` pulled:
  ```bash
  ollama pull gemma3:4b
  ```

### Enable SearXNG JSON output

In your SearXNG `settings.yml`:

```yaml
search:
  formats:
    - html
    - json
```

Restart the container, then verify at `http://localhost:8080/search?q=test&format=json`.

## Setup

```bash
git clone <your-repo-url>
cd market_pulse
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

## Running (two terminals)

**Terminal 1 — market data API:**
```bash
source venv/bin/activate
uvicorn market_api:app --port 8000
```

**Terminal 2 — Market Pulse dashboard:**
```bash
source venv/bin/activate
python app.py
```

Then open **http://127.0.0.1:5000**.

> No Kalshi API key is needed — Market Pulse hits Kalshi's public read-only market endpoints directly.

## Yahoo Finance ticker formats

Yahoo data has a 15–20 minute delay.

| Type | Examples |
|---|---|
| Indices | `^GSPC` (S&P 500), `^DJI` (Dow), `^IXIC` (Nasdaq), `^VIX` |
| Sector ETFs | `XLK`, `XLF`, `XLE`, `XLV`, `XLI`, `XLP`, `XLY`, `XLU`, `XLRE`, `XLB`, `XLC` |
| Crypto | `BTC-USD`, `ETH-USD`, `SOL-USD`, `XRP-USD`, `ADA-USD`, `DOGE-USD`, `BNB-USD`, `AVAX-USD` |
| Stocks | `AAPL`, `MSFT`, `TSLA`, etc. |

## Health checks

- **Dashboard:** `http://127.0.0.1:5000/health` — checks Ollama (and whether the target model is pulled), SearXNG (and JSON output), the local market API, and Kalshi's public API.
- **Market API:** `http://localhost:8000/health` — confirms yfinance can reach Yahoo Finance.

## Configuration

Set at the top of `app.py`:

| Setting | Default | Meaning |
|---|---|---|
| `SEARXNG_URL` | `http://localhost:8080` | Your SearXNG instance |
| `OLLAMA_URL` | `http://localhost:11434` | Your Ollama instance |
| `LOCAL_API_URL` | `http://localhost:8000` | The yfinance FastAPI server |
| `KALSHI_API_URL` | `https://api.elections.kalshi.com/trade-api/v2` | Kalshi's public API |
| `MODEL` | `gemma3:4b` | The local LLM used for narration |
| `API_CACHE_TTL` | `1800` | How long price/market data is cached (seconds) |
| `CACHE_TTL_SECONDS` | `900` | How long full section output is cached (seconds) |

## File structure

```
market_pulse/
├── app.py              # Flask dashboard, pipeline, search, LLM narration
├── market_api.py       # FastAPI server wrapping yfinance
├── templates/
│   └── index.html      # Tabs and panels
├── static/
│   ├── style.css       # Dark mode styling
│   └── app.js          # Tab switching, generation
├── .cache/              # Runtime cache for section output (auto-created)
├── requirements.txt
└── README.md
```

## Extending

- **Add a ticker:** add it to `TAB_API_TICKERS` in `app.py` and to the relevant section's `api_keys` list.
- **Add an API endpoint:** edit `market_api.py` — yfinance supports historical data, additional sector ETFs, and more.
- **Try a different LLM:** change `MODEL` in `app.py`. For richer Kalshi reasoning, `qwen3:4b` is worth trying.
