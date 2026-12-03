# Market Pulse

Built by Peter Dalgleish, Oregon State University Computer Science, Class of 2028, cybersecurity focus.

A locally-run, dark-mode dashboard that explains today's stock market, cryptocurrency, and Kalshi prediction markets in plain English, built for someone new to investing.

Everything runs on your own machine: no API keys, no accounts, no paid tiers. A local AI model writes the explanations, and every number it writes is checked against verified market data before you see it.

<!-- Add a screenshot at docs/screenshot.png, then uncomment the line below. -->
<!-- ![Market Pulse dashboard](docs/screenshot.png) -->

## Why it matters for cybersecurity

Market Pulse is a security project as much as a finance project. The local model has no tools, news text is treated as fenced and untrusted data, and an independent fact checker verifies every number and direction in what the model writes. The app also defends its local port with a host allow list, same origin checks, a strict Content Security Policy, safe article fetching that blocks server side request forgery, and input validation and rate limits on every endpoint. See Security below for the full list.

## What you get

**Live data boards** (instant, no AI involved)

- Index tiles with sparklines for the S&P 500, Dow, Nasdaq and Russell 2000
- A sector heatmap (or bar view) you can switch between 1 day, 1 week, 1 month and year to date
- An investor-mood gauge driven by the VIX, and a Crypto Fear & Greed gauge
- A macro strip: 10-year Treasury yield, US dollar, crude oil, gold
- An editable watchlist with ticker search (saved in your browser)
- A scrolling ticker tape, and a "heartbeat" line that speeds up as the VIX rises
- A Kalshi explorer: filter by theme, search, sort, see every question's outcomes as probability bars, plus an interactive "how to read odds" slider

**Click anything with a number on it** to open a detail panel with an interactive chart (1D to 5Y, hover or use the arrow keys to read values), key stats, a plain-English description of what the asset is, and an **Explain this move** button that has the AI research and explain that one ticker.

**The briefing** (written by your local model)

Each tab has a briefing made of cards that are written one at a time while you watch. Every card has a headline, a summary, key points that each explain *why it matters*, a "bottom line", the data it is based on, and links to the news articles that were read. Finance terms are underlined; hover or tap for a hand-written definition.

| Tab | Sections |
|---|---|
| Stock Market | Market Snapshot, What Moved the Market, Sector Pulse, Investor Mood, What to Watch Next |
| Cryptocurrency | Crypto Snapshot, Market Mood, What's Trending |
| Kalshi | What's Hot Right Now, What People Are Betting On, Notable Movers |

Pick how much detail you want (Quick, Standard, or Deep dive), and use the **Ask** box to ask follow-up questions about what is on screen.

**It remembers earlier days.** A briefing can say that the S&P 500 has fallen three sessions in a row, that a gain made up only part of Thursday's drop, that a sector closed at its highest level since July, or that a Kalshi question stood at 45% on Friday. None of that is left to the model: runs and records are counted in Python from a year of prices, and a small daily journal keeps what prices cannot give back.

## How it works

```
Yahoo Finance ──┐
Kalshi API ─────┼─> facts.py ──┐
Fear & Greed ───┤              ├─> local model (Ollama) ─> factcheck.py ─> your browser
journal.py ─────┘              │                                │
SearXNG news ──> news.py ──────┘                                └─> journal.py (saved for tomorrow)
```

