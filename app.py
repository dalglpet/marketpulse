"""
Market Pulse: Educational stock / crypto / Kalshi market summarizer.

Data sources:
  - Local yfinance API (market_api.py) for verified prices.
  - SearXNG for narrative context (news, sentiment, sectors).
  - Ollama (gemma3:4b) for educational summaries.

For API-backed sections (Market Snapshot, Crypto Snapshot, Investor Mood):
  1. Fetch verified numbers from the local yfinance API.
  2. Run SearXNG searches for narrative context.
  3. Single LLM call: narrate using verified data + search context.

For search-only sections (drivers, sectors, Kalshi):
  1. Run SearXNG searches.
  2. Stage 1 LLM: extract structured facts (JSON mode).
  3. Grounding validation: null-out numbers not found in source text.
  4. Stage 2 LLM: narrate using validated facts + search context.
"""

import html as html_lib
import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import markdown
import requests
import trafilatura
from flask import Flask, jsonify, render_template, request

# =========================================================
# Configuration
# =========================================================
SEARXNG_URL = "http://localhost:8080"
OLLAMA_URL = "http://localhost:11434"
LOCAL_API_URL = "http://localhost:8000"
KALSHI_API_URL = "https://api.elections.kalshi.com/trade-api/v2"
MODEL = "gemma3:4b"

EXTRACTION_TEMPERATURE = 0.2
NARRATION_TEMPERATURE = 0.5

OLLAMA_TIMEOUT = 120
SEARXNG_TIMEOUT = 15
API_TIMEOUT = 15
ARTICLE_FETCH_TIMEOUT = 5

CACHE_DIR = Path(".cache")
CACHE_TTL_SECONDS = 900       # 15 min for full section output
API_CACHE_TTL = 1800           # 30 min for price data

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
log = logging.getLogger(__name__)

# =========================================================
# Yahoo Finance ticker maps (per tab)
# =========================================================
STOCK_SECTOR_ETFS = {
    "tech":           "XLK",
    "financials":     "XLF",
    "energy":         "XLE",
    "healthcare":     "XLV",
    "industrials":    "XLI",
    "staples":        "XLP",
    "discretionary":  "XLY",
    "utilities":      "XLU",
    "real_estate":    "XLRE",
    "materials":      "XLB",
    "communications": "XLC",
}

TAB_API_TICKERS = {
    "stocks": {
        "sp500":  "^GSPC",
        "dow":    "^DJI",
        "nasdaq": "^IXIC",
        "vix":    "^VIX",
        **STOCK_SECTOR_ETFS,
    },
    "crypto": {
        "btc":  "BTC-USD",
        "eth":  "ETH-USD",
        "sol":  "SOL-USD",
        "xrp":  "XRP-USD",
        "ada":  "ADA-USD",
        "doge": "DOGE-USD",
        "bnb":  "BNB-USD",
        "avax": "AVAX-USD",
    },
    "kalshi": {},
}

TICKER_LABELS = {
    "sp500":  "S&P 500",
    "dow":    "Dow Jones Industrial Average",
    "nasdaq": "Nasdaq Composite",
    "vix":    "VIX (CBOE Volatility Index)",
    "tech":           "Technology (XLK)",
    "financials":     "Financials (XLF)",
    "energy":         "Energy (XLE)",
    "healthcare":     "Health Care (XLV)",
    "industrials":    "Industrials (XLI)",
    "staples":        "Consumer Staples (XLP)",
    "discretionary":  "Consumer Discretionary (XLY)",
    "utilities":      "Utilities (XLU)",
    "real_estate":    "Real Estate (XLRE)",
    "materials":      "Materials (XLB)",
    "communications": "Communication Services (XLC)",
    "btc":  "Bitcoin (BTC)",
    "eth":  "Ethereum (ETH)",
    "sol":  "Solana (SOL)",
    "xrp":  "XRP",
    "ada":  "Cardano (ADA)",
    "doge": "Dogecoin (DOGE)",
    "bnb":  "BNB",
    "avax": "Avalanche (AVAX)",
}

STOCK_INDEX_CONTEXT_KEYS = ["sp500", "dow", "nasdaq", "vix"]
STOCK_SECTOR_API_KEYS = list(STOCK_SECTOR_ETFS.keys())
CRYPTO_CONTEXT_KEYS = ["btc", "eth"]
CRYPTO_ALTCOIN_KEYS = ["sol", "xrp", "ada", "doge", "bnb", "avax"]

WATCHLIST_TABS = {"stocks", "crypto"}

WATCHLIST_TICKERS = {
    "stocks": {
        "aapl": "AAPL",
        "nvda": "NVDA",
        "msft": "MSFT",
        "googl": "GOOGL",
        "amzn": "AMZN",
    },
    "crypto": {
        "btc": "BTC-USD",
        "eth": "ETH-USD",
        "sol": "SOL-USD",
        "xrp": "XRP-USD",
        "bnb": "BNB-USD",
    },
}

WATCHLIST_LABELS = {
    "aapl": "Apple",
    "nvda": "NVIDIA",
    "msft": "Microsoft",
    "googl": "Alphabet",
    "amzn": "Amazon",
    "btc": "Bitcoin",
    "eth": "Ethereum",
    "sol": "Solana",
    "xrp": "XRP",
    "bnb": "BNB",
}

COMPACT_API_SECTIONS = {
    "sectors", "trends", "sentiment", "themes", "overview", "movers",
}
CARD_RENDERED_SECTIONS = {
    "snapshot", "sectors", "trends", "sentiment",
    "overview", "themes", "movers",
}
# Sections where the UI already shows figures — prose must stay qualitative.
QUALITATIVE_CARD_SECTIONS = {"sectors", "sentiment", "trends"}
# Sections that should not ask the LLM to print a date (cards/banners add it).
NO_LLM_DATE_SECTIONS = CARD_RENDERED_SECTIONS | {"drivers", "mood"}
# Sections without price cards that still have a verified-data anchor (index
# change % / BTC-ETH direction) to check unredacted search-sourced numbers against.
PRICE_GUARDED_SECTIONS = CARD_RENDERED_SECTIONS | {"drivers", "mood"}

SECTION_WORD_LIMITS = {
    "snapshot": 100,
    "sentiment": 55,
    "sectors": 70,
    "trends": 70,
    "drivers": 120,
    "mood": 100,
    "overview": 90,
    "themes": 80,
    "movers": 80,
}

# LLM-invented section titles to strip from narrative output.
_FAKE_SECTION_HEADINGS: dict[str, list[str]] = {
    "drivers": [r"Market Overview"],
    "mood": [r"Crypto Overview", r"Market Overview", r"Market Mood Overview"],
    "snapshot": [r"Market Overview", r"Crypto Overview", r"Market Snapshot Overview"],
    "overview": [r"Kalshi Overview", r"Market Overview", r"What.?s Hot"],
    "themes": [r"Theme Overview", r"Category Overview"],
    "movers": [r"Mover Overview", r"Notable Movers Overview"],
    "trends": [r"Altcoin Overview", r"Trending Overview", r"What.?s Trending"],
    "sectors": [r"Sector Overview", r"Sector Performance Overview"],
}

KALSHI_DATA_LABELS = {
    "top_markets": "Top Kalshi Markets by 24h Volume",
    "categories":  "Kalshi Markets by Category",
    "movers":      "Kalshi Notable Price Movers",
}

# =========================================================
# Tab and section definitions
# =========================================================
TABS = {
    "stocks": {
        "label": "Stock Market",
        "sections": [
            {
                "id": "snapshot",
                "title": "Market Snapshot",
                "api_keys": ["sp500", "dow", "nasdaq"],
                "queries": [
                    "S&P 500 stock market today news summary",
                    "Dow Jones Nasdaq market performance today",
                ],
                "narration_focus": (
                    "Report how the three major US stock indices performed today. "
                    "Use the VERIFIED DATA numbers once each."
                ),
                "format_rules": (
                    "Under 100 words. Two or three sentences linking today's "
                    "index moves to news themes. Cite verified change % as "
                    "'down 2.6%' or use words like 'sharply lower' — never "
                    "'points', bare 'percent', or empty placeholders. No date "
                    "line, no section title, no price list."
                ),
            },
            {
                "id": "drivers",
                "title": "What Moved the Market Today",
                "api_keys": [],
                "use_tab_api_context": STOCK_INDEX_CONTEXT_KEYS,
                "qualitative_only": True,
                "queries": [
                    "stock market news today why moving reasons",
                    "what is driving stock market today economic data",
                    "stock market movers today Federal Reserve earnings",
                ],
                "narration_focus": (
                    "Explain the main reasons stocks moved today (news, economic "
                    "data, central bank actions, earnings). For each driver, "
                    "explain WHY it matters to stock prices in beginner terms. "
                    "Stay consistent with the verified index direction in context."
                ),
                "format_rules": (
                    "Under 120 words. Structure: (1) optional one-sentence "
                    "index summary with verified % only, (2) blank line, "
                    "(3) **Key drivers**, (4) 3-4 dash bullets '- **Label:** text'. "
                    "No # headings. No 'Market Overview' title. No date line."
                ),
            },
            {
                "id": "sectors",
                "title": "Sector Pulse",
                "api_keys": STOCK_SECTOR_API_KEYS,
                "queries": [
                    "stock market sector news today technology energy",
                    "why sectors moving today stock market",
                ],
                "narration_focus": (
                    "Describe the overall sector pattern in plain English for "
                    "a beginner. Name which areas led or lagged using words "
                    "only (e.g. technology weak, defensives steadier)."
                ),
                "format_rules": (
                    "Under 70 words. One or two sentences on sector rotation. "
                    "Qualitative only — no percentages, tickers, or ETF lists. "
                    "No date line, no section title, no extra headings."
                ),
            },
            {
                "id": "sentiment",
                "title": "Investor Mood",
                "api_keys": ["vix"],
                "queries": [
                    "stock market volatility sentiment today plain english",
                    "why is stock market volatile today",
                ],
                "narration_focus": (
                    "Explain in plain English what today's volatility level "
                    "means for everyday investors (bigger swings, more "
                    "uncertainty, calmer conditions, etc.)."
                ),
                "format_rules": (
                    "Under 55 words. One or two sentences only. No mood label, "
                    "no VIX numbers, no date, no Fear & Greed, no meta-commentary."
                ),
            },
        ],
    },
    "crypto": {
        "label": "Cryptocurrency",
        "sections": [
            {
                "id": "snapshot",
                "title": "Crypto Snapshot",
                "api_keys": ["btc", "eth"],
                "queries": [
                    "cryptocurrency market cap today total",
                    "crypto market news today summary",
                ],
                "narration_focus": (
                    "Quick crypto prices for a beginner. Use verified BTC and "
                    "ETH data once each."
                ),
                "format_rules": (
                    "Under 100 words. Two or three sentences tying BTC/ETH "
                    "moves to news themes. Cite verified change % as "
                    "'BTC up 3.7%' or use words like 'sharply higher' — never "
                    "bare 'percent' or empty placeholders. No date line, "
                    "no # headings, no price list."
                ),
            },
            {
                "id": "mood",
                "title": "Market Mood",
                "api_keys": [],
                "use_tab_api_context": CRYPTO_CONTEXT_KEYS,
                "qualitative_only": True,
                "queries": [
                    "cryptocurrency market sentiment today",
                    "bitcoin ethereum market mood today analysis",
                    "crypto market news today summary",
                ],
                "narration_focus": (
                    "Describe crypto mood today using verified BTC/ETH direction "
                    "as anchor. No numbers from search."
                ),
                "format_rules": (
                    "Under 100 words. Structure: (1) bold mood label "
                    "(Risk-on, Mixed, or Risk-off), (2) one sentence on "
                    "BTC/ETH direction, (3) **Key themes**, (4) 3 dash "
                    "bullets '- **Label:** text'. No # headings. No date line."
                ),
            },
            {
                "id": "trends",
                "title": "What's Trending",
                "api_keys": CRYPTO_ALTCOIN_KEYS,
                "queries": [
                    "altcoin news today solana xrp cardano",
                    "crypto market news today major events",
                ],
                "narration_focus": (
                    "Describe altcoin rotation in plain English. Cards above "
                    "show movers — explain the pattern qualitatively."
                ),
                "format_rules": (
                    "Under 70 words. One or two sentences on rotation pattern. "
                    "Qualitative only — no tickers, percentages, or price lists. "
                    "No # headings, no section title, no date line."
                ),
            },
        ],
    },
    "kalshi": {
        "label": "Kalshi Prediction Markets",
        "sections": [
            {
                "id": "overview",
                "title": "What's Hot Right Now",
                "api_keys": ["top_markets"],
                "api_only": True,
                "queries": [],
                "narration_focus": (
                    "Summarize what people are betting on today in everyday "
                    "language. Each card is a yes/no question; the price is "
                    "roughly the percent chance traders assign to yes."
                ),
                "format_rules": (
                    "Under 90 words. Two or three plain-English sentences on "
                    "what's trending. Say 'about X% chance' not 'Yes price' or "
                    "'¢'. Only verified markets. No # headings, no date line, "
                    "no stocks or crypto."
                ),
            },
            {
                "id": "themes",
                "title": "What People Are Betting On",
                "api_keys": ["categories"],
                "api_only": True,
                "queries": [],
                "narration_focus": (
                    "Describe which themes (politics, sports, economics, etc.) "
                    "have the most action, in plain English."
                ),
                "format_rules": (
                    "Under 80 words. One or two sentences on busiest themes. "
                    "Plain English odds only. No # headings, no date line."
                ),
            },
            {
                "id": "movers",
                "title": "Notable Movers",
                "api_keys": ["movers"],
                "api_only": True,
                "queries": [],
                "narration_focus": (
                    "Explain which contracts saw the biggest odds shifts, in "
                    "plain English (e.g. 'traders became much more confident "
                    "this will happen')."
                ),
                "format_rules": (
                    "Under 80 words. One or two sentences on notable odds "
                    "shifts in everyday terms. No # headings, no date line."
                ),
            },
        ],
    },
}


