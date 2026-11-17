"""
Market Pulse: a local dashboard that explains today's stock market, crypto
and Kalshi prediction markets in plain English.

Run it with:

    python app.py            then open http://127.0.0.1:5000

How the pieces fit together:

    market_data.py   verified prices and history from Yahoo Finance
    kalshi.py        prediction-market data from Kalshi's public API
    news.py          news search (SearXNG) and safe article fetching
    facts.py         turns the raw numbers into plain, pre-digested facts
    llm.py           talks to the local Ollama model
    briefing.py      facts + news -> written, fact-checked summaries
    factcheck.py     removes any sentence the data does not support
    glossary.py      hand-written beginner definitions
    security.py      request guards and security headers
    app.py           this file: the web routes
"""

import json
import logging
import os
import queue
import threading
import time

import requests
from flask import Flask, Response, jsonify, render_template, request, url_for
from werkzeug.exceptions import HTTPException

import briefing
import facts
import glossary
import kalshi
import llm
import market_data as md
import security
from config import (
    BASE_DIR,
    DEV_RELOAD,
    KALSHI_API_URL,
    MODEL,
    OLLAMA_URL,
    SEARXNG_URL,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logging.getLogger("yfinance").setLevel(logging.CRITICAL)
logging.getLogger("trafilatura").setLevel(logging.ERROR)
logging.getLogger("werkzeug").setLevel(logging.WARNING)
log = logging.getLogger("market_pulse")

app = Flask(__name__)
security.init_security(app)

TABS = [
    ("stocks", "Stock Market"),
    ("crypto", "Cryptocurrency"),
    ("kalshi", "Kalshi"),
]
TAB_IDS = {slug for slug, _ in TABS}
MAX_WATCH_SYMBOLS = 20
MAX_STREAM_JOBS = 3
_stream_jobs = threading.BoundedSemaphore(MAX_STREAM_JOBS)


@app.errorhandler(HTTPException)
def _http_error(e: HTTPException):
    return jsonify({"error": e.name}), e.code or 500


# =========================================================
# Helpers
# =========================================================
def _static(filename: str) -> str:
    """Static URL with the file's modified time, so edits are never cached."""
    try:
        version = int((BASE_DIR / "static" / filename).stat().st_mtime)
    except OSError:
        version = 0
    return url_for("static", filename=filename, v=version)


def _body() -> dict:
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _requested_model(raw) -> str | None:
    if isinstance(raw, str) and llm.MODEL_NAME_RE.match(raw):
        return raw
    return None


def _depth(raw) -> str:
    return raw if raw in briefing.DEPTHS else briefing.DEFAULT_DEPTH


def _watch_symbols(raw: str | None) -> list[str]:
    out: list[str] = []
    for part in (raw or "").split(",")[: MAX_WATCH_SYMBOLS * 2]:
        sym = md.normalize_symbol(part)
        if sym and sym not in out:
            out.append(sym)
    return out[:MAX_WATCH_SYMBOLS]


def _ndjson(events) -> Response:
    """Stream an iterable of dicts as newline-delimited JSON."""
    def generate():
        for event in events:
            yield json.dumps(event, separators=(",", ":")) + "\n"

    return Response(
        generate(),
        mimetype="application/x-ndjson",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


def _drain(events: queue.Queue):
    """Yield events from a job queue until its None sentinel, with keep-alives."""
    while True:
        try:
            event = events.get(timeout=10)
        except queue.Empty:
            yield {"type": "ping"}
            continue
        if event is None:
            return
        yield event


def _background_stream(work) -> Response:
    """Run `work(emit)` in a thread and stream what it emits.

    The job keeps running even if the browser disconnects, so its result
    still lands in the cache.
    """
    if not _stream_jobs.acquire(blocking=False):
        return security.too_many()
    events: queue.Queue = queue.Queue()

    def runner():
        try:
            work(events.put)
        except llm.LLMError as e:
            events.put({"type": "error", "message": str(e)})
        except Exception:
            log.exception("stream job failed")
            events.put({"type": "error", "message": "Something went wrong."})
        finally:
            _stream_jobs.release()
            events.put(None)

    threading.Thread(target=runner, daemon=True).start()
    return _ndjson(_drain(events))


# =========================================================
# Pages
# =========================================================
@app.route("/")
def index():
    client_config = {
        "tabs": [{"id": slug, "label": label} for slug, label in TABS],
        "depths": [
            {"id": key, "label": cfg["label"]} for key, cfg in briefing.DEPTHS.items()
        ],
        "defaultDepth": briefing.DEFAULT_DEPTH,
        "watchlists": md.DEFAULT_WATCHLIST,
        "maxWatch": MAX_WATCH_SYMBOLS,
        "csrfHeader": security.CSRF_HEADER,
        "outlines": {slug: briefing.section_outline(slug) for slug, _ in TABS},
        "glossary": glossary.for_client(),
    }
    return render_template(
        "index.html", tabs=TABS, config=client_config, static=_static,
    )


# =========================================================
# Market data
# =========================================================
@app.route("/api/market/<tab>")
def market(tab: str):
    if tab not in TAB_IDS:
        return jsonify({"error": "Unknown tab."}), 404
    if security.rate_limited("data"):
        return security.too_many()

    status = md.us_market_status()
    if tab == "kalshi":
        snap = kalshi.get_snapshot(block=False)
        return jsonify({
            "tab": tab, "status": status, "snapshot": snap,
            "loading": snap is None,
        })

    extra = _watch_symbols(request.args.get("watch"))
    symbols = md.tab_symbols(tab) + extra
    if tab == "crypto":
        symbols += ["^GSPC", "^IXIC"]
    quotes = md.get_quotes(symbols)

    payload = {
        "tab": tab,
        "status": status,
        "quotes": quotes,
        "groups": {g: md.GROUPS[g] for g in md.TAB_GROUPS[tab]},
        "as_of": time.time(),
    }
    ctx = {"quotes": quotes}
    if tab == "stocks":
        spx = quotes.get("^GSPC")
        payload["session"] = (
            md.describe_session(spx["session_date"], status) if spx else ""
        )
        stats = facts._sector_stats(quotes)
        payload["sector_stats"] = {
            k: stats[k] for k in
            ("up", "total", "defensive", "growth", "cyclical", "pattern")
        }
        vix = quotes.get("^VIX")
        payload["vix_mood"] = facts.vix_mood(vix["price"]) if vix else None
    else:
        payload["session"] = "Crypto trades around the clock"
        payload["fng"] = md.get_crypto_fear_greed()
        stats = facts._coin_stats(ctx["quotes"])
        payload["coin_stats"] = {
            k: stats[k] for k in ("up", "total", "alt_avg", "alts_vs_btc")
        }
    return jsonify(payload)


@app.route("/api/tape")
def tape():
    """The scrolling ticker across the top of the page."""
    if security.rate_limited("data"):
        return security.too_many()
    symbols = (
        md.GROUPS["indices"] + md.GROUPS["volatility"] + md.GROUPS["megacaps"]
        + ["BTC-USD", "ETH-USD", "SOL-USD", "^TNX", "GC=F", "CL=F"]
    )
    quotes = md.get_quotes(symbols)
    return jsonify({
        "items": [quotes[s] for s in symbols if s in quotes],
        "status": md.us_market_status(),
    })


@app.route("/api/history")
def history():
    if security.rate_limited("data"):
        return security.too_many()
    symbol = md.normalize_symbol(request.args.get("symbol", ""))
    rng = request.args.get("range", "1d")
    if not symbol or rng not in md.HISTORY_RANGES:
        return jsonify({"error": "Unknown symbol or range."}), 400
    data = md.get_history(symbol, rng)
    if not data:
        return jsonify({"error": "No price history is available for that symbol."}), 404
    quote = md.get_quotes([symbol]).get(symbol)
    return jsonify({"history": data, "quote": quote})


@app.route("/api/search")
def search():
    if security.rate_limited("search"):
        return security.too_many()
    text = (request.args.get("q") or "")[:40]
    return jsonify({"results": md.search_symbols(text)})


# =========================================================
# Briefings
# =========================================================
@app.route("/api/briefing/<tab>", methods=["GET"])
def briefing_cached(tab: str):
    """The last briefing for a tab (even if old), so the page is never empty."""
    if tab not in TAB_IDS:
        return jsonify({"error": "Unknown tab."}), 404
    depth = _depth(request.args.get("depth"))
    return jsonify({
        "briefing": briefing.load_cached(tab, depth),
        "running": briefing.is_running(tab),
    })


@app.route("/api/briefing/<tab>", methods=["POST"])
def briefing_generate(tab: str):
    if tab not in TAB_IDS:
        return jsonify({"error": "Unknown tab."}), 404
    body = _body()
    depth = _depth(body.get("depth"))
    model = _requested_model(body.get("model"))
    force = body.get("force") is True

    if not force:
        cached = briefing.load_cached(tab, depth)
        if cached and cached["fresh"] and model in (None, cached.get("model")):
            def replay():
                yield {
                    "type": "start", "tab": tab, "label": cached["label"],
                    "model": cached["model"], "depth": depth,
                    "sections": briefing.section_outline(tab),
                }
                yield {"type": "context", "session": cached.get("session", "")}
                for section in cached["sections"]:
                    yield {"type": "section", "section": section}
                yield {
                    "type": "done", "elapsed_sec": cached.get("elapsed_sec"),
                    "generated_at": cached["generated_at"],
                    "model": cached["model"], "from_cache": True,
                }
            return _ndjson(replay())

    if security.rate_limited("generate"):
        return security.too_many()
    events = briefing.start_generation(tab, depth, model)
    if events is None:
        return jsonify({
            "error": "A briefing for this tab is already being written.",
        }), 409
    return _ndjson(_drain(events))


@app.route("/api/explain", methods=["POST"])
def explain():
    if security.rate_limited("explain"):
        return security.too_many()
    body = _body()
    symbol = md.normalize_symbol(str(body.get("symbol", "")))
    if not symbol:
        return jsonify({"error": "Unknown symbol."}), 400
    model = _requested_model(body.get("model"))

    def work(emit):
        result = briefing.explain_symbol(symbol, model, emit)
        if result is None:
            emit({"type": "error", "message": "No data is available for that symbol."})
        else:
            emit({"type": "section", "section": result})

    return _background_stream(work)


@app.route("/api/ask", methods=["POST"])
def ask():
    if security.rate_limited("ask"):
        return security.too_many()
    body = _body()
    tab = body.get("tab")
    question = briefing.clean_question(body.get("question"))
    if tab not in TAB_IDS or len(question) < 3:
        return jsonify({"error": "Please type a question."}), 400
    model = _requested_model(body.get("model"))

    def work(emit):
        result = briefing.answer_question(
            tab, question, model, lambda piece: emit({"type": "token", "text": piece}),
        )
        emit({"type": "answer", **result})

    return _background_stream(work)


# =========================================================
# Service status
# =========================================================
_status_cache: tuple[float, dict] = (0.0, {})
_status_lock = threading.Lock()


def _check_ollama() -> dict:
    models = llm.list_models(max_age=10)
    if not models:
        return {
            "ok": False, "label": "Ollama",
            "detail": "Not reachable. Start it with: ollama serve",
            "models": [], "model": None,
        }
    names = [m["name"] for m in models]
    chosen = llm.resolve_model(None)
    detail = f"Writing with {chosen}"
    if MODEL not in names:
        detail += f" (configured model {MODEL} is not installed)"
    return {
        "ok": True, "label": "Ollama", "detail": detail,
        "models": models, "model": chosen, "configured": MODEL,
    }


def _check_searxng() -> dict:
    try:
        resp = requests.get(
            f"{SEARXNG_URL}/search", params={"q": "markets", "format": "json"},
            timeout=5,
        )
        if resp.status_code == 403:
            return {
                "ok": False, "label": "SearXNG",
                "detail": "Running, but JSON output is disabled in settings.yml",
            }
        resp.raise_for_status()
        resp.json()
        return {"ok": True, "label": "SearXNG", "detail": "News search is available"}
    except Exception:
        return {
            "ok": False, "label": "SearXNG",
            "detail": "Not reachable. Summaries will use price data only. "
                      "Start Docker and the searxng container.",
        }


def _check_yahoo() -> dict:
    quote = md.get_quotes(["^GSPC"]).get("^GSPC")
    if quote and not quote.get("stale"):
        return {"ok": True, "label": "Yahoo Finance", "detail": "Prices are live"}
    if quote:
        return {
            "ok": False, "label": "Yahoo Finance",
            "detail": "Unreachable right now. Showing the last saved prices.",
        }
    return {"ok": False, "label": "Yahoo Finance", "detail": "No price data available"}


def _check_kalshi() -> dict:
    snap = kalshi.get_snapshot(block=False)
    if snap and snap.get("age_sec", 1e9) < 7200:
        return {
            "ok": True, "label": "Kalshi",
            "detail": f"{snap['totals']['active_events']:,} active questions tracked",
        }
    try:
        resp = requests.get(
            f"{KALSHI_API_URL}/events", params={"status": "open", "limit": 1},
            timeout=5,
        )
        ok = resp.ok
    except Exception:
        ok = False
    return {
        "ok": ok, "label": "Kalshi",
        "detail": "Loading markets..." if ok else "Not reachable right now",
    }


def _service_status(fresh: bool = False) -> dict:
    global _status_cache
    now = time.time()
    with _status_lock:
        ts, cached = _status_cache
    if cached and not fresh and now - ts < 45:
        return cached
    services = {}
    checks = {
        "ollama": _check_ollama, "searxng": _check_searxng,
        "yahoo": _check_yahoo, "kalshi": _check_kalshi,
    }
    for name, check in checks.items():
        try:
            services[name] = check()
        except Exception:
            log.exception("status check failed: %s", name)
            services[name] = {"ok": False, "label": name, "detail": "Check failed"}
    status = {
        "services": services,
        "all_ok": all(s["ok"] for s in services.values()),
        "market": md.us_market_status(),
        "checked_at": now,
    }
    with _status_lock:
        _status_cache = (now, status)
    return status


@app.route("/api/status")
def status():
    if security.rate_limited("data"):
        return security.too_many()
    return jsonify(_service_status(fresh=request.args.get("fresh") == "1"))


@app.route("/health")
def health():
    """Plain health check for the terminal: curl http://127.0.0.1:5000/health"""
    return jsonify(_service_status(fresh=True))


# =========================================================
# Startup
# =========================================================
def _warm_up() -> None:
    """Fetch prices and Kalshi data in the background so the first page load
    is instant."""
    def work():
        try:
            md.get_quotes(md.tab_symbols("stocks") + md.tab_symbols("crypto"))
        except Exception:
            log.exception("price warm-up failed")
    threading.Thread(target=work, daemon=True, name="warm-quotes").start()
    kalshi.warm_up()


if __name__ == "__main__":
    host, port = security.bind_address()
    serving = not DEV_RELOAD or os.environ.get("WERKZEUG_RUN_MAIN") == "true"
    if serving:
        _warm_up()
        log.info("Market Pulse is running at http://%s:%d", host, port)
        log.info("Ollama: %s   SearXNG: %s", OLLAMA_URL, SEARXNG_URL)
    # Do not advertise the exact server and Python versions in responses.
    from werkzeug.serving import WSGIRequestHandler
    WSGIRequestHandler.server_version = "MarketPulse"
    WSGIRequestHandler.sys_version = ""
    # debug=False always: the Werkzeug debugger would let any page that can
    # reach this port run code on your machine.
    app.run(host=host, port=port, debug=False, use_reloader=DEV_RELOAD, threaded=True)
