"""
Kalshi prediction-market data from the public (no-key) API.

Kalshi lists thousands of open events, most with almost no trading. This
module walks the event list once, keeps only what is actually active, and
groups each question with its possible outcomes so the dashboard can show

    "Who will be the next CEO of NVIDIA?"   Person A 41%   Person B 22%   ...

instead of a flat list of look-alike contracts.

A contract pays $1 if the outcome happens, so a price of 62 cents means
traders collectively put the chance at about 62%.
"""

import json
import logging
import threading
import time
from datetime import datetime, timezone

import requests

from config import API_TIMEOUT, CACHE_DIR, KALSHI_API_URL, KALSHI_TTL

log = logging.getLogger(__name__)

MAX_PAGES = 45            # 200 events per page
PAGE_PAUSE_SEC = 0.15     # stay well under the public rate limit
MAX_EVENTS_KEPT = 140     # busiest events sent to the browser
MAX_OUTCOMES = 5
MOVER_MIN_VOLUME = 300    # contracts in 24h; below this a "move" is just noise
MOVER_MIN_CHANGE = 3      # percentage points

_CACHE_FILE = CACHE_DIR / "kalshi_snapshot.json"
_lock = threading.Lock()
_refresh_lock = threading.Lock()
_snapshot: dict | None = None

_session = requests.Session()
_session.headers.update({"Accept": "application/json", "User-Agent": "MarketPulse/2"})


def _num(val, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _clean(text, limit: int = 160) -> str:
    return " ".join(str(text or "").split())[:limit]


def _is_combo(market: dict) -> bool:
    ticker = market.get("ticker") or ""
    return bool(market.get("mve_collection_ticker")) or ticker.startswith("KXMV")


def _close_ts(market: dict) -> int | None:
    raw = market.get("close_time")
    if not raw:
        return None
    try:
        return int(datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp())
    except ValueError:
        return None


def _probability(market: dict) -> float | None:
    """Best estimate of the implied chance (0-100) for a market's YES side."""
    last = _num(market.get("last_price_dollars"))
    bid = _num(market.get("yes_bid_dollars"))
    ask = _num(market.get("yes_ask_dollars"))
    if last > 0:
        return round(last * 100, 1)
    if bid > 0 and ask > 0 and ask - bid <= 0.10:
        return round((bid + ask) / 2 * 100, 1)
    return None


def _fetch_page(cursor: str | None) -> dict:
    params = {"status": "open", "limit": 200, "with_nested_markets": "true"}
    if cursor:
        params["cursor"] = cursor
    for attempt in range(4):
        resp = _session.get(
            f"{KALSHI_API_URL}/events", params=params, timeout=API_TIMEOUT,
        )
        if resp.status_code == 429:
            time.sleep(1.5 * (attempt + 1))
            continue
        resp.raise_for_status()
        return resp.json()
    raise RuntimeError("Kalshi rate limit: gave up after retries")


def _summarize_event(event: dict) -> dict | None:
    outcomes = []
    volume_24h = 0.0
    soonest_close = None
    for market in event.get("markets") or []:
        if _is_combo(market):
            continue
        vol = _num(market.get("volume_24h_fp"))
        volume_24h += vol
        pct = _probability(market)
        if pct is None:
            continue
        prev = _num(market.get("previous_price_dollars")) * 100
        close = _close_ts(market)
        if close and (soonest_close is None or close < soonest_close):
            soonest_close = close
        outcomes.append({
            "label": _clean(market.get("yes_sub_title"), 70),
            "question": _clean(market.get("title"), 170),
            "pct": pct,
            "prev_pct": round(prev, 1) if prev > 0 else None,
            "change": round(pct - prev, 1) if prev > 0 else None,
            "volume_24h": round(vol),
        })
    if not outcomes or volume_24h <= 0:
        return None

    title = _clean(event.get("title"), 170)
    if not title:
        return None
    outcomes.sort(key=lambda o: o["pct"], reverse=True)
    binary = len(outcomes) == 1
    series = _clean(event.get("series_ticker"), 40)
    return {
        "id": _clean(event.get("event_ticker"), 60),
        "title": outcomes[0]["question"] if binary and outcomes[0]["question"] else title,
        "sub_title": _clean(event.get("sub_title"), 80),
        "category": _clean(event.get("category"), 40) or "Other",
        "series": series,
        "binary": binary,
        "outcome_count": len(outcomes),
        "outcomes": outcomes[:MAX_OUTCOMES],
        "all_outcomes": outcomes,          # trimmed before sending to the client
        "volume_24h": round(volume_24h),
        "close_ts": soonest_close,
    }


def _crawl() -> dict:
    t0 = time.time()
    events: list[dict] = []
    scanned_events = scanned_markets = 0
    cursor = None
    partial = False
    for page in range(MAX_PAGES):
        try:
            payload = _fetch_page(cursor)
        except Exception as e:
            log.warning("Kalshi page %d failed: %s", page, e)
            partial = True
            break
        for event in payload.get("events") or []:
            scanned_events += 1
            scanned_markets += len(event.get("markets") or [])
            summary = _summarize_event(event)
            if summary:
                events.append(summary)
        cursor = payload.get("cursor")
        if not cursor:
            break
        time.sleep(PAGE_PAUSE_SEC)
    else:
        partial = True

    if not events:
        raise RuntimeError("Kalshi returned no active markets")

    events.sort(key=lambda e: e["volume_24h"], reverse=True)

    # Biggest odds shifts, restricted to outcomes people actually traded.
    movers = []
    for event in events:
        for outcome in event["all_outcomes"]:
            change = outcome.get("change")
            if change is None or abs(change) < MOVER_MIN_CHANGE:
                continue
            if outcome["volume_24h"] < MOVER_MIN_VOLUME:
                continue
            movers.append({
                "event_id": event["id"],
                "title": event["title"],
                "label": "" if event["binary"] else outcome["label"],
                "category": event["category"],
                "series": event["series"],
                "pct": outcome["pct"],
                "prev_pct": outcome["prev_pct"],
                "change": change,
                "volume_24h": outcome["volume_24h"],
            })
    movers.sort(key=lambda m: (abs(m["change"]), m["volume_24h"]), reverse=True)

    categories: dict[str, dict] = {}
    for event in events:
        bucket = categories.setdefault(
            event["category"],
            {"name": event["category"], "volume_24h": 0, "active_events": 0,
             "top": []},
        )
        bucket["volume_24h"] += event["volume_24h"]
        bucket["active_events"] += 1
        if len(bucket["top"]) < 3:
            bucket["top"].append(event["id"])
    total_volume = sum(c["volume_24h"] for c in categories.values()) or 1
    category_list = sorted(
        categories.values(), key=lambda c: c["volume_24h"], reverse=True,
    )
    for cat in category_list:
        cat["share_pct"] = round(cat["volume_24h"] / total_volume * 100, 1)

    kept = events[:MAX_EVENTS_KEPT]
    for event in events:
        event.pop("all_outcomes", None)

    log.info(
        "Kalshi: scanned %d events / %d markets, %d active, %d movers in %.1fs%s",
        scanned_events, scanned_markets, len(events), len(movers),
        time.time() - t0, " (partial)" if partial else "",
    )
    return {
        "events": kept,
        "movers": movers[:24],
        "categories": category_list[:12],
        "totals": {
            "events_scanned": scanned_events,
            "markets_scanned": scanned_markets,
            "active_events": len(events),
            "volume_24h": round(total_volume),
        },
        "partial": partial,
        "fetched_at": time.time(),
    }


def _load_disk() -> dict | None:
    try:
        data = json.loads(_CACHE_FILE.read_text())
        if isinstance(data, dict) and isinstance(data.get("events"), list):
            return data
    except (OSError, ValueError):
        pass
    return None


def _save_disk(snapshot: dict) -> None:
    try:
        CACHE_DIR.mkdir(exist_ok=True)
        tmp = _CACHE_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(snapshot))
        tmp.replace(_CACHE_FILE)
    except OSError as e:
        log.warning("Kalshi cache write failed: %s", e)