# =========================================================
# Local yfinance API client
# =========================================================
def _api_cache_path(ticker: str) -> Path:
    safe = re.sub(r"[^a-zA-Z0-9]", "_", ticker)
    return CACHE_DIR / f"api_{safe}.json"


def _api_cache_read(ticker: str):
    p = _api_cache_path(ticker)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text())
        if time.time() - data.get("_cached_at", 0) > API_CACHE_TTL:
            return None
        return data
    except Exception:
        return None


def _api_cache_write(ticker: str, data: dict):
    CACHE_DIR.mkdir(exist_ok=True)
    data["_cached_at"] = time.time()
    _api_cache_path(ticker).write_text(json.dumps(data))


def fetch_tab_api_data(tab: str) -> dict[str, dict]:
    """Fetch market data from the local yfinance API for a given tab.

    Returns {"sp500": {price data}, "dow": {price data}, ...}.
    Uses a 30-minute cache to avoid hammering Yahoo.
    """
    ticker_map = TAB_API_TICKERS.get(tab, {})
    if not ticker_map:
        return {}

    result = {}
    uncached_keys = []

    for key, ticker in ticker_map.items():
        cached = _api_cache_read(ticker)
        if cached:
            result[key] = cached
            log.info(f"API cache hit: {key} ({ticker})")
        else:
            uncached_keys.append(key)

    if not uncached_keys:
        return result

    # Bulk fetch uncached tickers
    uncached_tickers = [ticker_map[k] for k in uncached_keys]
    tickers_param = ",".join(uncached_tickers)
    log.info(f"Fetching from local API: {uncached_tickers}")

    try:
        resp = requests.get(
            f"{LOCAL_API_URL}/quotes",
            params={"tickers": tickers_param},
            timeout=API_TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json()

        for key in uncached_keys:
            ticker = ticker_map[key].upper()
            if ticker in data and "error" not in data[ticker]:
                item = data[ticker]
                _api_cache_write(ticker_map[key], item)
                result[key] = item
            else:
                err = data.get(ticker, {}).get("error", "unknown")
                log.warning(f"API returned error for {ticker}: {err}")

    except requests.ConnectionError:
        log.error(
            "Could not connect to the local market API at "
            f"{LOCAL_API_URL}. Is market_api.py running?"
        )
    except Exception as e:
        log.warning(f"Local API fetch failed: {e}")

    return result


def _kalshi_cache_path() -> Path:
    return CACHE_DIR / "kalshi_data.json"


def _kalshi_cache_read() -> dict | None:
    p = _kalshi_cache_path()
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text())
        if time.time() - data.get("_cached_at", 0) > API_CACHE_TTL:
            return None
        return {k: v for k, v in data.items() if not k.startswith("_")}
    except Exception:
        return None


def _kalshi_cache_write(data: dict):
    CACHE_DIR.mkdir(exist_ok=True)
    payload = {**data, "_cached_at": time.time()}
    _kalshi_cache_path().write_text(json.dumps(payload))


