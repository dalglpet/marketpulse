"""
Verified market data from Yahoo Finance (via yfinance), fetched in-process.

Everything the dashboard shows as a number comes from here:

  get_quotes(symbols)        live quote + trend stats + sparkline per symbol
  get_history(symbol, rng)   price series for the interactive chart
  search_symbols(text)       ticker lookup for the editable watchlist
  us_market_status()         is the US stock market open right now?

One batched Yahoo request covers every symbol on a tab (about a second), and
results are cached in memory and on disk so a Yahoo hiccup degrades to
slightly stale numbers instead of an empty page.
"""

import json
import logging
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import yfinance as yf

from config import (
    CACHE_DIR,
    HISTORY_TTL_INTRADAY,
    HISTORY_TTL_LONG,
    QUOTE_TTL,
)

log = logging.getLogger(__name__)

NY = ZoneInfo("America/New_York")

# =========================================================
# The tracked universe
# =========================================================
# kind:  index | volatility | macro | sector | stock | crypto
# unit:  usd (a price in dollars) | points (an index level) | percent (a yield)
# blurb: one plain-English line shown in tooltips and the detail drawer.
ASSETS: dict[str, dict] = {
    # ---- US indexes ----
    "^GSPC": {
        "name": "S&P 500", "short": "S&P 500", "kind": "index", "unit": "points",
        "blurb": "Tracks 500 of the largest US companies. When people say "
                 "\"the market was up today\", this is usually what they mean.",
    },
    "^DJI": {
        "name": "Dow Jones Industrial Average", "short": "Dow", "kind": "index",
        "unit": "points",
        "blurb": "30 big, established US companies such as Walmart and "
                 "JPMorgan. The oldest and most quoted index, but narrow.",
    },
    "^IXIC": {
        "name": "Nasdaq Composite", "short": "Nasdaq", "kind": "index",
        "unit": "points",
        "blurb": "Over 3,000 stocks listed on the Nasdaq exchange, heavily "
                 "weighted toward technology. It swings more than the S&P 500.",
    },
    "^RUT": {
        "name": "Russell 2000", "short": "Russell 2000", "kind": "index",
        "unit": "points",
        "blurb": "2,000 smaller US companies. A read on the domestic economy "
                 "and on how much risk investors are willing to take.",
    },
    "^VIX": {
        "name": "VIX Volatility Index", "short": "VIX", "kind": "volatility",
        "unit": "points",
        "blurb": "Wall Street's \"fear gauge\": how big a swing traders expect "
                 "in the S&P 500 over the next month. Higher means more nervous.",
    },
    # ---- Macro backdrop ----
    "^TNX": {
        "name": "10-Year Treasury Yield", "short": "10Y Yield", "kind": "macro",
        "unit": "percent",
        "blurb": "The interest rate the US government pays to borrow for 10 "
                 "years. When it rises, loans get pricier and stocks often feel "
                 "pressure, especially fast-growing companies.",
    },
    "DX-Y.NYB": {
        "name": "US Dollar Index", "short": "US Dollar", "kind": "macro",
        "unit": "points",
        "blurb": "The dollar's strength against a basket of major currencies. "
                 "A stronger dollar can weigh on US companies that sell abroad.",
    },
    "CL=F": {
        "name": "Crude Oil (WTI)", "short": "Crude Oil", "kind": "macro",
        "unit": "usd",
        "blurb": "The US benchmark price for a barrel of oil. It feeds into "
                 "fuel costs, inflation, and energy company profits.",
    },
    "GC=F": {
        "name": "Gold", "short": "Gold", "kind": "macro", "unit": "usd",
        "blurb": "Price of an ounce of gold. Investors often buy it when they "
                 "are worried, so it is watched as a \"safe haven\" signal.",
    },
    # ---- The 11 S&P 500 sectors (SPDR ETFs) ----
    "XLK": {
        "name": "Technology", "short": "Tech", "kind": "sector", "unit": "usd",
        "style": "growth",
        "blurb": "Software, chips and hardware makers such as Apple, "
                 "Microsoft and Nvidia. The largest sector in the S&P 500.",
    },
    "XLF": {
        "name": "Financials", "short": "Financials", "kind": "sector",
        "unit": "usd", "style": "cyclical",
        "blurb": "Banks, insurers and payment companies. They tend to do "
                 "well when the economy is growing and interest rates are higher.",
    },
    "XLE": {
        "name": "Energy", "short": "Energy", "kind": "sector", "unit": "usd",
        "style": "cyclical",
        "blurb": "Oil and gas producers such as Exxon and Chevron. Moves "
                 "closely with the price of crude oil.",
    },
    "XLV": {
        "name": "Health Care", "short": "Health Care", "kind": "sector",
        "unit": "usd", "style": "defensive",
        "blurb": "Drug makers, insurers and medical device companies. People "
                 "need care in any economy, so it is seen as defensive.",
    },
    "XLI": {
        "name": "Industrials", "short": "Industrials", "kind": "sector",
        "unit": "usd", "style": "cyclical",
        "blurb": "Manufacturers, airlines, railroads and defense contractors. "
                 "A barometer of business activity.",
    },
    "XLP": {
        "name": "Consumer Staples", "short": "Staples", "kind": "sector",
        "unit": "usd", "style": "defensive",
        "blurb": "Everyday essentials: groceries, household goods, drinks. "
                 "Steady demand makes it a classic defensive sector.",
    },
    "XLY": {
        "name": "Consumer Discretionary", "short": "Discretionary",
        "kind": "sector", "unit": "usd", "style": "growth",
        "blurb": "Things people buy when they feel confident: cars, travel, "
                 "restaurants, online shopping. Amazon and Tesla dominate it.",
    },
    "XLU": {
        "name": "Utilities", "short": "Utilities", "kind": "sector",
        "unit": "usd", "style": "defensive",
        "blurb": "Electric, gas and water companies. Slow and steady with "
                 "reliable dividends; investors hide here when nervous.",
    },
    "XLRE": {
        "name": "Real Estate", "short": "Real Estate", "kind": "sector",
        "unit": "usd", "style": "rate-sensitive",
        "blurb": "Companies that own property such as offices, warehouses and "
                 "cell towers. Very sensitive to interest rates.",
    },
    "XLB": {
        "name": "Materials", "short": "Materials", "kind": "sector",
        "unit": "usd", "style": "cyclical",
        "blurb": "Chemicals, metals, mining and packaging. Rises and falls "
                 "with global construction and manufacturing demand.",
    },
    "XLC": {
        "name": "Communication Services", "short": "Communication",
        "kind": "sector", "unit": "usd", "style": "growth",
        "blurb": "Internet, media and telecom: Alphabet, Meta, Netflix, "
                 "Verizon. Part growth stocks, part steady phone companies.",
    },
    # ---- Mega-cap stocks ----
    "AAPL": {"name": "Apple", "short": "AAPL", "kind": "stock", "unit": "usd",
             "blurb": "iPhone, Mac and services. One of the most valuable "
                      "companies in the world."},
    "MSFT": {"name": "Microsoft", "short": "MSFT", "kind": "stock", "unit": "usd",
             "blurb": "Windows, Office and the Azure cloud. A major AI investor."},
    "NVDA": {"name": "NVIDIA", "short": "NVDA", "kind": "stock", "unit": "usd",
             "blurb": "Designs the chips that power most AI systems. A "
                      "bellwether for the whole AI trade."},
    "GOOGL": {"name": "Alphabet", "short": "GOOGL", "kind": "stock", "unit": "usd",
              "blurb": "Parent of Google and YouTube. Earns most of its money "
                       "from advertising."},
    "AMZN": {"name": "Amazon", "short": "AMZN", "kind": "stock", "unit": "usd",
             "blurb": "Online retail plus AWS, the largest cloud computing "
                      "business."},
    "META": {"name": "Meta Platforms", "short": "META", "kind": "stock",
             "unit": "usd",
             "blurb": "Facebook, Instagram and WhatsApp. Almost all revenue "
                      "comes from ads."},
    "TSLA": {"name": "Tesla", "short": "TSLA", "kind": "stock", "unit": "usd",
             "blurb": "Electric vehicles and energy storage. Known for large "
                      "price swings."},
    # ---- Crypto ----
    "BTC-USD": {"name": "Bitcoin", "short": "BTC", "kind": "crypto", "unit": "usd",
                "blurb": "The first and largest cryptocurrency. It sets the "
                         "tone for the entire crypto market."},
    "ETH-USD": {"name": "Ethereum", "short": "ETH", "kind": "crypto", "unit": "usd",
                "blurb": "The second-largest coin and the main platform for "
                         "apps, stablecoins and NFTs built on blockchains."},
    "SOL-USD": {"name": "Solana", "short": "SOL", "kind": "crypto", "unit": "usd",
                "blurb": "A fast, low-fee blockchain that competes with "
                         "Ethereum. Popular for trading and memecoins."},
    "XRP-USD": {"name": "XRP", "short": "XRP", "kind": "crypto", "unit": "usd",
                "blurb": "A token built for moving money between banks and "
                         "across borders."},
    "BNB-USD": {"name": "BNB", "short": "BNB", "kind": "crypto", "unit": "usd",
                "blurb": "The token of Binance, the largest crypto exchange, "
                         "and its BNB Chain network."},
    "ADA-USD": {"name": "Cardano", "short": "ADA", "kind": "crypto", "unit": "usd",
                "blurb": "A research-driven blockchain platform and long-time "
                         "Ethereum competitor."},
    "DOGE-USD": {"name": "Dogecoin", "short": "DOGE", "kind": "crypto",
                 "unit": "usd",
                 "blurb": "The original memecoin. It moves mostly on social "
                          "media buzz, so it is a gauge of speculative mood."},
    "AVAX-USD": {"name": "Avalanche", "short": "AVAX", "kind": "crypto",
                 "unit": "usd",
                 "blurb": "A blockchain platform focused on speed and on "
                          "custom networks for businesses."},
}

