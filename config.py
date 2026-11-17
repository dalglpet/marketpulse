"""
Market Pulse configuration.

Every setting can be overridden with an environment variable, so nothing
needs to be edited in code to point the app at a different Ollama, SearXNG,
or model:

    MARKET_PULSE_MODEL=qwen3.5:9b python app.py
"""

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
CACHE_DIR = BASE_DIR / ".cache"
# Unlike the cache, this folder holds things worth keeping: the daily journal.
DATA_DIR = BASE_DIR / "data"


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default).strip() or default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except (TypeError, ValueError):
        return default


# ---- Where the app listens (local only by design) ----
HOST = "127.0.0.1"
PORT = _env_int("MARKET_PULSE_PORT", 5000)

# ---- Local services ----
SEARXNG_URL = _env("SEARXNG_URL", "http://127.0.0.1:8080").rstrip("/")
OLLAMA_URL = _env("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
KALSHI_API_URL = "https://api.elections.kalshi.com/trade-api/v2"

# ---- LLM ----
# The model used for narration. If it is not pulled, the app falls back to the
# first installed model in MODEL_FALLBACKS (best first) so it still works.
MODEL = _env("MARKET_PULSE_MODEL", "qwen3.5:9b")
MODEL_FALLBACKS = [
    "qwen3.5:9b",
    "gemma3:12b",
    "qwen3:8b",
    "qwen2.5:7b",
    "gemma3:4b",
    "gemma3:1b",
]
LLM_TEMPERATURE = 0.4
LLM_NUM_CTX = 8192          # prompt + answer budget, in tokens
LLM_KEEP_ALIVE = "20m"      # keep the model loaded between sections
# Ollama answers one request at a time by default, so sections are written
# strictly in order. That also lets the page stream one card at a time, top
# to bottom. Raise this only if you start Ollama with OLLAMA_NUM_PARALLEL>1.
LLM_CONCURRENCY = 1
OLLAMA_CONNECT_TIMEOUT = 5
OLLAMA_READ_TIMEOUT = 240   # max silence between streamed tokens

# ---- Timeouts ----
SEARXNG_TIMEOUT = 12
API_TIMEOUT = 15
ARTICLE_FETCH_TIMEOUT = 6
ARTICLE_MAX_BYTES = 1_500_000

# ---- Caching (seconds) ----
QUOTE_TTL = 120             # live prices
HISTORY_TTL_INTRADAY = 120  # 1D / 1W charts
HISTORY_TTL_LONG = 900      # 1M and longer charts
KALSHI_TTL = 900
NEWS_TTL = 600
BRIEFING_TTL = 900          # a generated briefing is "fresh" for 15 minutes
EXPLAIN_TTL = 900

# ---- Memory ----
JOURNAL_KEEP_DAYS = 45      # entries kept per tab in data/journal.json
JOURNAL_RECALL_DAYS = 4     # earlier days shown to the model for comparison

# ---- Developer switches ----
# Auto-reload on code changes. The interactive Werkzeug debugger is never
# enabled: it allows arbitrary code execution from the browser.
DEV_RELOAD = os.environ.get("MARKET_PULSE_DEV") == "1"
