"""
Local market data API powered by yfinance.

Run alongside Market Pulse:
    uvicorn market_api:app --port 8000

Yahoo Finance tickers:
    Indices:  ^GSPC (S&P 500), ^DJI (Dow), ^IXIC (Nasdaq), ^VIX
    Crypto:   BTC-USD, ETH-USD
    Stocks:   AAPL, MSFT, TSLA, etc.
"""

import logging
import time

import yfinance as yf
from fastapi import FastAPI, HTTPException
from yfinance.data import YfData

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger(__name__)

# Yahoo blocks the default yfinance user agent on some endpoints.
YfData.user_agent_headers = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36"
    )
}

app = FastAPI(title="Market Data API")

QUOTE_DELAY_SEC = 0.75
MAX_RETRIES = 3
RETRY_BACKOFF_SEC = 2.0


def _scalar(val):
    """Extract a float from a scalar or single-element Series."""
    if hasattr(val, "item"):
        return val.item()
    return float(val)


def _quote_from_download(ticker: str) -> dict:
    """Fetch quote via yf.download (more reliable than Ticker.fast_info)."""
    hist = yf.download(ticker, period="5d", progress=False, auto_adjust=True)
    if hist.empty:
        raise ValueError(f"No price data for {ticker}")

    latest = hist.iloc[-1]
    price = _scalar(latest["Close"])
    prev = _scalar(hist.iloc[-2]["Close"]) if len(hist) >= 2 else None

    change = round(price - prev, 2) if prev else None
    change_pct = round((price - prev) / prev * 100, 2) if prev else None

    return {
        "symbol": ticker.upper(),
        "price": round(price, 2),
        "previous_close": round(prev, 2) if prev else None,
        "change": change,
        "change_pct": change_pct,
        "open": round(_scalar(latest["Open"]), 2),
        "day_high": round(_scalar(latest["High"]), 2),
        "day_low": round(_scalar(latest["Low"]), 2),
        "volume": int(_scalar(latest["Volume"])),
        "market_cap": None,
    }


def _build_quote_with_retry(ticker: str) -> dict:
    """Retry quote fetch to ride out transient Yahoo rate limits."""
    last_err = None
    for attempt in range(MAX_RETRIES):
        try:
            return _quote_from_download(ticker)
        except Exception as e:
            last_err = e
            if attempt < MAX_RETRIES - 1:
                wait = RETRY_BACKOFF_SEC * (attempt + 1)
                log.warning(
                    f"{ticker}: attempt {attempt + 1}/{MAX_RETRIES} failed ({e}), "
                    f"retrying in {wait}s"
                )
                time.sleep(wait)
    raise last_err


@app.get("/")
def root():
    """Landing page for browsers — the Market Pulse UI runs on port 5000."""
    return {
        "service": "Market Pulse data API",
        "status": "running",
        "ui": "http://127.0.0.1:5000",
        "endpoints": {
            "health": "/health",
            "quote": "/quote/{ticker}",
            "quotes": "/quotes?tickers=^GSPC,^DJI,AAPL",
        },
    }


@app.get("/quote/{ticker:path}")
def quote(ticker: str):
    """Single ticker quote. Example: /quote/AAPL or /quote/^GSPC"""
    try:
        return _build_quote_with_retry(ticker)
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/quotes")
def quotes(tickers: str):
    """Bulk quotes. Example: /quotes?tickers=^GSPC,^DJI,^IXIC,^VIX,BTC-USD

    Returns a dict keyed by uppercase symbol. Failed tickers
    get an "error" field instead of price data.
    """
    results = {}
    ticker_list = [t.strip() for t in tickers.split(",") if t.strip()]

    for i, t in enumerate(ticker_list):
        if i > 0:
            time.sleep(QUOTE_DELAY_SEC)
        try:
            results[t.upper()] = _build_quote_with_retry(t)
            log.info(f"{t}: price={results[t.upper()]['price']}")
        except Exception as e:
            log.error(f"{t}: {e}")
            results[t.upper()] = {"symbol": t.upper(), "error": str(e)}
    return results


@app.get("/health")
def health():
    """Quick check that yfinance can reach Yahoo."""
    try:
        hist = yf.download("AAPL", period="2d", progress=False)
        if hist.empty:
            return {"status": "error", "detail": "download returned no rows"}
        price = _scalar(hist["Close"].iloc[-1])
        return {"status": "ok", "test_ticker": "AAPL", "test_price": price}
    except Exception as e:
        return {"status": "error", "detail": str(e)}