1. **Verified data first.** Prices and history come from Yahoo Finance (via `yfinance`), prediction markets from Kalshi's public API. One batched request covers every symbol on a tab in about a second.
2. **Facts are pre-digested in Python.** Small models are bad at arithmetic and at judging whether a move is big. So `facts.py` computes everything a good summary needs (how many sectors rose, defensive versus growth averages, distance from the 52-week high, whether 0.4% is a small or large move) and hands it to the model as ready-made sentences.
3. **Runs, records and earlier days are computed, not remembered.** From the year of daily prices it already downloads, `market_data.py` works out how many sessions in a row each asset has risen or fallen, whether today was its biggest one-day move in a month or more, and whether it closed at its highest or lowest level since a given date. The last four sessions are recomputed from the same history every time, so they are correct even for days the app was not opened.
4. **News adds the "why".** `news.py` searches your SearXNG instance, filters out promotional junk, and reads the lead text of the best few articles. Each card also sees about ten more headlines, titles only, from wider searches and other outlets, so it knows what else is in the news without the cost of reading it all.
5. **The model writes structured output.** It must return JSON with fixed fields (headline, summary, points, takeaway), so there is no free-form formatting to clean up.
6. **Everything is fact-checked.** `factcheck.py` removes any sentence containing a number that is not in the verified data or the news it was given, any sentence that says something rose when it fell, and anything that reads like investment advice. It also removes a figure from an earlier day unless the sentence names that day, a date the model was not given, and any streak or record ("fifth straight gain", "biggest drop since March") that the data does not state. Numbers the model spells out in words are turned back into digits and checked like the rest. If a draft fails entirely, a summary written directly from the data is shown instead, clearly labeled.
7. **The day is written to the journal.** After a briefing, `journal.py` saves that day's verified numbers, the Kalshi odds, and the headlines that passed the fact-check to `data/journal.json`. Later briefings read the last few days back: the headlines show which stories are still running, and the saved odds show how a Kalshi question has moved over several days (Kalshi itself only reports the last 24 hours). Raw news text and the model's longer prose are never stored, so a mistake or a planted instruction cannot repeat itself day after day.

## Prerequisites