GROUPS: dict[str, list[str]] = {
    "indices": ["^GSPC", "^DJI", "^IXIC", "^RUT"],
    "volatility": ["^VIX"],
    "macro": ["^TNX", "DX-Y.NYB", "CL=F", "GC=F"],
    "sectors": ["XLK", "XLF", "XLE", "XLV", "XLI", "XLP", "XLY", "XLU",
                "XLRE", "XLB", "XLC"],
    "megacaps": ["AAPL", "MSFT", "NVDA", "GOOGL", "AMZN", "META", "TSLA"],
    "crypto_majors": ["BTC-USD", "ETH-USD"],
    "crypto_alts": ["SOL-USD", "XRP-USD", "BNB-USD", "ADA-USD", "DOGE-USD",
                    "AVAX-USD"],
}

TAB_GROUPS: dict[str, list[str]] = {
    "stocks": ["indices", "volatility", "macro", "sectors", "megacaps"],
    "crypto": ["crypto_majors", "crypto_alts"],
}

DEFAULT_WATCHLIST: dict[str, list[str]] = {
    "stocks": ["AAPL", "NVDA", "MSFT", "GOOGL", "AMZN", "META", "TSLA"],
    "crypto": ["BTC-USD", "ETH-USD", "SOL-USD", "XRP-USD", "BNB-USD"],
}

