"""
Quote API: a local microservice that wraps yfinance.

Endpoints:
  GET /quote/{ticker}          Single ticker quote
  GET /quotes?tickers=A,B,C    Bulk quotes (comma-separated)
  GET /health                  Service health check

Ticker format uses Yahoo Finance symbols:
  Stocks:  AAPL, MSFT, TSLA
  Indices: ^GSPC (S&P 500), ^DJI (Dow), ^IXIC (Nasdaq), ^VIX
  Crypto:  BTC-USD, ETH-USD, SOL-USD

Run:
  uvicorn main:app --port 8100
"""

import logging
import time

import yfinance as yf
from fastapi import FastAPI, HTTPException

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
log = logging.getLogger(__name__)

app = FastAPI(title="Quote API", version="1.0.0")


def get_quote(ticker: str) -> dict:
    """Fetch a single ticker quote from Yahoo Finance via yfinance.

    Uses fast_info for speed. Falls back to history() if fast_info
    has missing fields (common with some index tickers).
    """
    t0 = time.time()
    stock = yf.Ticker(ticker)

    try:
        fi = stock.fast_info
        price = fi.last_price
        prev = fi.previous_close
        day_open = fi.open
        high = fi.day_high
        low = fi.day_low
        volume = fi.last_volume
    except Exception as e:
        log.warning(f"fast_info failed for {ticker}, falling back to history(): {e}")
        price = prev = day_open = high = low = volume = None

    # Fallback: use history() if fast_info returned None for key fields
    if price is None or prev is None:
        try:
            hist = stock.history(period="5d")
            if not hist.empty:
                latest = hist.iloc[-1]
                price = float(latest["Close"])
                day_open = float(latest["Open"])
                high = float(latest["High"])
                low = float(latest["Low"])
                volume = int(latest["Volume"])
                if len(hist) >= 2:
                    prev = float(hist.iloc[-2]["Close"])
        except Exception as e:
            log.error(f"history() also failed for {ticker}: {e}")

    # Calculate change
    change = None
    change_pct = None
    if price is not None and prev is not None and prev != 0:
        change = round(price - prev, 2)
        change_pct = round((price - prev) / prev * 100, 2)

    elapsed = round(time.time() - t0, 2)
    log.info(f"{ticker}: price={price}, change_pct={change_pct}, elapsed={elapsed}s")

    return {
        "symbol": ticker.upper(),
        "price": round(price, 2) if price is not None else None,
        "previous_close": round(prev, 2) if prev is not None else None,
        "change": change,
        "change_pct": change_pct,
        "open": round(day_open, 2) if day_open is not None else None,
        "day_high": round(high, 2) if high is not None else None,
        "day_low": round(low, 2) if low is not None else None,
        "volume": volume,
        "fetch_time_sec": elapsed,
    }


@app.get("/quote/{ticker}")
def single_quote(ticker: str):
    """Get a quote for a single ticker."""
    try:
        return get_quote(ticker)
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to fetch {ticker}: {e}")


@app.get("/quotes")
def bulk_quotes(tickers: str):
    """Get quotes for multiple tickers (comma-separated).

    Example: /quotes?tickers=^GSPC,^DJI,^IXIC,^VIX

    Returns a dict keyed by ticker symbol.
    """
    result = {}
    for t in tickers.split(","):
        t = t.strip()
        if not t:
            continue
        try:
            result[t] = get_quote(t)
        except Exception as e:
            log.error(f"Bulk quote failed for {t}: {e}")
            result[t] = {"symbol": t.upper(), "error": str(e)}
    return result


@app.get("/health")
def health():
    """Quick check that yfinance is working."""
    try:
        test = yf.Ticker("AAPL")
        price = test.fast_info.last_price
        return {
            "status": "ok",
            "test_ticker": "AAPL",
            "test_price": price,
        }
    except Exception as e:
        return {"status": "error", "detail": str(e)}
