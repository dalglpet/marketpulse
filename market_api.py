"""
Optional standalone market-data API.

Market Pulse no longer needs this server: app.py now reads Yahoo Finance
directly through market_data.py, so `python app.py` is the only command you
have to run.

This file is kept for anyone who wants the same verified quotes as a small
JSON API for other projects:

    uvicorn market_api:app --port 8000

    GET /quote/AAPL
    GET /quotes?tickers=^GSPC,^DJI,BTC-USD
    GET /history/AAPL?range=1m
    GET /health
"""

from fastapi import FastAPI, HTTPException

import market_data as md

app = FastAPI(title="Market Pulse data API", docs_url=None, redoc_url=None)


def _clean(tickers: list[str]) -> list[str]:
    symbols = [md.normalize_symbol(t) for t in tickers]
    return [s for s in symbols if s][: md.MAX_SYMBOLS_PER_REQUEST]


@app.get("/")
def root():
    return {
        "service": "Market Pulse data API",
        "status": "running",
        "ui": "http://127.0.0.1:5000",
        "endpoints": {
            "health": "/health",
            "quote": "/quote/{ticker}",
            "quotes": "/quotes?tickers=^GSPC,^DJI,AAPL",
            "history": "/history/{ticker}?range=1d|1w|1m|6m|1y|5y",
        },
    }


@app.get("/quote/{ticker}")
def quote(ticker: str):
    symbols = _clean([ticker])
    if not symbols:
        raise HTTPException(status_code=400, detail="Invalid ticker symbol")
    data = md.get_quotes(symbols).get(symbols[0])
    if not data:
        raise HTTPException(status_code=404, detail="No data for that ticker")
    return data


@app.get("/quotes")
def quotes(tickers: str):
    symbols = _clean(tickers.split(","))
    if not symbols:
        raise HTTPException(status_code=400, detail="No valid ticker symbols")
    return md.get_quotes(symbols)


@app.get("/history/{ticker}")
def history(ticker: str, range: str = "1m"):
    symbols = _clean([ticker])
    if not symbols or range not in md.HISTORY_RANGES:
        raise HTTPException(status_code=400, detail="Invalid ticker or range")
    data = md.get_history(symbols[0], range)
    if not data:
        raise HTTPException(status_code=404, detail="No history for that ticker")
    return data


@app.get("/health")
def health():
    data = md.get_quotes(["AAPL"]).get("AAPL")
    if not data:
        return {"status": "error", "detail": "Yahoo Finance returned no data"}
    return {
        "status": "ok",
        "test_ticker": "AAPL",
        "test_price": data["price"],
        "stale": data["stale"],
    }