MAX_SYMBOLS_PER_REQUEST = 40
SYMBOL_RE = re.compile(r"^[A-Z0-9^][A-Z0-9.\-=^]{0,14}$")

HISTORY_RANGES = ("1d", "1w", "1m", "6m", "1y", "5y")


def tab_symbols(tab: str) -> list[str]:
    out: list[str] = []
    for group in TAB_GROUPS.get(tab, []):
        out.extend(GROUPS[group])
    return out


def normalize_symbol(raw: str) -> str | None:
    """Return a safe, upper-cased Yahoo symbol, or None if it looks wrong."""
    if not isinstance(raw, str):
        return None
    sym = raw.strip().upper()
    return sym if SYMBOL_RE.match(sym) else None


def is_crypto(symbol: str) -> bool:
    meta = ASSETS.get(symbol)
    if meta:
        return meta["kind"] == "crypto"
    return symbol.endswith("-USD")


# =========================================================
# Small helpers
# =========================================================
_download_lock = threading.Lock()   # yf.download shares global state
_cache_lock = threading.Lock()
_quote_cache: dict[str, dict] = {}   # symbol -> quote (has "_fetched")
_history_cache: dict[tuple[str, str], tuple[float, dict]] = {}
_search_cache: dict[str, list[dict]] = {}
_names: dict[str, str] = {}          # names learned from symbol search

_QUOTES_FILE = CACHE_DIR / "quotes.json"
_NAMES_FILE = CACHE_DIR / "symbol_names.json"


def _write_json(path, payload) -> None:
    """Atomic JSON write so a crash never leaves a half-written cache file."""
    try:
        CACHE_DIR.mkdir(exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload))
        tmp.replace(path)
    except OSError as e:
        log.warning("cache write failed for %s: %s", path.name, e)


def _read_json(path, default):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return default


def _load_disk_caches() -> None:
    quotes = _read_json(_QUOTES_FILE, {})
    if isinstance(quotes, dict):
        for sym, q in quotes.items():
            if isinstance(q, dict) and SYMBOL_RE.match(str(sym)):
                _quote_cache[sym] = q
    names = _read_json(_NAMES_FILE, {})
    if isinstance(names, dict):
        for sym, name in names.items():
            if SYMBOL_RE.match(str(sym)) and isinstance(name, str):
                _names[sym] = name[:80]


_load_disk_caches()


def _f(val) -> float | None:
    """Plain float from a pandas/numpy scalar; None for NaN or junk."""
    try:
        if hasattr(val, "item"):
            val = val.item()
        out = float(val)
    except (TypeError, ValueError):
        return None
    if out != out or out in (float("inf"), float("-inf")):
        return None
    return out