- Python 3.10+
- [Ollama](https://ollama.com) running at `http://127.0.0.1:11434` with at least one chat model pulled
- [SearXNG](https://github.com/searxng/searxng) running at `http://127.0.0.1:8080` with JSON output enabled (optional but recommended: without it, summaries are written from price data alone)

### Choosing a model

Set the model with the `MARKET_PULSE_MODEL` environment variable, the `MODEL` line in `config.py`, or the picker in the page's status menu (top right). If the configured model is not installed, the app automatically uses the best installed one.

Larger models follow the instructions noticeably better. On an M2 Pro with 16 GB:

| Model | Speed | Notes |
|---|---|---|
| `qwen3.5:9b` | about 25 tokens/s | Clean, specific explanations. The default. |
| `gemma3:4b` | about 50 tokens/s | Faster, but more sentences get removed by the fact-checker. Used automatically if `qwen3.5:9b` is not installed. |

### Enable SearXNG JSON output

In your SearXNG `settings.yml`:

```yaml
search:
  formats:
    - html
    - json
```

Restart the container, then check `http://127.0.0.1:8080/search?q=test&format=json`.

## Setup

```bash
git clone https://github.com/dalglpet/marketpulse.git
cd marketpulse
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

## Running

One command (the separate market-data server is no longer needed):

```bash
source venv/bin/activate
python app.py
```

Then open **http://127.0.0.1:5000**.

The status chip in the top right shows whether Ollama, SearXNG, Yahoo Finance and Kalshi are reachable. From a terminal: `curl http://127.0.0.1:5000/health`.

### Keyboard shortcuts

| Key | Action |
|---|---|
| `1` `2` `3` | Switch tabs |
| `G` | Generate the briefing for this tab |
| `R` | Rewrite the briefing from scratch |
| `/` | Jump to the Ask box |
| `Esc` | Close a chart or pop-up |
| `←` `→` | Read values along an open chart |
| `?` | Show this list |

## Configuration

Everything lives in `config.py`, and each setting can be overridden with an environment variable of the same name where noted.

| Setting | Default | Meaning |
|---|---|---|
| `MARKET_PULSE_MODEL` (env) / `MODEL` | `qwen3.5:9b` | The Ollama model that writes the briefings |
| `OLLAMA_URL` (env) | `http://127.0.0.1:11434` | Your Ollama instance |
| `SEARXNG_URL` (env) | `http://127.0.0.1:8080` | Your SearXNG instance |
| `MARKET_PULSE_PORT` (env) | `5000` | Port the dashboard listens on |
| `MARKET_PULSE_DEV=1` (env) | off | Auto-reload when code changes |
| `QUOTE_TTL` | `120` | Seconds live prices are cached |
| `BRIEFING_TTL` | `900` | Seconds a briefing counts as fresh |
| `KALSHI_TTL` | `900` | Seconds Kalshi data is cached |
| `LLM_NUM_CTX` | `8192` | Context window requested from Ollama |
| `JOURNAL_RECALL_DAYS` | `4` | Earlier days shown to the model for comparison |
| `JOURNAL_KEEP_DAYS` | `45` | Days of entries kept in `data/journal.json` |

Tip: if `OLLAMA_KEEP_ALIVE=0` is set in your shell, Ollama unloads the model after every request. Market Pulse asks Ollama to keep the model loaded for 20 minutes regardless, so a briefing does not reload the model for each card.

## Security

The app only listens on `127.0.0.1`, but "local" is not automatically "safe": any website open in your browser can try to send requests to a local port. Market Pulse defends against that.

- **No debugger.** Flask's interactive debugger (which allows running code from the browser) is never enabled.
- **Host allow-list.** Requests whose `Host` header is not `127.0.0.1` / `localhost` on the app's port are rejected, which blocks DNS-rebinding attacks.
- **No cross-site requests.** Anything that changes state or starts work requires a custom header and a same-origin check, so another site cannot make your machine run the AI model or searches.
- **Strict Content-Security-Policy.** Only this app's own scripts run; no inline scripts, no third-party scripts, no framing.
- **Nothing untrusted is rendered as HTML.** Model output, news headlines and Kalshi titles are inserted as plain text. Links are limited to `http(s)`.
- **Safe article fetching.** The news reader refuses `localhost`, private and link-local addresses, odd ports and non-HTTP schemes, re-checks every redirect, and caps download size and time. This blocks server-side request forgery.
- **Prompt-injection resistance.** News text is passed to the model as fenced, untrusted data; the model has no tools; and the fact-checker independently verifies numbers and directions in whatever it writes.
- **Input validation and rate limits** on every endpoint, small request-size limits, and generic error messages (details stay in the server log).

Fonts are loaded from Google Fonts; that is the only third-party request the page itself makes.

## File structure

```
marketpulse/
├── app.py            # Flask routes (start here)
├── config.py         # Settings
├── market_data.py    # Yahoo Finance: quotes, history, symbol search, market hours
├── kalshi.py         # Kalshi public API: events, outcomes, movers, themes
├── news.py           # SearXNG search and safe article fetching
├── facts.py          # Turns raw data into pre-digested facts for the model
├── llm.py            # Ollama client (structured output, streaming)
├── briefing.py       # Section definitions, prompts, generation, Ask, Explain
├── factcheck.py      # Removes unsupported sentences from model output
├── journal.py        # The daily journal: memory of earlier days
├── glossary.py       # Hand-written beginner definitions
├── security.py       # Request guards and security headers
├── market_api.py     # Optional standalone JSON API for the same market data
├── templates/
│   └── index.html
├── static/
│   ├── style.css
│   └── js/
│       ├── main.js      # Entry point: tabs, polling, status, shortcuts
│       ├── board.js     # Live data boards and the Kalshi explorer
│       ├── briefing.js  # Streaming briefing cards and the Ask box
│       ├── drawer.js    # Chart detail panel and "Explain this move"
│       ├── charts.js    # Sparkline, line chart, gauge (plain SVG)
│       ├── ui.js        # Tooltips, toasts, glossary highlighting
│       ├── api.js       # Fetch helpers
│       └── dom.js       # DOM and formatting helpers
├── .cache/              # Runtime cache (auto-created, not committed)
├── data/journal.json    # The daily journal (auto-created, not committed)
├── requirements.txt
└── README.md
```

## Extending

- **Track another asset:** add it to `ASSETS` and a group in `market_data.py`. It appears on the board and in the facts automatically.
- **Add a briefing section:** add an entry to `SECTIONS` in `briefing.py` with its search queries, the facts it should see, and what to write.
- **Add a glossary term:** add it to `glossary.py`; it will be underlined wherever it appears.
- **Use the data elsewhere:** `uvicorn market_api:app --port 8000` serves the same verified quotes and history as a small JSON API.

## Data notes

- Yahoo Finance stock prices are delayed about 15 minutes. Crypto changes are measured over a rolling 24 hours.
- Kalshi prices are shown as implied chances: a contract at 62 cents means traders put the chance at about 62%.
- Earlier-day comparisons for Kalshi, and the "story is still running" links between days, only appear once the app has written a briefing on a previous day. Price runs and records work from the first run.
- The journal is a plain JSON file. Delete `data/journal.json` to make the app forget; nothing else depends on it.
- Summaries are educational and are not investment advice.