def _kalshi_float(val, default=0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _is_kalshi_combo_market(market: dict) -> bool:
    ticker = market.get("ticker") or ""
    return bool(market.get("mve_collection_ticker")) or ticker.startswith("KXMV")


def _collect_kalshi_markets() -> list[dict]:
    """Pull open Kalshi markets from the public events API."""
    events = []
    cursor = None
    for _ in range(5):
        params = {"status": "open", "limit": 100, "with_nested_markets": True}
        if cursor:
            params["cursor"] = cursor
        resp = requests.get(
            f"{KALSHI_API_URL}/events", params=params, timeout=API_TIMEOUT,
        )
        resp.raise_for_status()
        payload = resp.json()
        events.extend(payload.get("events", []))
        cursor = payload.get("cursor")
        if not cursor:
            break

    markets = []
    for event in events:
        category = event.get("category") or "Other"
        for market in event.get("markets") or []:
            if _is_kalshi_combo_market(market):
                continue
            last = _kalshi_float(market.get("last_price_dollars"))
            prev = _kalshi_float(market.get("previous_price_dollars"))
            vol24 = _kalshi_float(market.get("volume_24h_fp"))
            if last <= 0 and vol24 <= 0:
                continue
            title = (market.get("title") or event.get("title") or "").strip()
            if not title:
                continue
            markets.append({
                "title": title,
                "category": category,
                "yes_price_cents": round(last * 100, 1),
                "prev_yes_price_cents": round(prev * 100, 1),
                "change_cents": round((last - prev) * 100, 1),
                "volume_24h": round(vol24, 2),
            })
    return markets


def _diverse_top_markets(markets: list[dict], limit: int = 5) -> list[dict]:
    """Pick high-volume markets with at most one per category for variety."""
    best_by_category: dict[str, dict] = {}
    for market in sorted(markets, key=lambda m: m["volume_24h"], reverse=True):
        category = market["category"]
        if category not in best_by_category:
            best_by_category[category] = market
    return sorted(
        best_by_category.values(),
        key=lambda m: m["volume_24h"],
        reverse=True,
    )[:limit]


def fetch_kalshi_data(*, force: bool = False) -> dict[str, dict]:
    """Fetch verified Kalshi market data for all Kalshi tab sections."""
    if not force:
        cached = _kalshi_cache_read()
        if cached:
            log.info("Kalshi cache hit")
            return cached

    log.info("Fetching from Kalshi API")
    try:
        markets = _collect_kalshi_markets()
        if not markets:
            log.warning("Kalshi API returned no usable markets")
            return {}

        top_markets = _diverse_top_markets(markets, limit=5)
        movers = sorted(
            [m for m in markets if m["prev_yes_price_cents"] > 0],
            key=lambda m: abs(m["change_cents"]),
            reverse=True,
        )[:8]

        by_category: dict[str, list[dict]] = {}
        for market in sorted(markets, key=lambda m: m["volume_24h"], reverse=True):
            bucket = by_category.setdefault(market["category"], [])
            if len(bucket) < 3:
                bucket.append(market)

        categories = [
            {"category": cat, "markets": items}
            for cat, items in sorted(
                by_category.items(),
                key=lambda item: sum(m["volume_24h"] for m in item[1]),
                reverse=True,
            )[:8]
        ]

        result = {
            "top_markets": {
                "_source": "kalshi",
                "_kind": "top_markets",
                "items": top_markets,
            },
            "movers": {
                "_source": "kalshi",
                "_kind": "movers",
                "items": movers,
            },
            "categories": {
                "_source": "kalshi",
                "_kind": "categories",
                "items": categories,
            },
        }
        _kalshi_cache_write(result)
        log.info(
            f"Kalshi: {len(markets)} markets, top_vol={top_markets[0]['title'][:50]}"
        )
        return result
    except Exception as e:
        log.warning(f"Kalshi fetch failed: {e}")
        return {}


def fetch_watchlist(tab: str) -> list[dict]:
    """Fetch top watchlist quotes for the stocks or crypto sidebar."""
    ticker_map = WATCHLIST_TICKERS.get(tab, {})
    if not ticker_map:
        return []

    tickers_param = ",".join(ticker_map.values())
    items = []

    try:
        resp = requests.get(
            f"{LOCAL_API_URL}/quotes",
            params={"tickers": tickers_param},
            timeout=API_TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json()

        for key, ticker in ticker_map.items():
            quote = data.get(ticker.upper(), {})
            if "error" in quote:
                continue
            change_pct = quote.get("change_pct")
            if change_pct is None:
                continue
            items.append({
                "key": key,
                "label": WATCHLIST_LABELS.get(key, key),
                "symbol": ticker.upper(),
                "price": quote.get("price"),
                "change_pct": change_pct,
                "direction": (
                    "up" if change_pct > 0
                    else "down" if change_pct < 0
                    else "flat"
                ),
            })
    except Exception as e:
        log.warning(f"Watchlist fetch failed for {tab}: {e}")

    return items


def _kalshi_plain_read(cents: float) -> str:
    """Short plain-English gloss for a yes-contract price in cents."""
    pct = round(cents)
    if pct <= 5:
        tone = "very unlikely"
    elif pct <= 20:
        tone = "unlikely"
    elif pct <= 40:
        tone = "somewhat unlikely"
    elif pct <= 60:
        tone = "roughly a toss-up"
    elif pct <= 80:
        tone = "somewhat likely"
    elif pct <= 95:
        tone = "likely"
    else:
        tone = "very likely"
    return f"{tone} (about {pct}% chance)"


def _format_kalshi_block(key: str, data: dict) -> list[str]:
    label = KALSHI_DATA_LABELS.get(key, key)
    kind = data.get("_kind", key)
    lines = [f"  {label}:"]

    if kind == "top_markets":
        for item in data.get("items", []):
            read = _kalshi_plain_read(item["yes_price_cents"])
            lines.append(
                f"    - {item['title']} | {read} "
                f"| 24h volume: ${item['volume_24h']:,.0f} "
                f"| Category: {item['category']}"
            )
    elif kind == "movers":
        for item in data.get("items", []):
            read = _kalshi_plain_read(item["yes_price_cents"])
            lines.append(
                f"    - {item['title']} | was {round(item['prev_yes_price_cents'])}%, "
                f"now {round(item['yes_price_cents'])}% ({read}) "
                f"| Category: {item['category']}"
            )
    elif kind == "categories":
        for group in data.get("items", []):
            lines.append(f"    Category: {group['category']}")
            for item in group.get("markets", []):
                read = _kalshi_plain_read(item["yes_price_cents"])
                lines.append(
                    f"      - {item['title']} | {read} "
                    f"| 24h volume: ${item['volume_24h']:,.0f}"
                )
    return lines


def format_api_data_for_prompt(
    api_data: dict[str, dict],
    *,
    compact: bool = False,
) -> str:
    """Format API data into a clear text block for the LLM prompt."""
    if not api_data:
        return ""
    lines = [
        "VERIFIED MARKET DATA (accurate reference only, do NOT copy into output):"
    ]
    for key, data in api_data.items():
        if data.get("_source") == "kalshi":
            lines.extend(_format_kalshi_block(key, data))
            continue

        label = TICKER_LABELS.get(key, key)
        price = data.get("price")
        change_pct = data.get("change_pct")

        if compact and price is not None and change_pct is not None:
            sign = "+" if change_pct >= 0 else ""
            lines.append(f"  {label}: {price:,.2f} ({sign}{change_pct:.2f}%)")
            continue

        prev = data.get("previous_close")
        change = data.get("change")
        high = data.get("day_high")
        low = data.get("day_low")

        parts = [f"  {label}:"]
        if price is not None:
            parts.append(f"Price/Value: {price:,.2f}")
        if prev is not None:
            parts.append(f"Previous Close: {prev:,.2f}")
        if change is not None:
            sign = "+" if change >= 0 else ""
            parts.append(f"Change: {sign}{change:,.2f}")
        if change_pct is not None:
            sign = "+" if change_pct >= 0 else ""
            parts.append(f"Change %: {sign}{change_pct:.2f}%")
        if high is not None:
            parts.append(f"Day High: {high:,.2f}")
        if low is not None:
            parts.append(f"Day Low: {low:,.2f}")

        lines.append(" | ".join(parts))
    return "\n".join(lines)


# =========================================================
# SearXNG client
# =========================================================
def searxng_search(
    query: str,
    max_results: int = 10,
    news: bool = True,
    time_range: str = "day",
) -> list[dict]:
    try:
        params = {
            "q": query,
            "format": "json",
            "language": "en",
            "time_range": time_range,
        }
        if news:
            params["categories"] = "news"
        resp = requests.get(
            f"{SEARXNG_URL}/search",
            params=params,
            timeout=SEARXNG_TIMEOUT,
        )
        resp.raise_for_status()
        results = resp.json().get("results", [])[:max_results]
        return [
            {
                "title": (r.get("title") or "").strip(),
                "content": (r.get("content") or "").strip(),
                "url": r.get("url", ""),
                "published": r.get("publishedDate"),
                "source": urlparse(r.get("url", "")).netloc.replace("www.", ""),
            }
            for r in results
        ]
    except Exception as e:
        log.warning(f"SearXNG failed for '{query}': {e}")
        return []


def parallel_search(queries: list[str]) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    with ThreadPoolExecutor(max_workers=max(1, len(queries))) as ex:
        fmap = {ex.submit(searxng_search, q): q for q in queries}
        for fut in as_completed(fmap):
            q = fmap[fut]
            try:
                out[q] = fut.result()
            except Exception:
                out[q] = []
    return out


def format_search_results(results_by_query: dict[str, list[dict]]) -> str:
    sections = []
    for query, results in results_by_query.items():
        if not results:
            continue
        lines = [f"### Search: {query}"]
        for i, r in enumerate(results, 1):
            t, c = r["title"], r["content"]
            if t or c:
                src = r.get("source") or "undated source"
                pub = r.get("published") or "undated"
                lines.append(f"{i}. [{src}, {pub}] {t}\n   {c}")
        sections.append("\n".join(lines))
    return "\n\n".join(sections)


def fetch_article_text(url: str, max_chars: int = 800) -> str | None:
    """Fetch and extract the lead body text of a news article. Returns None on failure."""
    try:
        downloaded = trafilatura.fetch_url(url)
        if not downloaded:
            return None
        text = trafilatura.extract(downloaded)
        if not text:
            return None
        text = text.strip()
        return text[:max_chars] if text else None
    except Exception as e:
        log.warning(f"Article fetch failed for '{url}': {e}")
        return None


_DRIVERS_RELEVANCE_TERMS = (
    "stock", "market", "s&p", "sp500", "s&p 500", "dow", "nasdaq", "index",
    "indices", "shares", "equit", "fed", "federal reserve", "rate", "yield",
    "treasury", "inflation", "cpi", "jobs report", "jobs data", "payroll",
    "unemployment", "economy", "economic", "earnings", "eps", "gdp",
    "recession", "tariff", "trade war", "central bank",
)


def _looks_market_relevant(r: dict) -> bool:
    text = f"{r.get('title', '')} {r.get('content', '')}".lower()
    return any(term in text for term in _DRIVERS_RELEVANCE_TERMS)


def build_drivers_context(
    results_by_query: dict[str, list[dict]],
    max_articles: int = 4,
) -> str:
    """Dedupe search results across queries, drop headlines with no obvious
    connection to markets/economy, and fetch article bodies for the top hits
    so the drivers narration has real leads to cite, not snippets or
    unrelated trending stories."""
    seen_urls: set[str] = set()
    candidates: list[dict] = []
    for results in results_by_query.values():
        for r in results:
            url = r.get("url")
            if not url or url in seen_urls:
                continue
            if not (r.get("title") or r.get("content")):
                continue
            seen_urls.add(url)
            candidates.append(r)

    relevant = [r for r in candidates if _looks_market_relevant(r)]
    # Keyword matching is a coarse filter — fall back to the unfiltered list
    # rather than starving the section if nothing obviously matched.
    if relevant:
        candidates = relevant

    to_fetch = candidates[:max_articles]
    bodies: dict[str, str | None] = {}
    if to_fetch:
        with ThreadPoolExecutor(max_workers=len(to_fetch)) as ex:
            fmap = {
                ex.submit(fetch_article_text, r["url"]): r["url"] for r in to_fetch
            }
            for fut in as_completed(fmap):
                url = fmap[fut]
                try:
                    bodies[url] = fut.result()
                except Exception:
                    bodies[url] = None

    lines = ["### Today's headlines"]
    for i, r in enumerate(candidates[: max_articles + 4], 1):
        src = r.get("source") or "undated source"
        pub = r.get("published") or "undated"
        body = bodies.get(r["url"]) or r.get("content") or ""
        lines.append(f"{i}. [{src}, {pub}] {r['title']}\n   {body}")
    return "\n".join(lines)


# =========================================================
# Ollama client
# =========================================================
def ollama_generate(prompt: str, temperature: float, json_mode: bool = False) -> str:
    body = {
        "model": MODEL,
        "prompt": prompt,
        "stream": False,
        "options": {"temperature": temperature, "num_ctx": 16384},
    }
    if json_mode:
        body["format"] = "json"
    resp = requests.post(
        f"{OLLAMA_URL}/api/generate", json=body, timeout=OLLAMA_TIMEOUT,
    )
    resp.raise_for_status()
    return resp.json().get("response", "")


# =========================================================
# Grounding validation (for search-only sections)
# =========================================================
def extract_numbers_from_text(text: str) -> set[str]:
    raw = re.findall(
        r"[\$]?[\d]{1,3}(?:,\d{3})*(?:\.\d+)?%?"
        r"|[\d]+(?:\.\d+)?%?",
        text,
    )
    return {
        n.replace(",", "").replace("$", "")
        for n in raw
        if n.replace(",", "").replace("$", "")
    }


UNAVAILABLE_MSG = (
    "Current data for this section was not available at generation time."
)


def facts_mostly_empty(facts: dict) -> bool:
    """True when validated facts have no usable content."""
    if not facts or facts.get("_error"):
        return True

    def has_content(val):
        if val is None or val == "null" or val == "":
            return False
        if isinstance(val, list):
            return any(has_content(v) for v in val)
        if isinstance(val, dict):
            return any(has_content(v) for v in val.values())
        return True

    for key, val in facts.items():
        if key.startswith("_"):
            continue
        if has_content(val):
            return False
    return True


def normalize_extracted_facts(facts: dict, section_id: str) -> dict:
    """Map common LLM schema drift back to the expected field names."""
    if section_id == "sectors":
        if "gaining_sectors" in facts and "winners" not in facts:
            facts["winners"] = facts.pop("gaining_sectors")
        if "losing_sectors" in facts and "losers" not in facts:
            facts["losers"] = facts.pop("losing_sectors")
    return facts


def validate_extracted_facts(facts: dict, search_blob: str) -> dict:
    source_numbers = extract_numbers_from_text(search_blob)
    nulled = []

    def check(val, path=""):
        if isinstance(val, dict):
            return {k: check(v, f"{path}.{k}") for k, v in val.items()}
        if isinstance(val, list):
            return [check(v, f"{path}[{i}]") for i, v in enumerate(val)]
        if not isinstance(val, str) or val == "null":
            return val
        val_nums = extract_numbers_from_text(val)
        if not val_nums:
            return val
        for num in val_nums:
            if num not in source_numbers:
                nulled.append(f"{path}: '{val}' ({num} not in sources)")
                return None
        return val

    validated = check(facts)
    if nulled:
        validated["_nulled"] = nulled
        log.warning(f"Grounding nulled {len(nulled)} values: {nulled}")
    return validated


# =========================================================
# Pipeline: API-backed sections
# =========================================================
def report_date_label() -> str:
    """Human-readable today's date for prompts (avoids stale search dates)."""
    now = datetime.now()
    return f"{now.strftime('%A, %B')} {now.day}, {now.year}"


def _prompt_date_block(section: dict | None = None) -> str:
    if section and section.get("id") in NO_LLM_DATE_SECTIONS:
        return ""
    return (
        f"The report date is {report_date_label()}.\n"
        "Open with this date in bold on its own line.\n"
        "Do NOT print the label \"TODAY'S DATE\" or repeat the section title.\n"
        "Ignore any other dates in search results."
    )


def _prompt_format_block(section: dict) -> str:
    rules = section.get("format_rules", "").strip()
    return f"Length and style: {rules}\n" if rules else ""


def format_api_direction_context(api_data: dict[str, dict]) -> str:
    """Direction-only API summary for qualitative card-backed sections."""
    lines = [
        "MARKET DIRECTION (consistency check only — do NOT quote numbers in output):"
    ]
    for key, data in api_data.items():
        if data.get("_source") == "kalshi" or "error" in data:
            continue
        change_pct = data.get("change_pct")
        if change_pct is None:
            continue
        label = TICKER_LABELS.get(key, key)
        if change_pct > 0.15:
            direction = "up"
        elif change_pct < -0.15:
            direction = "down"
        else:
            direction = "flat"
        lines.append(f"  {label}: {direction}")
    return "\n".join(lines) if len(lines) > 1 else ""


def truncate_words(md: str, limit: int) -> str:
    words = md.split()
    if len(words) <= limit:
        return md
    trimmed = " ".join(words[:limit]).rstrip(".,;:")
    return trimmed + "."


_BOLD_LABEL = r"\*\*[^*]+:\*\*"
_MOOD_LABEL = r"\*\*(?:Risk-on|Risk-off|Mixed)\*\*"


def structure_mood_markdown(md: str) -> str:
    """Split mood label and Key themes onto their own lines before list normalization."""
    md = re.sub(rf"({_MOOD_LABEL})\s+", r"\1\n\n", md, flags=re.I)
    md = re.sub(r"([.!?])\s+(\*\*Key themes\*\*)", r"\1\n\n\2", md, flags=re.I)
    md = re.sub(rf"(?<=\S)\s+(\*\*Key themes\*\*)", r"\n\n\1", md, flags=re.I)
    return md


def normalize_markdown_lists(md: str) -> str:
    """Turn inline bullets into proper markdown dash lists (one item per line)."""
    # Join "**Label:**\n body" onto one line so markdown keeps a single list item.
    md = re.sub(rf"({_BOLD_LABEL})\s*\n\s*", r"\1 ", md)

    # "sentence. - **Next label:**" (dash optional — the model sometimes drops
    # it and runs the bold label straight on) → new bullet (single newline
    # keeps one <ul>).
    md = re.sub(
        rf"([.!?])\s+(?:-\s+)?({_BOLD_LABEL})",
        r"\1\n- \2",
        md,
    )
    # Mid-line " - **Label:**" chains (common LLM mistake).
    md = re.sub(
        rf"(?<=\S)\s+-\s+({_BOLD_LABEL})",
        r"\n- \1",
        md,
    )
    # Catch-all: any "**Label:**" not already at the start of a line means the
    # model ran it straight into the previous bullet with no clean separator
    # at all (no period, no dash). Force a new bullet regardless.
    md = re.sub(
        rf"(?<=\S)(?<!- )\s+({_BOLD_LABEL})",
        r"\n- \1",
        md,
    )
    # Standalone "**Label:**" lines → dash bullets.
    md = re.sub(
        rf"(?m)^({_BOLD_LABEL})\s+",
        r"- \1 ",
        md,
    )
    md = re.sub(r"\s+-\s*$", "", md, flags=re.MULTILINE)

    # Legacy: inline asterisk bullets after a heading.
    md = re.sub(
        r"(\*\*[^*]+\*\*)\s*\*(?!\*)\s+",
        r"\1\n\n- ",
        md,
    )

    paragraphs = md.split("\n\n")
    fixed = []

    for para in paragraphs:
        para = para.strip()
        if not para:
            continue

        chunks = re.split(r"\s+\*(?!\*)\s+", para)
        if len(chunks) > 1:
            head = chunks[0].strip()
            items = [c.strip() for c in chunks[1:] if c.strip()]
            if items:
                block = [head] if head else []
                block.extend(f"- {item}" for item in items)
                fixed.append("\n".join(block))
                continue

        fixed.append(para)

    md = "\n\n".join(fixed)
    # Consecutive list items must be single-spaced (blank lines break <ul> grouping).
    md = re.sub(
        rf"(?m)(^- {_BOLD_LABEL}[^\n]*)\n\n(- {_BOLD_LABEL})",
        r"\1\n\2",
        md,
    )
    # Blank line before a list that immediately follows a heading line.
    md = re.sub(
        r"(\*\*(?:Key drivers|Key themes)\*\*)\n(- )",
        r"\1\n\n\2",
        md,
        flags=re.I,
    )
    md = re.sub(rf"(\*\*[^*]+\*\*)\n(- {_BOLD_LABEL})", r"\1\n\n\2", md)
    md = re.sub(rf"^([^\n-*#].+)\n(- {_BOLD_LABEL})", r"\1\n\n\2", md, flags=re.MULTILINE)
    return md


def _split_label_symbol(label: str, fallback: str) -> tuple[str, str]:
    match = re.search(r"\(([^)]+)\)\s*$", label)
    if match:
        return label[: match.start()].strip(), match.group(1)
    return label, fallback.upper()


def _quote_direction(change_pct: float | None) -> tuple[str, str]:
    if change_pct is None:
        return "flat", "→"
    if change_pct > 0:
        return "up", "↑"
    if change_pct < 0:
        return "down", "↓"
    return "flat", "→"


def _format_price(price: float | None, *, crypto: bool = False) -> str:
    if price is None:
        return "—"
    if crypto and price >= 1000:
        return f"${price:,.0f}"
    if crypto:
        return f"${price:,.2f}"
    return f"${price:,.2f}"


def render_quote_row(
    label: str,
    symbol: str,
    price: float | None,
    change_pct: float | None,
    *,
    crypto: bool = False,
) -> str:
    direction, arrow = _quote_direction(change_pct)
    price_str = _format_price(price, crypto=crypto)
    if change_pct is None:
        change_str = "—"
    else:
        sign = "+" if change_pct >= 0 else ""
        change_str = f"{sign}{change_pct:.2f}%"

    return (
        f'<div class="quote-row">'
        f'<div class="quote-symbol">'
        f'<span class="quote-name">{html_lib.escape(label)}</span>'
        f'<span class="quote-ticker">{html_lib.escape(symbol)}</span>'
        f"</div>"
        f'<div class="quote-data">'
        f'<span class="quote-price">{price_str}</span>'
        f'<span class="quote-change {direction}">'
        f'<span class="quote-arrow" aria-hidden="true">{arrow}</span>'
        f"{change_str}</span></div></div>"
    )


def render_kalshi_row(
    title: str,
    category: str,
    yes_cents: float,
    *,
    change_cents: float | None = None,
    volume: float | None = None,
) -> str:
    """Render a Kalshi market in the same card style as stock/crypto quotes."""
    safe_title = html_lib.escape(title)
    if change_cents is not None:
        direction, arrow = _quote_direction(change_cents)
        change_str = f"{arrow} {change_cents:+.1f}¢"
    elif volume is not None:
        direction, arrow = "flat", ""
        change_str = f"vol ${volume:,.0f}"
    else:
        direction, arrow = "flat", ""
        change_str = ""

    return (
        f'<div class="quote-row kalshi-row">'
        f'<div class="quote-symbol">'
        f'<span class="quote-name" title="{safe_title}">{safe_title}</span>'
        f'<span class="quote-ticker">{html_lib.escape(category)}</span>'
        f"</div>"
        f'<div class="quote-data">'
        f'<span class="quote-price">{yes_cents:.0f}¢</span>'
        f'<span class="quote-change {direction}">{change_str}</span>'
        f"</div></div>"
    )


def render_quote_group(title: str, rows: list[str]) -> str:
    if not rows:
        return ""
    return (
        f'<div class="quote-group">'
        f'<div class="quote-group-title">{html_lib.escape(title)}</div>'
        f'<div class="quote-list">{"".join(rows)}</div></div>'
    )


def classify_vix_mood(vix_value: float | None) -> tuple[str, str]:
    if vix_value is None:
        return "Unknown", "mood-cautious"
    if vix_value >= 30:
        return "Fearful", "mood-fearful"
    if vix_value >= 20:
        return "Uneasy", "mood-uneasy"
    if vix_value >= 15:
        return "Cautious", "mood-cautious"
    return "Calm", "mood-calm"


def _vix_change_direction(change_pct: float | None) -> tuple[str, str]:
    """Rising VIX = more fear (red); falling VIX = calmer (green)."""
    if change_pct is None:
        return "flat", "→"
    if change_pct > 0:
        return "up", "↑"
    if change_pct < 0:
        return "down", "↓"
    return "flat", "→"


def render_mood_banner(vix_data: dict) -> str:
    vix = vix_data.get("price")
    change_pct = vix_data.get("change_pct")
    mood, mood_cls = classify_vix_mood(vix)
    direction, arrow = _vix_change_direction(change_pct)
    if change_pct is None:
        change_str = "—"
    else:
        sign = "+" if change_pct >= 0 else ""
        change_str = f"{sign}{change_pct:.2f}%"
    vix_str = f"{vix:.2f}" if vix is not None else "—"

    return (
        f'<div class="mood-banner {mood_cls}">'
        f'<div class="mood-date">{html_lib.escape(report_date_label())}</div>'
        f'<div class="mood-label">{html_lib.escape(mood)}</div>'
        f'<div class="mood-vix-row">'
        f'<div class="mood-vix-meta">'
        f'<span class="mood-vix-name">VIX</span>'
        f'<span class="mood-vix-desc">expected volatility</span>'
        f"</div>"
        f'<div class="quote-data">'
        f'<span class="quote-price">{vix_str}</span>'
        f'<span class="quote-change {direction}">'
        f'<span class="quote-arrow" aria-hidden="true">{arrow}</span>'
        f"{change_str}</span></div></div></div>"
    )


def _yf_quote_rows(
    api_data: dict[str, dict],
    keys: list[str],
    *,
    crypto: bool = False,
) -> list[str]:
    rows = []
    for key in keys:
        data = api_data.get(key)
        if not data or "error" in data:
            continue
        label, symbol = _split_label_symbol(
            TICKER_LABELS.get(key, key),
            data.get("symbol", key),
        )
        rows.append(render_quote_row(
            label,
            symbol,
            data.get("price"),
            data.get("change_pct"),
            crypto=crypto,
        ))
    return rows


def _sorted_yf_rows(
    api_data: dict[str, dict],
    *,
    crypto: bool = False,
    top_n: int = 3,
    gainers: bool = True,
) -> list[str]:
    entries = []
    for key, data in api_data.items():
        if data.get("_source") == "kalshi" or "error" in data:
            continue
        change_pct = data.get("change_pct")
        if change_pct is None:
            continue
        label, symbol = _split_label_symbol(
            TICKER_LABELS.get(key, key),
            data.get("symbol", key),
        )
        entries.append((
            change_pct,
            render_quote_row(
                label, symbol, data.get("price"), change_pct, crypto=crypto,
            ),
        ))
    if gainers:
        entries = [entry for entry in entries if entry[0] > 0]
        entries.sort(key=lambda item: item[0], reverse=True)
    else:
        entries = [entry for entry in entries if entry[0] < 0]
        entries.sort(key=lambda item: item[0])
    return [row for _, row in entries[:top_n]]


def render_section_data_cards(
    section: dict,
    section_api: dict[str, dict],
) -> str:
    sid = section["id"]
    keys = section.get("api_keys", [])
    is_crypto = (sid == "snapshot" and "btc" in keys) or sid == "trends"

    if sid == "snapshot":
        rows = _yf_quote_rows(section_api, keys, crypto=is_crypto)
        if not rows:
            return ""
        return (
            f'<div class="section-date">{html_lib.escape(report_date_label())}</div>'
            f'<div class="quote-list">{"".join(rows)}</div>'
        )

    if sid == "sectors":
        gainers = _sorted_yf_rows(section_api, top_n=3, gainers=True)
        losers = _sorted_yf_rows(section_api, top_n=3, gainers=False)
        parts = [
            f'<div class="section-date">{html_lib.escape(report_date_label())}</div>',
            render_quote_group("Top gainers", gainers),
            render_quote_group("Biggest decliners", losers),
        ]
        return "".join(p for p in parts if p)

    if sid == "trends":
        gainers = _sorted_yf_rows(section_api, crypto=True, top_n=3, gainers=True)
        losers = _sorted_yf_rows(section_api, crypto=True, top_n=3, gainers=False)
        parts = [
            f'<div class="section-date">{html_lib.escape(report_date_label())}</div>',
            render_quote_group("Top gainers", gainers),
            render_quote_group("Biggest decliners", losers),
        ]
        return "".join(p for p in parts if p)

    if sid == "sentiment" and "vix" in section_api:
        return render_mood_banner(section_api["vix"])

    if sid == "overview" and "top_markets" in section_api:
        rows = [
            render_kalshi_row(
                item["title"],
                item["category"],
                item["yes_price_cents"],
                volume=item["volume_24h"],
            )
            for item in section_api["top_markets"].get("items", [])[:5]
        ]
        if not rows:
            return ""
        return (
            f'<div class="section-date">{html_lib.escape(report_date_label())}</div>'
            f'<div class="quote-group"><div class="quote-group-title">Hottest markets</div>'
            f'<div class="quote-list">{"".join(rows)}</div></div>'
        )

    if sid == "themes" and "categories" in section_api:
        parts = [
            f'<div class="section-date">{html_lib.escape(report_date_label())}</div>',
        ]
        for group in section_api["categories"].get("items", [])[:4]:
            rows = [
                render_kalshi_row(
                    m["title"], group["category"], m["yes_price_cents"],
                    volume=m.get("volume_24h"),
                )
                for m in group.get("markets", [])[:2]
            ]
            if rows:
                parts.append(render_quote_group(group["category"], rows))
        return "".join(parts)

    if sid == "movers" and "movers" in section_api:
        rows = [
            render_kalshi_row(
                item["title"],
                item["category"],
                item["yes_price_cents"],
                change_cents=item["change_cents"],
            )
            for item in section_api["movers"].get("items", [])[:5]
        ]
        if not rows:
            return ""
        return (
            f'<div class="section-date">{html_lib.escape(report_date_label())}</div>'
            f'{render_quote_group("Notable movers", rows)}'
        )

    return ""


def strip_fake_section_headings(md: str, section_id: str) -> str:
    """Remove LLM-invented overview titles that duplicate the section heading."""
    for pattern in _FAKE_SECTION_HEADINGS.get(section_id, []):
        md = re.sub(rf"\*\*{pattern}\*\*\s*", "", md, flags=re.I)
        md = re.sub(rf"^{pattern}[:\s]*", "", md, flags=re.I)
    return md


def strip_markdown_headings(md: str) -> str:
    """Remove # headings; short titles become bold, merged title+prose stays plain."""
    lines = []
    for line in md.splitlines():
        match = re.match(r"^#{1,6}\s+(.*)$", line.strip())
        if not match:
            lines.append(line)
            continue
        content = match.group(1).strip()
        if len(content) > 72 or content.count(". ") >= 2:
            lines.append(content)
        else:
            lines.append(f"**{content}**")
    return "\n".join(lines)


def fix_list_html(html: str) -> str:
    """Clean up markdown list HTML (unwrap <p> inside <li>, split merged items)."""
    html = re.sub(
        r"<li>\s*<p>(.*?)</p>\s*</li>",
        r"<li>\1</li>",
        html,
        flags=re.DOTALL | re.I,
    )
    # Split merged list items: "</li> - <strong>Label:</strong>"
    html = re.sub(
        r"(</li>)\s*-\s*(<strong>[^<]+:</strong>)",
        r"\1<li>\2",
        html,
        flags=re.I,
    )
    return html


def fix_oversized_html_headings(html: str) -> str:
    """Demote accidental <h1>-<h6> blocks that contain full paragraphs."""
    def repl(match: re.Match) -> str:
        body = match.group(2)
        plain = re.sub(r"<[^>]+>", "", body)
        if len(plain) > 90 or plain.count(". ") >= 2:
            return f"<p>{body}</p>"
        return match.group(0)

    return re.sub(r"<h([1-6])>(.*?)</h\1>", repl, html, flags=re.DOTALL | re.I)


def enhance_section_html(html: str) -> str:
    """Convert any remaining ticker list items into quote-row cards."""
    html = fix_oversized_html_headings(html)
    html = fix_list_html(html)

    def li_repl(match: re.Match) -> str:
        label = match.group(1).strip()
        symbol = match.group(2).strip()
        change_pct = float(match.group(3))
        return render_quote_row(label, symbol, None, change_pct)

    html = re.sub(
        r"<li>([^<]+?)\s*\(([^)]+)\):\s*([+-]?\d+(?:\.\d+)?)%</li>",
        li_repl,
        html,
    )
    return html


def redact_numbers_for_narration(text: str) -> str:
    """Strip figures from search snippets so the LLM cannot quote stale prices."""
    return re.sub(
        r"[\$]?[\d]{1,3}(?:,\d{3})*(?:\.\d+)?%?",
        "—",
        text,
    )


def _verified_price_set(api_data: dict[str, dict]) -> set[str]:
    """Build a set of price strings the LLM is allowed to cite."""
    allowed = set()

    def _add_num(val):
        if val is None:
            return
        fval = float(val)
        allowed.add(str(round(fval, 2)))
        allowed.add(f"{fval:.2f}")
        allowed.add(f"{abs(fval):.2f}")
        allowed.add(str(round(abs(fval), 2)))
        if fval == int(fval):
            allowed.add(str(int(fval)))
        if abs(fval) == int(abs(fval)):
            allowed.add(str(int(abs(fval))))

    for data in api_data.values():
        if "error" in data:
            continue
        if data.get("_source") == "kalshi":
            for item in data.get("items", []):
                for key in (
                    "yes_price_cents", "prev_yes_price_cents",
                    "change_cents", "volume_24h",
                ):
                    _add_num(item.get(key))
            for group in data.get("items", []):
                if "markets" in group:
                    for m in group["markets"]:
                        _add_num(m.get("yes_price_cents"))
                        _add_num(m.get("volume_24h"))
            continue
        _add_num(data.get("price"))
        _add_num(data.get("change_pct"))
        if data.get("price") is not None and data["price"] >= 1000:
            allowed.add(f"{data['price']:,.0f}")
            allowed.add(f"{data['price']:,.2f}")
    return allowed


def strip_unverified_prices(
    md: str,
    section_id: str,
    api_data: dict[str, dict],
) -> str:
    """Remove dollar amounts in prose that don't match verified API data."""
    if section_id not in PRICE_GUARDED_SECTIONS or not api_data:
        return md

    allowed = _verified_price_set(api_data)

    def _price_ok(match: re.Match) -> str:
        raw = match.group(0).replace("$", "").replace(",", "")
        try:
            val = float(raw)
        except ValueError:
            return ""
        candidates = {
            str(round(val, 2)),
            f"{val:.2f}",
            f"{val:,.0f}",
            f"{val:,.2f}",
        }
        if candidates & allowed:
            return match.group(0)
        return ""

    md = re.sub(r"\$[\d,]+(?:\.\d+)?", _price_ok, md)

    def _cents_ok(match: re.Match) -> str:
        raw = match.group(1)
        try:
            val = float(raw)
        except ValueError:
            return ""
        if {str(round(val, 1)), str(int(val)), f"{val:.1f}"} & allowed:
            return match.group(0)
        return ""

    md = re.sub(r"\b(\d+(?:\.\d+)?)¢", _cents_ok, md)

    def _pct_ok(match: re.Match) -> str:
        raw = match.group(1).replace(",", "")
        try:
            val = float(raw)
        except ValueError:
            return ""
        candidates = {
            str(round(val, 2)),
            f"{val:.2f}",
            str(round(abs(val), 2)),
            f"{abs(val):.2f}",
        }
        if candidates & allowed:
            return match.group(0)
        return ""

    md = re.sub(r"([+-]?\d+(?:\.\d+)?)\s*percent\b", _pct_ok, md, flags=re.I)
    md = re.sub(r"([+-]?\d+(?:\.\d+)?)%", _pct_ok, md)
    md = re.sub(r"  +", " ", md)
    return md.strip()


_ASSET_CONTEXT_ALIASES: list[tuple[str, tuple[str, ...]]] = [
    ("nasdaq", ("nasdaq composite", "nasdaq")),
    ("sp500", ("s&p 500", "s&p500")),
    ("dow", ("dow jones industrial average", "dow jones", "dow")),
    ("btc", ("bitcoin", "btc")),
    ("eth", ("ethereum", "eth")),
    ("vix", ("vix", "volatility index")),
]


def _match_asset_key(text: str) -> str | None:
    lowered = text.lower()
    for key, aliases in _ASSET_CONTEXT_ALIASES:
        for alias in aliases:
            if alias in lowered:
                return key
    return None


def _qualitative_move(verb: str) -> str:
    return {
        "dropping": "dropping sharply",
        "rising": "rising sharply",
        "fell": "fell sharply",
        "rose": "rose sharply",
        "declined": "declined sharply",
        "gained": "gained sharply",
        "down": "down sharply",
        "up": "up sharply",
        "surged": "surged sharply",
        "increased": "increased sharply",
        "decreased": "decreased sharply",
        "lower": "lower",
        "higher": "higher",
    }.get(verb.lower(), verb)


def _fill_move_gap(prefix: str, verb: str, api_data: dict[str, dict] | None) -> str:
    key = _match_asset_key(prefix)
    if key and api_data and key in api_data:
        change_pct = api_data[key].get("change_pct")
        if change_pct is not None:
            verb_l = verb.lower()
            pct = abs(change_pct)
            if verb_l in {"down", "up", "lower", "higher"}:
                return f"{prefix}{verb} {pct:.2f}%"
            if verb_l in {"surged", "rose", "gained", "increased"}:
                return f"{prefix}{verb} {pct:.2f}%"
            return f"{prefix}{verb} {pct:.2f}%"
    return f"{prefix}{_qualitative_move(verb)}"


def _fill_noun_move(prefix: str, noun: str, api_data: dict[str, dict] | None) -> str:
    key = _match_asset_key(prefix)
    if key and api_data and key in api_data:
        change_pct = api_data[key].get("change_pct")
        if change_pct is not None:
            pct = abs(change_pct)
            if noun.lower() in {"drop", "decline", "decrease", "fall"}:
                return f"{prefix}fell {pct:.2f}%"
            return f"{prefix}rose {pct:.2f}%"
    return f"{prefix}moved sharply"


def _strip_garbage_figure_phrases(md: str) -> str:
    """Remove broken figure placeholders the LLM leaves after redaction."""
    patterns = [
        r"\bby points?,?\s*(?:or\s+)?percent\b",
        r"\b(?:a\s+)?(?:drop|decline|decrease|fall|rise|gain|surge|increase) of percent\b",
        r"\b(?:down|up|lower|higher)\s+percent\b",
        r"\bpoints?,?\s*or\s*percent\b",
        r"\b(?:fell|rose|gained|declined|dropped|surged)\s+by\s*,",
        r"\b(?:fell|rose|gained|declined|dropped|surged)\s+,\s*",
    ]
    for pattern in patterns:
        md = re.sub(pattern, "", md, flags=re.I)
    md = re.sub(r"\s+,(\s+)", r"\1", md)
    md = re.sub(r",\s*,", ",", md)
    md = re.sub(r"  +", " ", md)
    return md.strip()


def repair_broken_figures(md: str, api_data: dict[str, dict] | None) -> str:
    """Fix prose gaps left when redaction or stripping removes a figure."""
    if not md:
        return md

    word_gap = re.compile(
        r"([^.!?\n%]{0,120})\b"
        r"(dropping|rising|fell|rose|declined|gained|down|up|surged|increased|decreased)"
        r"\s*,?\s*percent\b",
        re.IGNORECASE,
    )
    for _ in range(8):
        new_md, count = word_gap.subn(
            lambda m: _fill_move_gap(m.group(1), m.group(2), api_data), md, count=1,
        )
        md = new_md
        if count == 0:
            break

    pct_gap = re.compile(
        r"([^.!?\n%]{0,120})\b"
        r"(declined|fell|dropped|rose|gained|surged|increased|decreased|down|up|lower|higher)"
        r"(?:\s+by)?\s*%",
        re.IGNORECASE,
    )
    for _ in range(8):
        new_md, count = pct_gap.subn(
            lambda m: _fill_move_gap(m.group(1), m.group(2), api_data), md, count=1,
        )
        md = new_md
        if count == 0:
            break

    points_gap = re.compile(
        r"([^.!?\n%]{0,120})\b"
        r"(declined|fell|dropped|rose|gained|surged|increased|decreased)"
        r"\s+by\s+points?,?\s*(?:or\s+)?percent\b",
        re.IGNORECASE,
    )
    for _ in range(8):
        new_md, count = points_gap.subn(
            lambda m: _fill_move_gap(m.group(1), m.group(2), api_data), md, count=1,
        )
        md = new_md
        if count == 0:
            break

    of_percent_gap = re.compile(
        r"([^.!?\n%]{0,120})\b"
        r"(?:saw|experienced|posted|with|while)\s+(?:a\s+)?"
        r"(drop|decline|decrease|fall|rise|gain|surge|increase)\s+of\s+percent\b",
        re.IGNORECASE,
    )
    for _ in range(8):
        new_md, count = of_percent_gap.subn(
            lambda m: _fill_noun_move(m.group(1), m.group(2), api_data), md, count=1,
        )
        md = new_md
        if count == 0:
            break

    bare_of_percent = re.compile(
        r"([^.!?\n%]{0,120})\b"
        r"(drop|decline|decrease|fall|rise|gain|surge|increase)\s+of\s+percent\b",
        re.IGNORECASE,
    )
    for _ in range(8):
        new_md, count = bare_of_percent.subn(
            lambda m: _fill_noun_move(m.group(1), m.group(2), api_data), md, count=1,
        )
        md = new_md
        if count == 0:
            break

    md = re.sub(r"\s*,\s*percent\b", "", md, flags=re.I)
    md = _strip_garbage_figure_phrases(md)
    md = re.sub(r"(?<=\b(?:by|to|at|of))\s*%", "", md)
    md = re.sub(r"\s+,(\s+)", r"\1", md)
    md = re.sub(r"  +", " ", md)
    return md.strip()


def normalize_narrative_dashes(md: str) -> str:
    """Convert em/en dashes without leaving comma gaps from number placeholders."""
    md = re.sub(r"\s*[—–]\s*", " ", md)
    md = re.sub(r"  +", " ", md)
    return md.strip()


_LEAKED_INSTRUCTION_MARKERS = (
    "the app renders",
    "cards are rendered",
    "card automatically",
    "color-coded mood banner",
    "do not include a date line",
    "do not state the mood",
    "do not repeat them",
    "formatting instructions",
    "output format",
    "hard rules",
    "never write a bare",
    "brevity beats completeness",
    "length and style:",
    "no meta-commentary",
    "sector mover cards",
    "price cards are",
    "market cards are",
)

_EMBEDDED_LEAK_PATTERNS = [
    r"The app renders[^.!?]*[.!?]\s*",
    r"(?:Price|Sector|Market|Mover|Category|Altcoin) cards are rendered[^.!?]*[.!?]\s*",
    r"[^.!?]*color-coded mood banner[^.!?]*[.!?]\s*",
    r"Do NOT include a date line\.?\s*",
    r"Do NOT state the mood label[^.!?]*[.!?]\s*",
    r"No formatting instructions in output\.?\s*",
    r"No meta-commentary\.?\s*",
]


def _looks_like_instruction(text: str) -> bool:
    stripped = text.strip()
    if not stripped:
        return True
    lower = stripped.lower()
    if any(marker in lower for marker in _LEAKED_INSTRUCTION_MARKERS):
        return True
    if re.match(r"^(Do NOT|Never|Only discuss|Follow the OUTPUT)\b", stripped, flags=re.I):
        return True
    return False


def _clean_sentences(text: str) -> str:
    sentences = re.split(r"(?<=[.!?])\s+", text.strip())
    kept = []
    for sentence in sentences:
        sentence = sentence.strip()
        if sentence and not _looks_like_instruction(sentence):
            kept.append(sentence)
    return " ".join(kept)


def strip_leaked_instructions(md: str) -> str:
    """Remove prompt/format rules the LLM sometimes copies into output."""
    for pattern in _EMBEDDED_LEAK_PATTERNS:
        md = re.sub(pattern, "", md, flags=re.I)
    lines = []
    for line in md.splitlines():
        stripped = line.strip()
        if _looks_like_instruction(stripped):
            continue
        lines.append(_clean_sentences(line) if stripped else line)
    md = "\n".join(lines)
    md = re.sub(r"\n{3,}", "\n\n", md)
    return md.strip()


_SEARCH_GARBAGE_PATTERNS = (
    r"[…\.]{2,}\s*days ago",
    r"\s·\s",
    r"total\s+crypto(?:currency)?\s+market\s+cap",
    r"market\s+capitalization\s+down",
    r"Cryptocurrency\s+Total\s+Market\s+Cap",
    r"Bitcoin\s*%\s*of\s*Total",
    r"\baround\s+trillion\b",
    r"\bfalling\s+below\s+the\s*[—…\.]+",
    r"\bMarket\s+Cap\s+\([LMS]\)",
    r"\b-\s*-\s*b\s+b\b",
)


def strip_search_garbage(md: str) -> str:
    """Cut prose polluted by redacted search snippets or market-cap dumps."""
    earliest = len(md)
    for pattern in _SEARCH_GARBAGE_PATTERNS:
        match = re.search(pattern, md, flags=re.I)
        if match:
            earliest = min(earliest, match.start())
    if earliest < len(md):
        md = md[:earliest].rstrip(" ,;:")
        if md and md[-1] not in ".!?":
            md += "."
    md = re.sub(r"\s*(?:Cryptocurrency|Market Cap|Bitcoin %).*$", "", md, flags=re.I)
    md = re.sub(r"\b(?:b\s+){2,}.*", "", md)
    return md.strip()


def clean_narrative_md(
    md: str,
    section: dict,
    api_data: dict | None = None,
) -> str:
    """Strip API dumps, title repeats, and other common LLM formatting mistakes."""
    md = strip_leaked_instructions(md)
    if section.get("id") == "snapshot" and api_data and "btc" in api_data:
        md = strip_search_garbage(md)
    md = strip_markdown_headings(md)
    if section.get("id") == "mood":
        md = structure_mood_markdown(md)
    md = normalize_markdown_lists(md)

    md = strip_fake_section_headings(md, section.get("id", ""))

    title = section.get("title", "")
    if title:
        md = re.sub(
            rf"^\s*#*\s*\*{{0,2}}{re.escape(title)}\*{{0,2}}\s*,?\s*\n+",
            "",
            md,
            count=1,
            flags=re.IGNORECASE,
        )

    md = re.sub(r"^TODAY'S DATE:\s*.+\n+", "", md, flags=re.IGNORECASE)
    md = re.sub(r"^The report date is.+\n+", "", md, flags=re.IGNORECASE)
    if section.get("id") in NO_LLM_DATE_SECTIONS:
        md = re.sub(
            r"^\*{0,2}[A-Za-z]+,\s+[A-Za-z]+\s+\d{1,2},\s+\d{4}\*{0,2}\s*\n+",
            "",
            md,
            flags=re.MULTILINE,
        )
    if section.get("id") == "sentiment":
        md = re.sub(
            r"^\*\*(Calm|Cautious|Uneasy|Fearful)\*\*\s*\n+",
            "",
            md,
            flags=re.IGNORECASE | re.MULTILINE,
        )
    elif section.get("id") != "mood":
        md = re.sub(
            r"^\*\*(Calm|Cautious|Uneasy|Fearful|Risk-on|Mixed|Risk-off)\*\*\s*\n+",
            "",
            md,
            flags=re.IGNORECASE | re.MULTILINE,
        )
    md = re.sub(
        r"^\*\*Sector Performance Overview\*\*\s*\n+",
        "",
        md,
        flags=re.MULTILINE,
    )
    md = re.sub(
        r"^[A-Za-z]+,\s+[A-Za-z]+\s+\d{1,2},\s+\d{4}\s*,?\s*\n+",
        "",
        md,
        flags=re.MULTILINE,
    )

    if section.get("id") in {"snapshot", "sectors", "trends", "sentiment"}:
        md = re.sub(r"\*\*(Top gainers|Biggest decliners)\*\*\s*\n?", "", md, flags=re.I)
        md = re.sub(
            r"^-\s+[^(\n]+\([^)]+\):\s*[+-]?\d+(?:\.\d+)?%.*\n?",
            "",
            md,
            flags=re.MULTILINE,
        )

    if section.get("id") in {"overview", "themes", "movers"}:
        md = re.sub(
            r"\*\*(Hottest markets|Notable movers|Category)\*\*\s*\n?",
            "",
            md,
            flags=re.I,
        )
        md = re.sub(
            r"^-\s+.+\|\s*(Yes price|yes price).+\n?",
            "",
            md,
            flags=re.MULTILINE,
        )
        md = re.sub(
            r"^-\s+.+?\d+¢.*\n?",
            "",
            md,
            flags=re.MULTILINE,
        )

    cleaned_paras = []
    dump_markers = (
        "Price/Value:",
        "Previous Close:",
        "VERIFIED MARKET DATA",
        "Day High:",
        "Day Low:",
    )

    for para in md.split("\n\n"):
        para = para.strip()
        if not para:
            continue
        if para.count("|") >= 3 and any(m in para for m in dump_markers):
            continue
        if para.startswith("VERIFIED MARKET DATA"):
            continue
        cleaned_lines = []
        for line in para.split("\n"):
            cleaned_line = _clean_sentences(line)
            if cleaned_line and not _looks_like_instruction(cleaned_line):
                cleaned_lines.append(cleaned_line)
        cleaned = "\n".join(cleaned_lines)
        if not cleaned:
            continue
        cleaned_paras.append(cleaned)

    md = "\n\n".join(cleaned_paras)
    md = re.sub(r"\n{3,}", "\n\n", md)
    sid = section.get("id", "")
    if api_data and sid not in QUALITATIVE_CARD_SECTIONS:
        md = strip_unverified_prices(md, sid, api_data)
    md = repair_broken_figures(md, api_data)
    md = re.sub(r"\b(?:down|up|fell|rose|gained|declined)\s+\.", "", md, flags=re.I)
    # A direction word plus an already-negative number reads as a double
    # negative ("declined -0.40%") — the sign is redundant once a direction
    # word is present.
    md = re.sub(
        r"\b(declined|dropped|fell|down|lower)\s+-(\d)",
        r"\1 \2",
        md,
        flags=re.I,
    )
    md = re.sub(r"\s+,(\s+)", r"\1", md)
    if sid in {"overview", "themes", "movers"}:
        md = humanize_kalshi_prose(md)
    word_limit = SECTION_WORD_LIMITS.get(sid)
    if word_limit:
        md = truncate_words(md, word_limit)
    return md.strip()


def narrate_api_unavailable(section: dict, search_blob: str) -> str:
    """Narrate when verified API data is required but unavailable."""
    prompt = f"""You are writing a section for a financial dashboard website that explains the market to visitors who are new to investing.

Write in a neutral editorial voice. Do not address the reader as "you" or say "let's."

Section: {section['title']}

{_prompt_date_block(section)}
{_prompt_format_block(section)}
Focus:
{section['narration_focus']}

SEARCH CONTEXT (qualitative background only, no numbers from here):
{search_blob[:3000]}

HARD RULES:
1. The verified market data API is unavailable. Do NOT state ANY specific prices, index values, point changes, or percentage changes.
2. Begin with exactly: "Live market data was unavailable at generation time."
3. You may mention general themes from the search context using qualitative words only (higher, lower, mixed, volatile) and attribute them ("according to reports").
4. Define financial terms on first use.
5. Keep paragraphs to two or three sentences.
6. Use markdown **bold** for key terms. No heading characters.
7. Do not use the long dash character.
8. Do not start with the section title.

Write the section content now:"""
    return ollama_generate(prompt, NARRATION_TEMPERATURE).strip()


def narrate_sentiment(
    section: dict,
    vix_data: dict,
    search_blob: str,
) -> str:
    """Short plain-English volatility explainer; banner shows the numbers."""
    mood, _ = classify_vix_mood(vix_data.get("price"))
    change_pct = vix_data.get("change_pct")
    if change_pct is None:
        vol_trend = "steady"
    elif change_pct > 0:
        vol_trend = "rising"
    else:
        vol_trend = "falling"

    prompt = f"""You are writing a brief explainer for a financial dashboard aimed at beginners.

Section: {section['title']}

{_prompt_format_block(section)}
Focus:
{section['narration_focus']}

CONTEXT (already visible in the banner above — do NOT repeat any of this):
- Mood label: {mood}
- Volatility trend today: {vol_trend}

SEARCH CONTEXT (themes only; figures removed):
{redact_numbers_for_narration(search_blob[:2000])}

HARD RULES:
1. Write exactly one or two short sentences in plain English.
2. Explain what this volatility level means for everyday investors (e.g. bigger daily swings, more uncertainty, calmer markets).
3. Do NOT mention VIX, numbers, percentages, the mood label, dates, or how the page works.
4. Do NOT quote Fear & Greed or figures from search.
5. No heading characters. No bullet lists. No formatting instructions in output.

Write the section content now:"""
    return ollama_generate(prompt, NARRATION_TEMPERATURE).strip()


def narrate_with_api(
    section: dict,
    api_data: dict,
    search_blob: str,
    missing_keys: list[str] | None = None,
) -> str:
    sid = section.get("id", "")
    compact = (
        sid in COMPACT_API_SECTIONS
        or len(api_data) > 2
        or any(v.get("_source") == "kalshi" for v in api_data.values())
    )
    if sid in QUALITATIVE_CARD_SECTIONS:
        api_block = format_api_direction_context(api_data)
        numbers_rule = (
            "Do NOT include any prices, percentages, or ticker symbols. "
            "Use qualitative words only (e.g. 'technology lagged', 'defensives held up')."
        )
    elif sid == "snapshot":
        api_block = format_api_data_for_prompt(api_data, compact=True)
        if "btc" in api_data or "eth" in api_data:
            numbers_rule = (
                "Cite verified BTC/ETH change % using exact figures from the "
                "data block, OR use qualitative words only. Never write bare "
                "'percent' or empty number placeholders."
            )
        else:
            numbers_rule = (
                "Cite verified index change % as 'S&P 500 down 2.6%' using exact "
                "figures from the data block, OR use qualitative words only. "
                "Never write 'points', bare 'percent', or empty number placeholders."
            )
    elif sid == "trends":
        api_block = format_api_data_for_prompt(api_data, compact=True)
        numbers_rule = (
            "Describe altcoin rotation qualitatively, or cite verified change % "
            "sparingly. Never dump a coin price list. No bare 'percent' gaps."
        )
    else:
        api_block = format_api_data_for_prompt(api_data, compact=compact)
        numbers_rule = (
            "You may cite verified figures sparingly when explaining a move. "
            "Do not dump a list of all prices."
        )
    missing_note = ""
    if missing_keys:
        labels = [TICKER_LABELS.get(k, k) for k in missing_keys]
        missing_note = (
            "\nNOTE: The following indices/assets could not be fetched and must "
            f"NOT be quoted with numbers: {', '.join(labels)}.\n"
        )
    prompt = f"""You are writing a section for a financial dashboard website that explains the market to visitors who are new to investing.

Write in a neutral editorial voice. Do not address the reader as "you" or say "let's." Write as if for a news site, but in simpler language.

Section: {section['title']}

{_prompt_date_block(section)}
{_prompt_format_block(section)}
Focus:
{section['narration_focus']}

{api_block}
{missing_note}
SEARCH CONTEXT (themes and events only; figures replaced with —):
{redact_numbers_for_narration(search_blob[:3000])}

HARD RULES:
1. {numbers_rule}
2. Search context has figures removed. Use it for themes only. Attribute claims ("according to reports").
3. Define financial terms on first use, briefly.
4. Use markdown **bold** for key terms. No heading characters (no #, ##, ###).
5. Do not use the long dash character.
6. Do not start with the section title.
7. For bullet lists, each item on its own line starting with "- ".
8. Never output formatting instructions or meta-commentary about the page.

Write the section content now:"""
    return ollama_generate(prompt, NARRATION_TEMPERATURE).strip()


def _btc_eth_move_word(change_pct: float | None) -> str:
    """Qualitative move label that matches small intraday changes."""
    if change_pct is None:
        return "mixed"
    abs_pct = abs(change_pct)
    if abs_pct < 0.08:
        return "roughly flat"
    if change_pct > 0:
        if abs_pct >= 2:
            return "sharply higher"
        if abs_pct >= 0.5:
            return "modestly higher"
        return "slightly higher"
    if abs_pct >= 2:
        return "sharply lower"
    if abs_pct >= 0.5:
        return "modestly lower"
    return "slightly lower"


def narrate_crypto_snapshot(
    section: dict,
    api_data: dict,
    missing_keys: list[str] | None = None,
) -> str:
    """Short BTC/ETH snapshot; price cards show numbers — no search figures."""
    api_block = format_api_data_for_prompt(api_data, compact=True)
    btc_word = _btc_eth_move_word(api_data.get("btc", {}).get("change_pct"))
    eth_word = _btc_eth_move_word(api_data.get("eth", {}).get("change_pct"))
    missing_note = ""
    if missing_keys:
        labels = [TICKER_LABELS.get(k, k) for k in missing_keys]
        missing_note = (
            f"\nNOTE: Unavailable assets (do not quote): {', '.join(labels)}.\n"
        )
    prompt = f"""You are writing the crypto "Crypto Snapshot" section for a beginner-friendly dashboard.

Neutral news voice. No "you," no "let's," no "we."

{_prompt_format_block(section)}
Focus:
{section['narration_focus']}

{api_block}
{missing_note}
Use these qualitative move labels (match verified change % magnitude):
- Bitcoin (BTC): {btc_word}
- Ethereum (ETH): {eth_word}

Write exactly 2 or 3 short sentences summarizing today's BTC and ETH session.

HARD RULES:
1. NO search context — use ONLY the verified data block above.
2. Do NOT mention total crypto market cap, market capitalization, or industry-wide dollar totals.
3. Price cards above already show BTC/ETH prices — do not list them again.
4. Match language to magnitude: +0.04% is "roughly flat", not "sharply higher".
5. You may cite verified change % once each (e.g. "BTC up 0.04%") OR use the qualitative labels.
6. No markdown # headings, no date line, no bullet lists, no redacted figures (—), no meta-commentary.
7. Under 80 words.

Write the section content now:"""
    return ollama_generate(prompt, NARRATION_TEMPERATURE).strip()


def _crypto_mood_label(api_context: dict) -> str:
    """Derive Risk-on / Mixed / Risk-off from verified BTC and ETH direction."""
    directions = []
    for key in ("btc", "eth"):
        change = api_context.get(key, {}).get("change_pct")
        if change is None:
            continue
        if change > 0.15:
            directions.append("up")
        elif change < -0.15:
            directions.append("down")
        else:
            directions.append("flat")
    if not directions:
        return "Mixed"
    ups = directions.count("up")
    downs = directions.count("down")
    if ups == len(directions):
        return "Risk-on"
    if downs == len(directions):
        return "Risk-off"
    if ups > downs:
        return "Risk-on"
    if downs > ups:
        return "Risk-off"
    return "Mixed"


def narrate_crypto_mood(
    section: dict,
    api_context: dict,
    search_blob: str,
) -> str:
    """Structured crypto mood section with mood label and headline-driven theme bullets."""
    mood = _crypto_mood_label(api_context)
    api_block = format_api_direction_context(api_context)
    context_section = (
        f"{api_block}\n\n"
        if api_block
        else "VERIFIED MARKET DATA: unavailable for context.\n\n"
    )
    prompt = f"""You are writing the crypto "Market Mood" section for a beginner-friendly dashboard.

Neutral news voice. No "you," no "let's," no "we."

{_prompt_format_block(section)}
Focus:
{section['narration_focus']}

CONTEXT (use for consistency — mood label to show is **{mood}**):
{context_section}
You are given today's crypto news headlines with sources and dates:
{search_blob[:4000]}

Follow this structure (use blank lines as shown):

**{mood}**

[One sentence on whether BTC and ETH moved together or diverged. Words only.]

**Key themes**

[One bullet per headline above that actually explains crypto sentiment today.
Each bullet: "- **[subject of the headline]:** [what happened, naming the
specific report, exchange, regulator, or project] and why it affects crypto
mood." Name the source when citing a figure. Write 1-3 bullets — fewer if
fewer headlines support one. Never invent a theme not in the headlines above.]

HARD RULES:
1. NO markdown # or ## headings. Never write "Crypto Overview" or section titles.
2. Start with the mood label in bold exactly as shown above.
3. Each bullet MUST start with "- **Label:**" on its own line.
4. Never state a coin price or index level that isn't in CONTEXT above. Macro
   or industry figures quoted from the headlines (with their source) are fine.
5. Under 100 words. No date line. No meta-commentary.

Write the section content now:"""
    return ollama_generate(prompt, NARRATION_TEMPERATURE).strip()


def narrate_crypto_trends(
    section: dict,
    api_data: dict,
    search_blob: str,
    missing_keys: list[str] | None = None,
) -> str:
    """Qualitative altcoin rotation summary; mover cards show the numbers."""
    api_block = format_api_direction_context(api_data)
    missing_note = ""
    if missing_keys:
        missing_note = "\nNOTE: Some altcoin quotes were unavailable.\n"
    prompt = f"""You are writing the crypto "What's Trending" section for a beginner-friendly dashboard.

Neutral news voice. No "you," no "let's," no "we."

{_prompt_format_block(section)}
Focus:
{section['narration_focus']}

{api_block}
{missing_note}
SEARCH CONTEXT (themes only; figures replaced with —):
{redact_numbers_for_narration(search_blob[:2500])}

Write one or two short sentences on the overall altcoin pattern (e.g. "large caps held up while memecoins sold off"). Qualitative words only.

HARD RULES:
1. NO markdown # or ## headings. Do NOT repeat the section title "What's Trending".
2. Do NOT list coin tickers, prices, or percentages — cards above show those.
3. No redacted figures (—), no bare %, no meta-commentary.
4. Under 70 words. No date line.

Write the section content now:"""
    return ollama_generate(prompt, NARRATION_TEMPERATURE).strip()


def narrate_kalshi(
    section: dict,
    api_data: dict,
    missing_keys: list[str] | None = None,
) -> str:
    """Narrate Kalshi sections in plain English using verified market data only."""
    sid = section.get("id", "")
    api_block = format_api_data_for_prompt(api_data, compact=True)
    missing_note = ""
    if missing_keys:
        missing_note = (
            "\nNOTE: Some market groups could not be fetched and must be skipped.\n"
        )

    if sid == "overview":
        structure = (
            "Two or three short sentences on what categories are hottest. "
            "You may cite 'about X% chance' from verified data inline."
        )
    elif sid == "themes":
        structure = (
            "One or two sentences on which themes (politics, sports, etc.) "
            "have the most action."
        )
    else:
        structure = (
            "One or two sentences on which contracts saw the biggest odds "
            "shifts and why that matters in plain English."
        )

    prompt = f"""You are writing a Kalshi prediction-market section for complete beginners.

Neutral news voice. No "you," no "let's," no "we."

{_prompt_format_block(section)}
Focus:
{section['narration_focus']}

{api_block}
{missing_note}
Each verified market is a yes/no question. The price is roughly the percent chance of YES:
- About 2% = unlikely. About 85% = likely. About 50% = a toss-up.

Write: {structure}

HARD RULES:
1. Use ONLY verified markets above. No stocks, crypto, oil, or Nvidia.
2. Say "about 85% chance" — never "Yes price", "¢", or "cents".
3. High % on "will X happen" means traders think X is likely, not worried about X.
4. Do not list markets as bullets — cards already show them.
5. NO # or ## headings. No section titles like "Kalshi Overview". No date line.
6. Never output formatting instructions or meta-commentary.

Write the section content now:"""
    return ollama_generate(prompt, NARRATION_TEMPERATURE).strip()


def humanize_kalshi_prose(md: str) -> str:
    """Convert leftover trading jargon into plain-English odds."""
    md = re.sub(r"['\"]Yes['\"] price of\s*", "about ", md, flags=re.I)
    md = re.sub(r"\bYes price[:\s]+", "about ", md, flags=re.I)
    md = re.sub(
        r"\b(\d+(?:\.\d+)?)\s*¢",
        lambda m: f"{round(float(m.group(1)))}% chance",
        md,
    )
    md = re.sub(r"\bcents\b", "percent", md, flags=re.I)
    md = re.sub(r"  +", " ", md)
    return md.strip()


def narrate_drivers(
    section: dict,
    api_context: dict,
    search_blob: str,
) -> str:
    """Headline-driven key-drivers section — one bullet per headline that actually explains a move."""
    api_block = format_api_data_for_prompt(api_context, compact=True)
    context_section = (
        f"{api_block}\n\n"
        if api_block
        else "VERIFIED MARKET DATA: unavailable for context.\n\n"
    )
    prompt = f"""You are writing the "What Moved the Market Today" section for a beginner-friendly market dashboard.

Neutral news voice. No "you," no "let's," no "we."

{_prompt_format_block(section)}
Focus:
{section['narration_focus']}

{context_section}You are given today's news headlines with sources and dates:
{search_blob[:6000]}

Follow this structure:

[Optional one sentence on index direction using verified change % only.]

**Key drivers**

Write one bullet per headline above that actually explains a market move.
Each bullet: "- **[subject of the headline]:** [what happened, naming the
specific report, company, or official] and why it moves stock prices." Name
the source when citing a figure (e.g. "the Labor Department reported").
Write fewer bullets if fewer headlines support one — never invent a driver.
If no headline above explains today's move, say so in one sentence instead
of the bullet list.

HARD RULES:
1. NO markdown # or ## headings. Never write "Market Overview" or section titles.
2. After the optional opening sentence, put **Key drivers** on its own line, then the bullets.
3. Each bullet MUST start with "- **Label:**" on its own line.
4. Never state an index level or price that isn't in VERIFIED MARKET DATA above.
   Macro figures quoted from the headlines (jobs numbers, CPI, rates, EPS),
   with their source, are exactly what you should cite.
5. Under 120 words. No date line. No meta-commentary.

Write the section content now:"""
    return ollama_generate(prompt, NARRATION_TEMPERATURE).strip()


def narrate_qualitative(
    section: dict,
    api_context: dict,
    search_blob: str,
) -> str:
    """Explain themes and causes without quoting numbers from search."""
    api_block = format_api_data_for_prompt(api_context)
    context_section = (
        f"{api_block}\n\n"
        if api_block
        else "VERIFIED MARKET DATA: unavailable for context.\n\n"
    )
    prompt = f"""You are writing a section for a financial dashboard website that explains the market to visitors who are new to investing.

Write in a neutral editorial voice. Do not address the reader as "you" or say "let's."

Section: {section['title']}

{_prompt_date_block(section)}
{_prompt_format_block(section)}
Focus:
{section['narration_focus']}

{context_section}You are given today's news headlines with sources and dates:
{search_blob[:4000]}

HARD RULES:
1. VERIFIED MARKET DATA above shows live index direction. Stay consistent with it.
2. Never state an index level or asset price that isn't in VERIFIED MARKET DATA above.
3. If you cite an index move with a percentage, copy ONLY verified change % from the API block. Never write a bare "%". Otherwise use words only (e.g. "sharply lower").
4. Focus on causes and themes. Name the source when citing a figure from the headlines above (e.g. "the Labor Department reported").
5. Use markdown **bold** for key terms. No heading characters.
6. Do not start with the section title.
7. For bullet lists, each item on its own line starting with "- ".
8. Never output formatting instructions or meta-commentary.

Write the section content now:"""
    return ollama_generate(prompt, NARRATION_TEMPERATURE).strip()


# =========================================================
# Pipeline: search-only sections
# =========================================================
def extract_facts(section: dict, search_blob: str) -> dict:
    schema = section.get("extraction_schema", "{}")
    prompt = f"""You are a strict data-extraction assistant. Read the search results and pull out ONLY facts explicitly stated in them.

Output ONLY valid JSON matching this schema. No prose, no preamble, no markdown fences.

Schema:
{schema}

CRITICAL RULES:
1. Use the EXACT top-level field names from the schema. Do not rename fields.
2. ONLY use numbers that are EXPLICITLY WRITTEN in the search results. If a number does not appear verbatim, use null.
3. NEVER estimate, calculate, or infer a number. null is always better than a guess.
4. Copy values exactly as they appear. Do not reformat.
5. For text fields, paraphrase briefly.

Search Results:
{search_blob}

JSON Output:"""
    raw = ollama_generate(prompt, EXTRACTION_TEMPERATURE, json_mode=True)
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if match:
            try:
                return json.loads(match.group(0))
            except json.JSONDecodeError:
                pass
        log.warning(f"Extraction parse failed. Raw head: {raw[:300]}")
        return {"_error": "Could not parse facts.", "_raw": raw[:500]}


def narrate_search_only(section: dict, facts: dict, search_blob: str) -> str:
    prompt = f"""You are writing a section for a financial dashboard website that explains the market to visitors who are new to investing.

Write in a neutral editorial voice. No "you," no "let's," no "we."

Section: {section['title']}

Focus:
{section['narration_focus']}

STRUCTURED FACTS (extracted from search results):
{json.dumps(facts, indent=2)}

RAW SEARCH SNIPPETS (cross-reference facts against these):
{search_blob[:3000]}

HARD RULES:
1. ONLY state numbers that appear in BOTH the structured facts AND the raw snippets. If a fact is null or unverifiable, skip it entirely. Do not guess.
2. If most facts are null, write: "Current data for this section was not available at generation time." Do not pad with filler.
3. Define financial terms on first use.
4. Short paragraphs (2-3 sentences). Bullets where helpful.
5. Markdown **bold** for key terms. No heading characters.
6. No long dash character. Use commas, periods, colons, parentheses.
7. Do not start with the section title.
8. Dashboard tone, not conversational.

Write the section content now:"""
    return ollama_generate(prompt, NARRATION_TEMPERATURE).strip()


# =========================================================
# Section runner
# =========================================================
def run_section(section: dict, tab_api_data: dict) -> dict:
    t0 = time.time()
    sid = section["id"]
    log.info(f"[{sid}] start")

    required_api_keys = section.get("api_keys", [])
    context_keys = section.get("use_tab_api_context", [])
    qualitative_only = section.get("qualitative_only", False)

    # API data subset for this section (only successful fetches)
    def _usable_api_entry(item: dict) -> bool:
        if "error" in item:
            return False
        if item.get("_source") == "kalshi":
            return bool(item.get("items"))
        return True

    section_api = {}
    for key in required_api_keys:
        if key in tab_api_data and _usable_api_entry(tab_api_data[key]):
            section_api[key] = tab_api_data[key]

    api_context = {}
    for key in context_keys:
        if key in tab_api_data and _usable_api_entry(tab_api_data[key]):
            api_context[key] = tab_api_data[key]

    # Search (skipped for API-only sections such as Kalshi)
    if section.get("api_only"):
        search_blob = ""
    else:
        results_by_query = parallel_search(section["queries"])
        if sid == "drivers":
            search_blob = build_drivers_context(results_by_query)
        else:
            search_blob = format_search_results(results_by_query)

    if not search_blob.strip() and not section_api and not api_context:
        return {
            "id": sid,
            "title": section["title"],
            "html": "<p><em>No data available. Check SearXNG and the market API.</em></p>",
            "has_api_data": False,
            "elapsed_sec": round(time.time() - t0, 1),
        }

    try:
        if required_api_keys:
            missing_keys = [k for k in required_api_keys if k not in section_api]
            if section_api:
                log.info(f"[{sid}] API-backed: {list(section_api.keys())}")
                if sid == "sentiment" and "vix" in section_api:
                    narrative_md = narrate_sentiment(
                        section, section_api["vix"], search_blob,
                    )
                elif sid == "trends":
                    narrative_md = narrate_crypto_trends(
                        section, section_api, search_blob,
                        missing_keys=missing_keys or None,
                    )
                elif sid == "snapshot" and "btc" in section_api:
                    narrative_md = narrate_crypto_snapshot(
                        section, section_api,
                        missing_keys=missing_keys or None,
                    )
                elif section.get("api_only") and any(
                    v.get("_source") == "kalshi" for v in section_api.values()
                ):
                    narrative_md = narrate_kalshi(
                        section, section_api, missing_keys=missing_keys or None,
                    )
                else:
                    narrative_md = narrate_with_api(
                        section, section_api, search_blob,
                        missing_keys=missing_keys or None,
                    )
            else:
                log.warning(f"[{sid}] API required but unavailable: {required_api_keys}")
                narrative_md = narrate_api_unavailable(section, search_blob)
        elif qualitative_only:
            if api_context:
                log.info(f"[{sid}] qualitative with API context: {list(api_context.keys())}")
            if sid == "drivers":
                narrative_md = narrate_drivers(section, api_context, search_blob)
            elif sid == "mood":
                narrative_md = narrate_crypto_mood(section, api_context, search_blob)
            else:
                narrative_md = narrate_qualitative(section, api_context, search_blob)
        else:
            facts_raw = extract_facts(section, search_blob)
            facts = normalize_extracted_facts(facts_raw, sid)
            facts = validate_extracted_facts(facts, search_blob)
            if facts_mostly_empty(facts):
                narrative_md = UNAVAILABLE_MSG
            else:
                narrative_md = narrate_search_only(section, facts, search_blob)
    except Exception as e:
        log.error(f"[{sid}] pipeline error: {e}")
        narrative_md = f"*This section encountered an error: {e}*"

    narrative_md = normalize_narrative_dashes(narrative_md)
    narrative_md = clean_narrative_md(
        narrative_md, section, section_api or api_context or None,
    )
    log.info(f"[{sid}] RAW MARKDOWN:\n{narrative_md}")
    narrative_html = markdown.markdown(
        narrative_md, extensions=["extra", "sane_lists"],
    ) if narrative_md.strip() else ""

    data_html = render_section_data_cards(section, section_api)
    if section["id"] == "sentiment":
        html = data_html + narrative_html
    else:
        html = data_html + narrative_html

    html = enhance_section_html(html)

    elapsed = round(time.time() - t0, 1)
    log.info(f"[{sid}] done in {elapsed}s")

    return {
        "id": sid,
        "title": section["title"],
        "html": html,
        "has_api_data": bool(section_api or api_context),
        "elapsed_sec": elapsed,
    }


# =========================================================
# Cache (full section output)
# =========================================================
def cache_path(tab: str) -> Path:
    return CACHE_DIR / f"{tab}.json"


def cache_read(tab: str):
    p = cache_path(tab)
    if not p.exists():
        return None
    try:
        data = json.loads(p.read_text())
        if time.time() - data.get("generated_at", 0) > CACHE_TTL_SECONDS:
            return None
        return data
    except Exception:
        return None


def cache_write(tab: str, data: dict):
    CACHE_DIR.mkdir(exist_ok=True)
    cache_path(tab).write_text(json.dumps(data))


# =========================================================
# Flask app
# =========================================================
app = Flask(__name__)


@app.route("/")
def index():
    return render_template(
        "index.html",
        tabs=[(slug, cfg["label"]) for slug, cfg in TABS.items()],
        watchlist_tabs=WATCHLIST_TABS,
    )


@app.route("/api/watchlist/<tab>")
def watchlist(tab):
    if tab not in WATCHLIST_TABS:
        return jsonify({"error": "no watchlist for tab"}), 404
    return jsonify({"tab": tab, "items": fetch_watchlist(tab)})


@app.route("/api/generate/<tab>", methods=["POST"])
def generate(tab):
    if tab not in TABS:
        return jsonify({"error": "unknown tab"}), 404

    force = request.args.get("force") == "1"
    if not force:
        cached = cache_read(tab)
        if cached:
            log.info(f"cache hit: {tab}")
            cached["from_cache"] = True
            if tab in WATCHLIST_TABS:
                cached["watchlist"] = fetch_watchlist(tab)
            return jsonify(cached)

    t0 = time.time()

    # Step 1: fetch verified data (yfinance API or Kalshi public API)
    if tab == "kalshi":
        tab_api_data = fetch_kalshi_data(force=force)
    else:
        tab_api_data = fetch_tab_api_data(tab)

    # Step 2: run sections in parallel
    sections = TABS[tab]["sections"]
    results = [None] * len(sections)
    with ThreadPoolExecutor(max_workers=len(sections)) as ex:
        fmap = {
            ex.submit(run_section, s, tab_api_data): i
            for i, s in enumerate(sections)
        }
        for fut in as_completed(fmap):
            i = fmap[fut]
            try:
                results[i] = fut.result()
            except Exception as e:
                log.error(f"section {i} failed: {e}")
                results[i] = {
                    "id": sections[i]["id"],
                    "title": sections[i]["title"],
                    "html": f"<p><em>Failed: {e}</em></p>",
                    "has_api_data": False,
                    "elapsed_sec": 0,
                }

    payload = {
        "tab": tab,
        "label": TABS[tab]["label"],
        "sections": results,
        "generated_at": time.time(),
        "total_elapsed_sec": round(time.time() - t0, 1),
        "from_cache": False,
    }
    if tab in WATCHLIST_TABS:
        payload["watchlist"] = fetch_watchlist(tab)
    cache_write(tab, payload)
    return jsonify(payload)


@app.route("/health")
def health():
    status = {"flask": "ok"}

    # Ollama
    try:
        r = requests.get(f"{OLLAMA_URL}/api/tags", timeout=3)
        r.raise_for_status()
        models = [m.get("name") for m in r.json().get("models", [])]
        status["ollama"] = {
            "reachable": True,
            "target_model": MODEL,
            "target_pulled": MODEL in models,
            "all_models": models,
        }
    except Exception as e:
        status["ollama"] = {"reachable": False, "error": str(e)}

    # SearXNG
    try:
        r = requests.get(
            f"{SEARXNG_URL}/search",
            params={"q": "test", "format": "json"},
            timeout=5,
        )
        has_json = r.ok and "results" in (
            r.json()
            if r.headers.get("content-type", "").startswith("application/json")
            else {}
        )
        status["searxng"] = {"reachable": r.ok, "json_enabled": has_json}
    except Exception as e:
        status["searxng"] = {"reachable": False, "error": str(e)}

    # Local market API
    try:
        r = requests.get(f"{LOCAL_API_URL}/health", timeout=5)
        status["market_api"] = r.json() if r.ok else {"reachable": False}
    except Exception as e:
        status["market_api"] = {"reachable": False, "error": str(e)}

    # Kalshi public API
    try:
        r = requests.get(
            f"{KALSHI_API_URL}/markets",
            params={"status": "open", "limit": 1},
            timeout=5,
        )
        status["kalshi"] = {
            "reachable": r.ok,
            "markets_returned": len(r.json().get("markets", [])) if r.ok else 0,
        }
    except Exception as e:
        status["kalshi"] = {"reachable": False, "error": str(e)}

    return jsonify(status)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=True)