def _round_price(val: float | None) -> float | None:
    if val is None:
        return None
    mag = abs(val)
    if mag >= 1:
        return round(val, 2)
    if mag >= 0.01:
        return round(val, 4)
    return round(val, 6)


def _pct(now: float | None, then: float | None) -> float | None:
    if now is None or then is None or then == 0:
        return None
    return round((now - then) / then * 100, 2)


def _sub_frame(df, symbol: str):
    """Pull one ticker's OHLCV frame out of a (possibly multi-ticker) download."""
    if df is None or df.empty:
        return None
    cols = df.columns
    try:
        if getattr(cols, "nlevels", 1) > 1:
            level0 = cols.get_level_values(0)
            if symbol in level0:
                sub = df[symbol]
            elif symbol in cols.get_level_values(1):
                sub = df.xs(symbol, axis=1, level=1)
            else:
                return None
        else:
            sub = df
        sub = sub.dropna(subset=["Close"])
        return sub if not sub.empty else None
    except (KeyError, ValueError):
        return None


def _download(symbols: list[str], *, period: str, interval: str):
    with _download_lock:
        return yf.download(
            symbols,
            period=period,
            interval=interval,
            group_by="ticker",
            progress=False,
            auto_adjust=True,
            threads=True,
        )


# =========================================================
# Quotes
# =========================================================
def _asset_meta(symbol: str) -> dict:
    meta = ASSETS.get(symbol)
    if meta:
        return meta
    crypto = symbol.endswith("-USD")
    return {
        "name": _names.get(symbol, symbol),
        "short": symbol.replace("-USD", "") if crypto else symbol,
        "kind": "crypto" if crypto else "stock",
        "unit": "usd",
        "blurb": "",
    }


# ---------------------------------------------------------
# Runs and records, computed from the year of daily closes
# ---------------------------------------------------------
# A "since" claim is only worth making when it reaches back about a month.
NOTABLE_SESSIONS = 20
RECENT_SESSIONS = 5


def _run_lengths(closes: list[float]) -> tuple[int, int]:
    """(current run, the run it replaced) of same-direction closes.

    Signed by direction: (+4, -2) means four gains in a row, which followed
    two declines. A flat close ends a run.
    """
    signs = [
        1 if b > a else -1 if b < a else 0 for a, b in zip(closes, closes[1:])
    ]

    def run_ending_at(end: int) -> tuple[int, int]:
        sign, i = signs[end], end
        while i >= 0 and signs[i] == sign:
            i -= 1
        return sign * (end - i), i

    if not signs or signs[-1] == 0:
        return 0, 0
    current, before = run_ending_at(len(signs) - 1)
    previous = run_ending_at(before)[0] if before >= 0 and signs[before] != 0 else 0
    return current, previous


def _day_record(closes: list[float], dates: list[str]) -> dict | None:
    """The latest one-day move, if it is the biggest in about a month or more.

    {"dir": "up"|"down", "since": "YYYY-MM-DD"|None, "sessions": n}; `since`
    is the last session with a move at least as large in the same direction
    (None when there is none in the year of data).
    """
    if len(closes) < 2 * NOTABLE_SESSIONS or len(dates) != len(closes):
        return None
    changes = [(b - a) / a * 100 if a else 0.0 for a, b in zip(closes, closes[1:])]
    today = changes[-1]
    if abs(today) < 0.05:
        return None
    last = len(changes) - 1
    for j in range(last - 1, -1, -1):
        if (today > 0 and changes[j] >= today) or (today < 0 and changes[j] <= today):
            sessions = last - j
            if sessions < NOTABLE_SESSIONS:
                return None
            # changes[j] is the move into closes[j + 1]
            return {"dir": "up" if today > 0 else "down", "since": dates[j + 1],
                    "sessions": sessions}
    if len(changes) < 200:      # not enough history to say "in the past year"
        return None
    return {"dir": "up" if today > 0 else "down", "since": None, "sessions": last}


def _close_record(price: float, prior: list[float], prior_dates: list[str]) -> dict | None:
    """Whether `price` is the highest or lowest close in about a month or more.

    {"kind": "high"|"low", "since": "YYYY-MM-DD"|None, "sessions": n}; `since`
    is the last session that closed at least as high (or as low).
    """
    if len(prior) < 2 * NOTABLE_SESSIONS or len(prior) != len(prior_dates):
        return None
    window = prior[-NOTABLE_SESSIONS:]
    if price > max(window):
        kind = "high"
    elif price < min(window):
        kind = "low"
    else:
        return None
    for j in range(len(prior) - 1, -1, -1):
        if (kind == "high" and prior[j] >= price) or (kind == "low" and prior[j] <= price):
            return {"kind": kind, "since": prior_dates[j], "sessions": len(prior) - j}
    if len(prior) < 200:
        return None
    return {"kind": kind, "since": None, "sessions": len(prior)}


