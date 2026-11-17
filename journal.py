"""
The daily journal: Market Pulse's memory of earlier days.

Every briefing starts from today's data, so on its own it cannot say "the
story from Tuesday is still running" or "these odds were 45% on Friday".
After each briefing this module saves a small entry per tab per day in
data/journal.json, and the next briefings read the last few back.

What is stored is deliberately narrow:

  * verified numbers (index moves, the VIX, Fear & Greed, Kalshi odds), and
  * the headlines the model wrote, which have already passed the fact-check.

Raw news text and the model's longer prose are never stored. A journal entry
is fed back into later prompts, so anything saved here could repeat itself
for days: an unchecked mistake, or text planted in a web page.

Prices for earlier days are NOT taken from here. They are recomputed from
price history every time (market_data.py), so they are right even for days
the app was not opened. The journal adds what history cannot give back.
"""

import json
import logging
import re
import threading
import time
from datetime import date

import factcheck as fc
import market_data as md
from config import DATA_DIR, JOURNAL_KEEP_DAYS

log = logging.getLogger(__name__)

JOURNAL_FILE = DATA_DIR / "journal.json"
TABS = ("stocks", "crypto", "kalshi")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MAX_HEADLINE = 170
_MAX_ODDS = 60

_lock = threading.Lock()


# =========================================================
# Reading and writing the file
# =========================================================
def _load() -> dict:
    try:
        data = json.loads(JOURNAL_FILE.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save(data: dict) -> None:
    try:
        DATA_DIR.mkdir(exist_ok=True)
        tmp = JOURNAL_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=1))
        tmp.replace(JOURNAL_FILE)
    except OSError as e:
        log.warning("journal write failed: %s", e)


def _text(value, limit: int) -> str:
    """Plain, single-line, length-capped text (the file is re-read as input)."""
    return fc.tidy(value)[:limit].strip() if isinstance(value, str) else ""


def _number(value) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if value == value and abs(value) < 1e12 else None


def _clean_entry(raw) -> dict | None:
    """Keep only well-formed fields, so a damaged file cannot break a prompt."""
    if not isinstance(raw, dict):
        return None
    entry: dict = {
        "saved_at": _number(raw.get("saved_at")) or 0,
        "partial": bool(raw.get("partial")),
        "headlines": {},
        "numbers": {},
        "odds": {},
    }
    headlines = raw.get("headlines")
    if isinstance(headlines, dict):
        for sid, text in list(headlines.items())[:8]:
            clean = _text(text, _MAX_HEADLINE)
            if clean and isinstance(sid, str) and re.fullmatch(r"[a-z]{1,20}", sid):
                entry["headlines"][sid] = clean
    numbers = raw.get("numbers")
    if isinstance(numbers, dict):
        for key, value in list(numbers.items())[:40]:
            num = _number(value)
            if num is not None and isinstance(key, str) and len(key) <= 40:
                entry["numbers"][key] = num
    odds = raw.get("odds")
    if isinstance(odds, dict):
        for key, value in list(odds.items())[:_MAX_ODDS]:
            num = _number(value)
            if num is not None and 0 <= num <= 100 and isinstance(key, str) and len(key) <= 140:
                entry["odds"][key] = num
    return entry


# =========================================================
# Saving today's entry
# =========================================================
def odds_key(event_id: str, label: str | None) -> str:
    return f"{event_id}|{label or ''}"[:140]


def _entry_date(tab: str, ctx: dict) -> str | None:
    """Stocks are filed under the trading session; the others under today."""
    if tab == "stocks":
        spx = ctx.get("quotes", {}).get("^GSPC")
        day = spx.get("session_date") if spx else None
    else:
        day = (ctx.get("status") or {}).get("today")
    return day if isinstance(day, str) and _DATE_RE.match(day) else None