def _refresh() -> dict | None:
    """Crawl once at a time; concurrent callers wait for the same result."""
    global _snapshot
    with _refresh_lock:
        with _lock:
            current = _snapshot
        if current and time.time() - current.get("fetched_at", 0) < KALSHI_TTL:
            return current
        try:
            fresh = _crawl()
        except Exception as e:
            log.warning("Kalshi refresh failed: %s", e)
            return current
        with _lock:
            _snapshot = fresh
        _save_disk(fresh)
        return fresh


def get_snapshot(*, force: bool = False, block: bool = True) -> dict | None:
    """Latest Kalshi snapshot.

    Fresh cache is returned immediately. A stale cache is returned immediately
    too while a background refresh runs, unless `force` asks to wait for new
    data. With no cache at all the call blocks for the first crawl (or returns
    None when `block` is False).
    """
    global _snapshot
    with _lock:
        if _snapshot is None:
            _snapshot = _load_disk()
        current = _snapshot

    age = time.time() - current.get("fetched_at", 0) if current else None
    if current and age is not None and age < KALSHI_TTL and not force:
        return _with_age(current)

    if current and not force:
        threading.Thread(target=_refresh, daemon=True, name="kalshi-refresh").start()
        return _with_age(current)

    if not block:
        threading.Thread(target=_refresh, daemon=True, name="kalshi-refresh").start()
        return _with_age(current) if current else None

    if force:
        with _lock:
            if _snapshot:
                _snapshot = {**_snapshot, "fetched_at": 0}
    refreshed = _refresh()
    return _with_age(refreshed) if refreshed else None


def _with_age(snapshot: dict) -> dict:
    out = dict(snapshot)
    out["age_sec"] = int(time.time() - snapshot.get("fetched_at", 0))
    return out


def warm_up() -> None:
    """Start the first crawl in the background at app start."""
    threading.Thread(
        target=lambda: get_snapshot(block=True), daemon=True, name="kalshi-warm",
    ).start()


def likelihood_words(pct: float) -> str:
    """Plain-English reading of an implied probability."""
    if pct <= 5:
        return "very unlikely"
    if pct <= 20:
        return "unlikely"
    if pct <= 40:
        return "less likely than not"
    if pct <= 60:
        return "roughly a coin flip"
    if pct <= 80:
        return "more likely than not"
    if pct <= 95:
        return "likely"
    return "very likely"


def utc_date(ts: int | None) -> str | None:
    if not ts:
        return None
    try:
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%b %-d, %Y")
    except (OverflowError, OSError, ValueError):
        return None