def _recent_sessions(closes: list[float], dates: list[str]) -> list[dict]:
    """The completed sessions before the latest bar, newest first."""
    out = []
    for i in range(len(closes) - 2, 0, -1):
        if len(out) >= RECENT_SESSIONS:
            break
        out.append({
            "date": dates[i],
            "close": _round_price(closes[i]),
            "change_pct": _pct(closes[i], closes[i - 1]),
        })
    return out


def _build_quote(symbol: str, daily, hourly=None) -> dict | None:
    """Turn a year of daily bars (plus optional hourly bars) into one quote."""
    if daily is None or len(daily) < 2:
        return None
    meta = _asset_meta(symbol)
    closes = [c for c in (_f(v) for v in daily["Close"].tolist()) if c is not None]
    if len(closes) < 2:
        return None
    dates = [ts.strftime("%Y-%m-%d") for ts in daily.index]
    if len(dates) != len(closes):
        dates = []

    last = daily.iloc[-1]
    price = closes[-1]
    prev_close = closes[-2]
    basis = "day"

    # Crypto never closes, so "since yesterday's close" is arbitrary. Use the
    # familiar rolling 24-hour change from hourly bars instead.
    if meta["kind"] == "crypto" and hourly is not None and len(hourly) >= 12:
        try:
            idx = hourly.index
            now_ts = idx[-1]
            target = now_ts - timedelta(hours=24)
            earlier = hourly[idx <= target]
            live = _f(hourly["Close"].iloc[-1])
            if live is not None and not earlier.empty:
                then = _f(earlier["Close"].iloc[-1])
                if then:
                    price, prev_close, basis = live, then, "24h"
        except Exception as e:  # hourly is a nice-to-have
            log.debug("hourly basis failed for %s: %s", symbol, e)

    highs = [h for h in (_f(v) for v in daily["High"].tolist()) if h is not None]
    lows = [lo for lo in (_f(v) for v in daily["Low"].tolist()) if lo is not None]
    high_52w = max(highs + [price]) if highs else price
    low_52w = min(lows + [price]) if lows else price
    span = high_52w - low_52w

    def back(n: int) -> float | None:
        return closes[-1 - n] if len(closes) > n else None

    week_n, month_n = (7, 30) if meta["kind"] == "crypto" else (5, 21)

    # Year-to-date: last close of the previous calendar year.
    ytd_base = None
    try:
        last_year = daily.index[-1].year - 1
        prior = daily[daily.index.year == last_year]
        if not prior.empty:
            ytd_base = _f(prior["Close"].iloc[-1])
    except Exception:
        ytd_base = None

    volumes = [v for v in (_f(v) for v in daily["Volume"].tolist()) if v]
    avg_volume = (
        sum(volumes[-21:-1]) / len(volumes[-21:-1]) if len(volumes) > 5 else None
    )

    spark = closes[-30:]
    spark[-1] = price

    # Runs and records. Crypto's last daily bar is the day still in progress,
    # so its run counts completed days only; everything else counts the
    # latest session.
    streak = streak_prev = 0
    day_record = close_record = None
    recent: list[dict] = []
    try:
        if dates:
            crypto = meta["kind"] == "crypto"
            streak, streak_prev = _run_lengths(closes[:-1] if crypto else closes)
            if not crypto and meta["unit"] != "percent":
                day_record = _day_record(closes, dates)
            close_record = _close_record(price, closes[:-1], dates[:-1])
            recent = _recent_sessions(closes, dates)
    except Exception as e:  # context only; never lose the quote over it
        log.debug("history stats failed for %s: %s", symbol, e)

    session = daily.index[-1]
    return {
        "symbol": symbol,
        "name": meta["name"],
        "short": meta["short"],
        "kind": meta["kind"],
        "unit": meta["unit"],
        "style": meta.get("style"),
        "blurb": meta.get("blurb", ""),
        "price": _round_price(price),
        "prev_close": _round_price(prev_close),
        "change": _round_price(price - prev_close),
        "change_pct": _pct(price, prev_close),
        "change_basis": basis,
        "open": _round_price(_f(last["Open"])),
        "day_high": _round_price(_f(last["High"])),
        "day_low": _round_price(_f(last["Low"])),
        "volume": int(_f(last["Volume"]) or 0) or None,
        "avg_volume": int(avg_volume) if avg_volume else None,
        "change_week_pct": _pct(price, back(week_n)),
        "change_month_pct": _pct(price, back(month_n)),
        "change_ytd_pct": _pct(price, ytd_base),
        "change_year_pct": _pct(price, closes[0]),
        "high_52w": _round_price(high_52w),
        "low_52w": _round_price(low_52w),
        "off_high_pct": _pct(price, high_52w),
        "range_pos": round((price - low_52w) / span, 3) if span > 0 else 0.5,
        "spark": [_round_price(c) for c in spark],
        "streak": streak,
        "streak_prev": streak_prev,
        "day_record": day_record,
        "close_record": close_record,
        "recent": recent,
        "session_date": session.strftime("%Y-%m-%d"),
        "_fetched": time.time(),
    }