def _numbers(tab: str, ctx: dict) -> dict:
    out: dict[str, float] = {}
    quotes = ctx.get("quotes", {})
    symbols = {
        "stocks": ("^GSPC", "^DJI", "^IXIC", "^RUT", "^VIX"),
        "crypto": ("BTC-USD", "ETH-USD"),
    }.get(tab, ())
    for sym in symbols:
        q = quotes.get(sym)
        if not q:
            continue
        if q.get("price") is not None:
            out[f"{sym}:price"] = q["price"]
        if q.get("change_pct") is not None:
            out[f"{sym}:change_pct"] = q["change_pct"]
    if tab == "stocks":
        stats = ctx.get("sector_stats") or {}
        if stats.get("total"):
            out["sectors:up"] = stats["up"]
            out["sectors:total"] = stats["total"]
    if tab == "crypto":
        fng = ctx.get("fng")
        if fng:
            out["fng"] = fng["value"]
        stats = ctx.get("coin_stats") or {}
        if stats.get("total"):
            out["coins:up"] = stats["up"]
            out["coins:total"] = stats["total"]
    return out


def _odds(ctx: dict) -> dict:
    snap = ctx.get("kalshi") or {}
    out: dict[str, float] = {}
    for event in (snap.get("events") or [])[:15]:
        for outcome in event.get("outcomes", [])[:3]:
            label = "" if event.get("binary") else outcome.get("label")
            out[odds_key(event["id"], label)] = outcome["pct"]
    for mover in (snap.get("movers") or [])[:12]:
        out.setdefault(odds_key(mover["event_id"], mover.get("label")), mover["pct"])
    return dict(list(out.items())[:_MAX_ODDS])


def record(tab: str, ctx: dict, sections: list[dict]) -> None:
    """Save (or replace) the entry for the day this briefing describes."""
    if tab not in TABS:
        return
    day = _entry_date(tab, ctx)
    if not day:
        return
    try:
        entry = _clean_entry({
            "saved_at": time.time(),
            # A session still in progress: its headlines describe a morning,
            # not the day, so they are not quoted later.
            "partial": bool(ctx.get("in_progress")),
            "headlines": {
                s["id"]: s.get("headline", "")
                for s in sections if s.get("origin") == "model"
            },
            "numbers": _numbers(tab, ctx),
            "odds": _odds(ctx) if tab == "kalshi" else {},
        })
    except Exception:
        log.exception("could not build the journal entry for %s", tab)
        return
    with _lock:
        data = _load()
        days = data.get(tab)
        if not isinstance(days, dict):
            days = {}
        days[day] = entry
        keep = sorted(d for d in days if isinstance(d, str) and _DATE_RE.match(d))
        data[tab] = {d: days[d] for d in keep[-JOURNAL_KEEP_DAYS:]}
        data["version"] = 1
        _save(data)
    log.info("journal: saved %s entry for %s", tab, day)


# =========================================================
# Reading earlier days back
# =========================================================
def earlier(tab: str, before: str | None = None, limit: int = 6,
            max_age_days: int = 10) -> list[dict]:
    """Entries from days before `before` (default: today), newest first.

    Each is {"date", "partial", "headlines", "numbers", "odds"}. Entries
    older than `max_age_days` are left out: stale memory is worse than none.
    """
    if tab not in TABS:
        return []
    today = date.fromisoformat((md.us_market_status())["today"])
    cutoff = before if before and _DATE_RE.match(before) else today.isoformat()
    with _lock:
        days = _load().get(tab)
    if not isinstance(days, dict):
        return []
    out = []
    for day in sorted((d for d in days if isinstance(d, str) and _DATE_RE.match(d)),
                      reverse=True):
        if day >= cutoff:
            continue
        try:
            age = (today - date.fromisoformat(day)).days
        except ValueError:
            continue
        if age > max_age_days:
            break
        entry = _clean_entry(days[day])
        if entry:
            entry["date"] = day
            out.append(entry)
        if len(out) >= limit:
            break
    return out