def _fetch_quotes(symbols: list[str]) -> dict[str, dict]:
    """One batched Yahoo call for daily bars (+ one hourly call for crypto)."""
    out: dict[str, dict] = {}
    if not symbols:
        return out
    t0 = time.time()
    try:
        daily = _download(symbols, period="1y", interval="1d")
    except Exception as e:
        log.warning("daily download failed: %s", e)
        return out

    hourly = None
    coins = [s for s in symbols if is_crypto(s)]
    if coins:
        try:
            hourly = _download(coins, period="2d", interval="60m")
        except Exception as e:
            log.warning("hourly crypto download failed: %s", e)

    for sym in symbols:
        try:
            quote = _build_quote(
                sym,
                _sub_frame(daily, sym),
                _sub_frame(hourly, sym) if hourly is not None else None,
            )
        except Exception as e:
            log.warning("quote build failed for %s: %s", sym, e)
            quote = None
        if quote:
            out[sym] = quote
    log.info(
        "quotes: %d/%d symbols in %.1fs", len(out), len(symbols), time.time() - t0,
    )
    return out


def get_quotes(symbols: list[str], *, max_age: float = QUOTE_TTL) -> dict[str, dict]:
    """Quotes for the given symbols. Unknown or failed symbols are omitted.

    Each quote carries "stale": True when Yahoo could not be reached and the
    number is older than `max_age`.
    """
    wanted: list[str] = []
    for raw in symbols:
        sym = normalize_symbol(raw)
        if sym and sym not in wanted:
            wanted.append(sym)
    wanted = wanted[:MAX_SYMBOLS_PER_REQUEST]

    now = time.time()
    with _cache_lock:
        need = [
            s for s in wanted
            if s not in _quote_cache
            or now - _quote_cache[s].get("_fetched", 0) > max_age
        ]

    if need:
        fresh = _fetch_quotes(need)
        if fresh:
            with _cache_lock:
                _quote_cache.update(fresh)
                snapshot = dict(_quote_cache)
            _write_json(_QUOTES_FILE, snapshot)

    result: dict[str, dict] = {}
    now = time.time()
    with _cache_lock:
        for sym in wanted:
            cached = _quote_cache.get(sym)
            if not cached:
                continue
            quote = {k: v for k, v in cached.items() if not k.startswith("_")}
            age = now - cached.get("_fetched", 0)
            quote["age_sec"] = int(age)
            quote["stale"] = age > max(max_age * 3, 600)
            result[sym] = quote
    return result


# =========================================================
# History (interactive chart)
# =========================================================
def _history_plan(symbol: str, rng: str) -> tuple[str, str, int | None]:
    """(period, interval, keep_last_hours) for a chart range."""
    crypto = is_crypto(symbol)
    if rng == "1d":
        return ("2d", "15m", 24) if crypto else ("1d", "5m", None)
    if rng == "1w":
        return ("7d", "1h", None) if crypto else ("5d", "30m", None)
    if rng == "1m":
        return ("1mo", "1h", None)
    if rng == "6m":
        return ("6mo", "1d", None)
    if rng == "1y":
        return ("1y", "1d", None)
    return ("5y", "1wk", None)


def _thin(points: list[list[float]], limit: int = 320) -> list[list[float]]:
    """Downsample evenly, always keeping the first and last point."""
    if len(points) <= limit:
        return points
    step = (len(points) - 1) / (limit - 1)
    return [points[round(i * step)] for i in range(limit)]


def get_history(symbol: str, rng: str) -> dict | None:
    sym = normalize_symbol(symbol)
    if not sym or rng not in HISTORY_RANGES:
        return None

    key = (sym, rng)
    ttl = HISTORY_TTL_INTRADAY if rng in ("1d", "1w") else HISTORY_TTL_LONG
    now = time.time()
    with _cache_lock:
        hit = _history_cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]

    period, interval, keep_hours = _history_plan(sym, rng)
    try:
        frame = yf.Ticker(sym).history(
            period=period, interval=interval, auto_adjust=True,
        )
    except Exception as e:
        log.warning("history failed for %s %s: %s", sym, rng, e)
        frame = None

    if frame is None or frame.empty:
        return hit[1] if hit else None

    frame = frame.dropna(subset=["Close"])
    if keep_hours and len(frame):
        cutoff = frame.index[-1] - timedelta(hours=keep_hours)
        frame = frame[frame.index >= cutoff]

    points: list[list[float]] = []
    for ts, close in zip(frame.index, frame["Close"].tolist()):
        val = _f(close)
        if val is None:
            continue
        points.append([int(ts.timestamp() * 1000), _round_price(val)])
    if len(points) < 2:
        return hit[1] if hit else None
    points = _thin(points)

    # The 1D stock chart is drawn against yesterday's close (the number the
    # daily % change is measured from); every other range starts at its
    # own first point.
    baseline = points[0][1]
    if rng == "1d" and not is_crypto(sym):
        quote = get_quotes([sym]).get(sym)
        if quote and quote.get("prev_close"):
            baseline = quote["prev_close"]

    last = points[-1][1]
    values = [p[1] for p in points]
    meta = _asset_meta(sym)
    payload = {
        "symbol": sym,
        "name": meta["name"],
        "unit": meta["unit"],
        "range": rng,
        "interval": interval,
        "points": points,
        "baseline": baseline,
        "change": _round_price(last - baseline),
        "change_pct": _pct(last, baseline),
        "high": max(values),
        "low": min(values),
    }
    with _cache_lock:
        _history_cache[key] = (now, payload)
        if len(_history_cache) > 400:
            oldest = sorted(_history_cache.items(), key=lambda kv: kv[1][0])[:100]
            for old_key, _ in oldest:
                _history_cache.pop(old_key, None)
    return payload


# =========================================================
# Symbol search (watchlist autocomplete)
# =========================================================
_SEARCHABLE_TYPES = {"EQUITY", "ETF", "INDEX", "CRYPTOCURRENCY"}


def search_symbols(text: str, limit: int = 6) -> list[dict]:
    query = re.sub(r"[^A-Za-z0-9 .&\-^]", "", text or "").strip()[:40]
    if len(query) < 1:
        return []
    key = query.lower()
    with _cache_lock:
        if key in _search_cache:
            return _search_cache[key]

    results: list[dict] = []
    try:
        found = yf.Search(query, max_results=12, news_count=0)
        for item in found.quotes or []:
            if item.get("quoteType") not in _SEARCHABLE_TYPES:
                continue
            sym = normalize_symbol(str(item.get("symbol", "")))
            if not sym:
                continue
            name = str(item.get("shortname") or item.get("longname") or sym)
            results.append({
                "symbol": sym,
                "name": name.strip()[:60],
                "type": str(item.get("quoteType", "")).title(),
                "exchange": str(item.get("exchDisp") or "")[:24],
            })
            if len(results) >= limit:
                break
    except Exception as e:
        log.warning("symbol search failed for %r: %s", query, e)
        return []

    with _cache_lock:
        if len(_search_cache) > 300:
            _search_cache.clear()
        _search_cache[key] = results
        learned = False
        for r in results:
            if r["symbol"] not in ASSETS and _names.get(r["symbol"]) != r["name"]:
                _names[r["symbol"]] = r["name"]
                learned = True
        names_snapshot = dict(_names) if learned else None
    if names_snapshot:
        _write_json(_NAMES_FILE, names_snapshot)
    return results


# =========================================================
# Crypto Fear & Greed Index (alternative.me, free, no key)
# =========================================================
_fng_cache: tuple[float, dict | None] = (0.0, None)


def get_crypto_fear_greed() -> dict | None:
    """{"value": 0-100, "label": "Extreme Fear", "previous": int|None,
    "history": [{"date": "YYYY-MM-DD", "value": int}, ...]} or None.

    `history` holds the readings before today's, newest first.
    """
    global _fng_cache
    now = time.time()
    with _cache_lock:
        ts, cached = _fng_cache
    if now - ts < 1800:
        return cached
    result = cached
    try:
        import requests  # local import keeps this optional source isolated

        resp = requests.get(
            "https://api.alternative.me/fng/", params={"limit": 6}, timeout=6,
        )
        resp.raise_for_status()
        rows = resp.json().get("data") or []
        value = int(rows[0]["value"])
        if 0 <= value <= 100:
            previous = None
            if len(rows) > 1:
                try:
                    previous = int(rows[1]["value"])
                except (KeyError, TypeError, ValueError):
                    previous = None
            label = re.sub(r"[^A-Za-z ]", "", str(rows[0].get("value_classification", "")))
            history = []
            for row in rows[1:]:
                try:
                    reading = int(row["value"])
                    day = datetime.fromtimestamp(int(row["timestamp"]), timezone.utc)
                except (KeyError, TypeError, ValueError, OverflowError, OSError):
                    continue
                if 0 <= reading <= 100:
                    history.append({"date": day.strftime("%Y-%m-%d"), "value": reading})
            result = {"value": value, "label": label[:20], "previous": previous,
                      "history": history}
    except Exception as e:
        log.info("Fear & Greed fetch failed: %s", e)
    with _cache_lock:
        _fng_cache = (now, result)
    return result


# =========================================================
# US market hours
# =========================================================
def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    d = date(year, month, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    d = date(year, month + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _easter(year: int) -> date:
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    g = (8 * b + 13) // 25
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    m = (32 + 2 * e + 2 * i - h - k) % 7
    n = (a + 11 * h + 19 * m) // 433
    month = (h + m - 7 * n + 90) // 25
    day = (h + m - 7 * n + 33 * month + 19) % 32
    return date(year, month, day)


def _observed(d: date) -> date | None:
    if d.weekday() == 5:      # Saturday -> Friday
        return d - timedelta(days=1)
    if d.weekday() == 6:      # Sunday -> Monday
        return d + timedelta(days=1)
    return d


def nyse_holidays(year: int) -> dict[date, str]:
    days: dict[date, str] = {}

    def add(d: date | None, name: str) -> None:
        if d:
            days[d] = name

    new_year = date(year, 1, 1)
    # NYSE does not close on Friday when New Year's Day falls on a Saturday.
    add(None if new_year.weekday() == 5 else _observed(new_year), "New Year's Day")
    add(_nth_weekday(year, 1, 0, 3), "Martin Luther King Jr. Day")
    add(_nth_weekday(year, 2, 0, 3), "Presidents' Day")
    add(_easter(year) - timedelta(days=2), "Good Friday")
    add(_last_weekday(year, 5, 0), "Memorial Day")
    add(_observed(date(year, 6, 19)), "Juneteenth")
    add(_observed(date(year, 7, 4)), "Independence Day")
    add(_nth_weekday(year, 9, 0, 1), "Labor Day")
    add(_nth_weekday(year, 11, 3, 4), "Thanksgiving")
    add(_observed(date(year, 12, 25)), "Christmas")
    return days


def _is_trading_day(d: date) -> bool:
    return d.weekday() < 5 and d not in nyse_holidays(d.year)


def us_market_status(now: datetime | None = None) -> dict:
    """Regular-hours status of the US stock market (NYSE/Nasdaq)."""
    now = (now or datetime.now(timezone.utc)).astimezone(NY)
    today = now.date()
    open_t = now.replace(hour=9, minute=30, second=0, microsecond=0)
    close_t = now.replace(hour=16, minute=0, second=0, microsecond=0)

    def next_open_after(d: date) -> datetime:
        d += timedelta(days=1)
        while not _is_trading_day(d):
            d += timedelta(days=1)
        return datetime(d.year, d.month, d.day, 9, 30, tzinfo=NY)

    holiday = nyse_holidays(today.year).get(today)
    if _is_trading_day(today):
        if now < open_t:
            state, label, change = "pre", "Pre-market", open_t
        elif now < close_t:
            state, label, change = "open", "Market open", close_t
        else:
            state, label, change = "closed", "Market closed", next_open_after(today)
    else:
        state, label, change = "closed", "Market closed", next_open_after(today)

    if state == "closed" and holiday:
        reason = holiday
    elif state == "closed" and today.weekday() >= 5:
        reason = "weekend"
    elif state == "closed":
        reason = "after hours"
    else:
        reason = ""

    return {
        "state": state,
        "label": label,
        "reason": reason,
        "next_change_ts": int(change.timestamp()),
        "next_change_kind": "closes" if state == "open" else "opens",
        "today": today.isoformat(),
        "weekday": now.strftime("%A"),
    }


def describe_session(session_date: str, status: dict | None = None) -> str:
    """Plain-English label for the trading session the stock numbers are from."""
    status = status or us_market_status()
    try:
        session = datetime.strptime(session_date, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return "the most recent trading session"
    pretty = f"{session.strftime('%A, %B')} {session.day}, {session.year}"
    today = date.fromisoformat(status["today"])
    if session == today:
        if status["state"] == "open":
            return f"{pretty} (today; the session is still in progress)"
        return f"{pretty} (today's session)"
    if status["reason"] == "weekend":
        return (
            f"{pretty} (the most recent session; US markets are closed "
            f"for the weekend)"
        )
    if status["state"] == "pre":
        return f"{pretty} (the previous session; today's has not opened yet)"
    return f"{pretty} (the most recent completed session)"
