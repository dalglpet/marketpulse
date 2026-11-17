"""
Turns raw market data into plain, pre-digested facts.

Small local models are poor at arithmetic and at judging whether a move is
big or small. So every comparison a good summary needs (breadth, group
averages, distance from the high, "is 0.4% a lot?") is computed here in
Python and handed to the model as ready-made sentences. The model's job is
only to explain them.

The same context also powers:
  * the "by the numbers" chips on each card,
  * a data-only fallback summary used when the model is unavailable.
"""

import time
from datetime import date, datetime

import journal
import kalshi
import market_data as md
from config import JOURNAL_RECALL_DAYS

# =========================================================
# Formatting helpers
# =========================================================


def money(value: float | None) -> str:
    if value is None:
        return "n/a"
    mag = abs(value)
    if mag >= 10_000:
        return f"${value:,.0f}"
    if mag >= 1:
        return f"${value:,.2f}"
    if mag >= 0.01:
        return f"${value:.4f}"
    return f"${value:.6f}"


def level(q: dict) -> str:
    """A quote's price in the right unit."""
    price = q.get("price")
    if price is None:
        return "n/a"
    if q.get("unit") == "percent":
        return f"{price:.2f}%"
    if q.get("unit") == "usd":
        return money(price)
    return f"{price:,.2f}"


def signed(pct: float | None) -> str:
    return "n/a" if pct is None else f"{pct:+.2f}%"


def updown(pct: float | None) -> str:
    """'up 1.20%' / 'down 0.40%' / 'flat (+0.02%)'."""
    if pct is None:
        return "unchanged"
    if abs(pct) < 0.05:
        return f"flat ({pct:+.2f}%)"
    return f"{'up' if pct > 0 else 'down'} {abs(pct):.2f}%"


_KIND_SCALE = {
    "index": 1.0, "sector": 1.3, "macro": 1.3, "stock": 2.5, "crypto": 3.5,
    "volatility": 8.0,
}


def move_size(pct: float | None, kind: str = "index") -> str:
    """How big a move is *for this kind of asset*, in words."""
    if pct is None:
        return ""
    scaled = abs(pct) / _KIND_SCALE.get(kind, 1.0)
    if scaled < 0.1:
        return "essentially flat"
    if scaled < 0.35:
        return "a small move"
    if scaled < 0.9:
        return "a moderate move"
    if scaled < 1.8:
        return "a large move"
    return "a very large move"


def direction(pct: float | None) -> str:
    if pct is None or abs(pct) < 0.005:
        return "flat"
    return "up" if pct > 0 else "down"


def compact(n: float | None) -> str:
    if n is None:
        return "n/a"
    n = float(n)
    for cut, suffix in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if abs(n) >= cut:
            return f"{n / cut:.1f}{suffix}"
    return f"{n:,.0f}"


def vix_mood(value: float | None) -> str:
    if value is None:
        return "Unknown"
    if value >= 30:
        return "Fearful"
    if value >= 20:
        return "Uneasy"
    if value >= 15:
        return "Cautious"
    return "Calm"


def _avg(values: list[float]) -> float | None:
    values = [v for v in values if v is not None]
    return round(sum(values) / len(values), 2) if values else None


def today_label() -> str:
    now = datetime.now(md.NY)
    return f"{now.strftime('%A, %B')} {now.day}, {now.year}"


def _as_date(iso) -> date | None:
    try:
        return date.fromisoformat(iso)
    except (TypeError, ValueError):
        return None


def day_name(iso) -> str:
    """'Thursday'."""
    d = _as_date(iso)
    return d.strftime("%A") if d else ""


def day_label(iso) -> str:
    """'Thursday, November 12'."""
    d = _as_date(iso)
    return f"{d.strftime('%A, %B')} {d.day}" if d else ""


def date_words(iso) -> str:
    """'October 3', with the year only when it is not this year."""
    d = _as_date(iso)
    if not d:
        return ""
    words = f"{d.strftime('%B')} {d.day}"
    return words if d.year == datetime.now(md.NY).year else f"{words}, {d.year}"


# =========================================================
# Context
# =========================================================
def build_context(tab: str) -> dict:
    """Everything the sections of one tab need, fetched once."""
    status = md.us_market_status()
    ctx: dict = {
        "tab": tab,
        "status": status,
        "today": today_label(),
        "built_at": time.time(),
        "quotes": {},
    }

    if tab == "stocks":
        quotes = md.get_quotes(md.tab_symbols("stocks"))
        ctx["quotes"] = quotes
        spx = quotes.get("^GSPC")
        ctx["session"] = (
            md.describe_session(spx["session_date"], status) if spx
            else "the most recent trading session"
        )
        ctx["in_progress"] = bool(
            spx and status["state"] == "open"
            and spx["session_date"] == status["today"]
        )
        ctx["has_data"] = bool(spx)
        ctx["sector_stats"] = _sector_stats(quotes)
        ctx["journal"] = journal.earlier(
            "stocks", before=spx["session_date"] if spx else None,
        )

    elif tab == "crypto":
        symbols = md.tab_symbols("crypto") + ["^GSPC", "^IXIC"]
        quotes = md.get_quotes(symbols)
        ctx["quotes"] = quotes
        ctx["fng"] = md.get_crypto_fear_greed()
        ctx["session"] = f"{ctx['today']} (crypto trades around the clock)"
        ctx["has_data"] = "BTC-USD" in quotes
        ctx["coin_stats"] = _coin_stats(quotes)
        ctx["journal"] = journal.earlier("crypto")

    elif tab == "kalshi":
        snap = kalshi.get_snapshot()
        ctx["kalshi"] = snap
        ctx["session"] = f"{ctx['today']} (prediction markets trade continuously)"
        ctx["has_data"] = bool(snap and snap.get("events"))
        ctx["journal"] = journal.earlier("kalshi")

    return ctx


def _sector_stats(quotes: dict) -> dict:
    sectors = [quotes[s] for s in md.GROUPS["sectors"] if s in quotes]
    sectors = [s for s in sectors if s.get("change_pct") is not None]
    sectors.sort(key=lambda q: q["change_pct"], reverse=True)

    def group(style: str) -> float | None:
        return _avg([s["change_pct"] for s in sectors if s.get("style") == style])

    defensive, growth, cyclical = group("defensive"), group("growth"), group("cyclical")
    gap = None
    pattern = "no clear pattern between cautious and confident sectors"
    if defensive is not None and growth is not None:
        gap = round(defensive - growth, 2)
        if gap >= 0.5:
            pattern = (
                f"defensive sectors beat growth sectors by {abs(gap):.2f} "
                "percentage points, a cautious \"risk-off\" pattern"
            )
        elif gap <= -0.5:
            pattern = (
                f"growth sectors beat defensive sectors by {abs(gap):.2f} "
                "percentage points, a confident \"risk-on\" pattern"
            )
    return {
        "sorted": sectors,
        "up": sum(1 for s in sectors if s["change_pct"] > 0),
        "total": len(sectors),
        "defensive": defensive,
        "growth": growth,
        "cyclical": cyclical,
        "gap": gap,
        "pattern": pattern,
    }


def _coin_stats(quotes: dict) -> dict:
    coins = [quotes[s] for s in md.tab_symbols("crypto") if s in quotes]
    coins = [c for c in coins if c.get("change_pct") is not None]
    alts = [c for c in coins if c["symbol"] not in md.GROUPS["crypto_majors"]]
    alts.sort(key=lambda q: q["change_pct"], reverse=True)
    btc = quotes.get("BTC-USD")
    alt_avg = _avg([a["change_pct"] for a in alts])
    return {
        "coins": coins,
        "alts": alts,
        "up": sum(1 for c in coins if c["change_pct"] > 0),
        "total": len(coins),
        "alt_avg": alt_avg,
        "alt_avg_week": _avg([a.get("change_week_pct") for a in alts]),
        "alts_vs_btc": (
            round(alt_avg - btc["change_pct"], 2)
            if btc and alt_avg is not None and btc.get("change_pct") is not None
            else None
        ),
    }


# =========================================================
# Direction map for the fact-checker
# =========================================================
_DIRECTION_ALIASES: dict[str, tuple[str, ...]] = {
    "^GSPC": ("s&p 500", "s&p"),
    "^DJI": ("dow jones industrial average", "dow jones", "dow"),
    "^IXIC": ("nasdaq composite", "nasdaq"),
    "^RUT": ("russell 2000",),
    "^VIX": ("vix",),
    "BTC-USD": ("bitcoin", "btc"),
    "ETH-USD": ("ethereum", "ether", "eth"),
    "SOL-USD": ("solana",),
    "XRP-USD": ("xrp",),
    "DOGE-USD": ("dogecoin",),
    "ADA-USD": ("cardano",),
    "BNB-USD": ("bnb",),
    "AVAX-USD": ("avalanche",),
    "NVDA": ("nvidia",),
    "AAPL": ("apple",),
    "MSFT": ("microsoft",),
    "GOOGL": ("alphabet",),
    "AMZN": ("amazon",),
    "META": ("meta platforms", "meta"),
    "TSLA": ("tesla",),
}


def directions(ctx: dict, only: list[str] | None = None) -> dict[str, int]:
    """alias -> +1/-1 for assets with a clear move, for the direction check."""
    out: dict[str, int] = {}
    for symbol, quote in ctx.get("quotes", {}).items():
        if only is not None and symbol not in only:
            continue
        pct = quote.get("change_pct")
        if pct is None or abs(pct) < 0.15:
            continue
        aliases = _DIRECTION_ALIASES.get(symbol)
        if not aliases and quote.get("kind") in ("stock", "crypto"):
            name = (quote.get("name") or "").lower()
            aliases = (name,) if len(name) > 3 else ()
        for alias in aliases or ():
            out[alias] = 1 if pct > 0 else -1
    return out


# =========================================================
# Facts: stocks
# =========================================================
def _basis_words(q: dict) -> str:
    return "in the last 24 hours" if q.get("change_basis") == "24h" else "on the day"


def _trend_bits(q: dict) -> str:
    crypto = q.get("kind") == "crypto"
    week_label = "Last 7 days" if crypto else "Last 5 sessions"
    month_label = "Last 30 days" if crypto else "Last month"
    bits = []
    if q.get("change_week_pct") is not None:
        bits.append(f"{week_label}: {signed(q['change_week_pct'])}.")
    if q.get("change_month_pct") is not None:
        bits.append(f"{month_label}: {signed(q['change_month_pct'])}.")
    if q.get("change_ytd_pct") is not None:
        bits.append(f"Year to date: {signed(q['change_ytd_pct'])}.")
    off = q.get("off_high_pct")
    if off is not None:
        if abs(off) < 0.15:
            bits.append("It is at its 52-week high.")
        else:
            bits.append(f"It is {abs(off):.2f}% below its 52-week high.")
    return " ".join(bits)


def _history_bits(q: dict, *, in_progress: bool = False, min_streak: int = 2) -> str:
    """Runs and records for one asset, as ready-made sentences.

    All of it is computed in market_data.py from a year of daily closes, so
    the model never has to count sessions or compare dates itself.
    """
    bits = []
    crypto = q.get("kind") == "crypto"
    streak, before = q.get("streak") or 0, q.get("streak_prev") or 0
    if abs(streak) >= min_streak:
        if crypto:
            bits.append(
                f"Its daily close has {'risen' if streak > 0 else 'fallen'} "
                f"{abs(streak)} days in a row."
            )
        elif in_progress:
            bits.append(
                f"It is heading for {abs(streak)} "
                f"{'gains' if streak > 0 else 'declines'} in a row (today's "
                "session is not over)."
            )
        else:
            bits.append(
                f"It has now {'risen' if streak > 0 else 'fallen'} "
                f"{abs(streak)} sessions in a row."
            )
    elif (abs(streak) == 1 and abs(before) >= 3 and (streak > 0) != (before > 0)
          and not in_progress and not crypto):
        bits.append(
            f"That ended a run of {abs(before)} "
            f"{'gains' if before > 0 else 'declines'} in a row."
        )

    rec = q.get("day_record")
    if rec:
        what = "gain" if rec["dir"] == "up" else "drop"
        when = f"since {date_words(rec['since'])}" if rec.get("since") else "in the past year"
        bits.append(
            f"If it holds, this would be its biggest one-day {what} {when}."
            if in_progress else
            f"This was its biggest one-day {what} {when}."
        )

    rec = q.get("close_record")
    if rec:
        off = q.get("off_high_pct")
        at_year_high = rec["kind"] == "high" and off is not None and abs(off) < 0.15
        # "It is at its 52-week high" already says this one.
        if not (at_year_high and not rec.get("since")):
            which = "highest" if rec["kind"] == "high" else "lowest"
            when = f"since {date_words(rec['since'])}" if rec.get("since") else "in the past year"
            if crypto:
                bits.append(f"By daily closes it is at its {which} level {when}.")
            elif in_progress:
                bits.append(f"It is at its {which} level {when}.")
            else:
                bits.append(f"It closed at its {which} level {when}.")
    return " ".join(bits)


def _versus_previous(q: dict, *, in_progress: bool = False) -> str:
    """Whether today's move undid the previous session's, in a sentence."""
    recent = q.get("recent") or []
    pct, price = q.get("change_pct"), q.get("price")
    # Crypto's move is a rolling 24 hours, which does not line up with days.
    if len(recent) < 2 or pct is None or price is None or in_progress \
            or q.get("kind") == "crypto":
        return ""
    prev_pct, base = recent[0].get("change_pct"), recent[1].get("close")
    day = day_name(recent[0].get("date"))
    if prev_pct is None or base is None or not day:
        return ""
    # Only worth saying when both moves were real and pointed opposite ways.
    if abs(pct) < 0.15 or abs(prev_pct) < 0.3 or (pct > 0) == (prev_pct > 0):
        return ""
    if pct > 0:
        outcome = "more than made up for" if price >= base else "made up only part of"
        return f"The gain {outcome} {day}'s {abs(prev_pct):.2f}% drop."
    outcome = "more than wiped out" if price <= base else "gave back only part of"
    return f"The decline {outcome} {day}'s {abs(prev_pct):.2f}% gain."


def _index_line(q: dict, note: str, in_progress: bool) -> str:
    verb = "is at" if in_progress else "closed at"
    pct = q.get("change_pct")
    change = q.get("change")
    points = f" ({change:+,.2f} points)" if change is not None else ""
    extra = " ".join(b for b in (
        _trend_bits(q),
        _history_bits(q, in_progress=in_progress),
        _versus_previous(q, in_progress=in_progress),
    ) if b)
    return (
        f"- {q['name']} ({note}): {verb} {level(q)}, {updown(pct)} on the day"
        f"{points}, {move_size(pct, 'index')} for an index. {extra}"
    )


def facts_indexes(ctx: dict, *, brief: bool = False) -> str:
    q = ctx["quotes"]
    notes = {
        "^GSPC": "500 largest US companies, the main benchmark",
        "^DJI": "30 big established companies",
        "^IXIC": "technology-heavy",
        "^RUT": "2,000 smaller companies",
    }
    lines = ["INDEXES (how the broad US stock market did)"]
    for sym in md.GROUPS["indices"]:
        if sym not in q:
            continue
        if brief:
            lines.append(
                f"- {q[sym]['name']}: {level(q[sym])}, "
                f"{updown(q[sym].get('change_pct'))} on the day."
            )
        else:
            lines.append(_index_line(q[sym], notes[sym], ctx.get("in_progress", False)))

    spx = q.get("^GSPC")
    if not brief and spx and spx.get("volume") and spx.get("avg_volume"):
        diff = (spx["volume"] - spx["avg_volume"]) / spx["avg_volume"] * 100
        if abs(diff) >= 8 and not ctx.get("in_progress"):
            lines.append(
                f"- Trading volume in S&P 500 stocks was {abs(diff):.0f}% "
                f"{'above' if diff > 0 else 'below'} its 20-day average "
                f"({'a busy' if diff > 0 else 'a quiet'} session)."
            )
    return "\n".join(lines)


def facts_volatility(ctx: dict) -> str:
    vix = ctx["quotes"].get("^VIX")
    if not vix:
        return ""
    line = (
        "VOLATILITY\n"
        f"- VIX (the \"fear gauge\": how big a swing traders expect in the "
        f"S&P 500 over the next month): {vix['price']:.2f}, "
        f"{updown(vix.get('change_pct'))} on the day "
        f"({move_size(vix.get('change_pct'), 'volatility')} for the VIX, "
        f"which swings a lot). Reading: {vix_mood(vix['price'])}. "
        "Scale: below 15 calm, 15 to 20 cautious, 20 to 30 uneasy, above 30 fearful."
    )
    if vix.get("change_week_pct") is not None:
        line += f" Last 5 sessions: {signed(vix['change_week_pct'])}."
    history = _history_bits(vix, in_progress=ctx.get("in_progress", False))
    return f"{line} {history}" if history else line


def facts_sectors(ctx: dict, *, top_only: bool = False) -> str:
    stats = ctx.get("sector_stats") or {}
    sectors = stats.get("sorted") or []
    if not sectors:
        return ""
    lines = ["SECTORS (the 11 parts of the S&P 500, best to worst on the day)"]
    shown = sectors if not top_only else sectors[:3] + sectors[-3:]
    for i, s in enumerate(shown):
        if top_only and i == 3:
            lines.append("  ...")
        lines.append(
            f"- {s['name']} [{s.get('style') or 'other'}]: "
            f"{signed(s['change_pct'])} on the day"
        )
    lines.append(f"Breadth: {stats['up']} of {stats['total']} sectors rose.")
    groups = []
    if stats.get("defensive") is not None:
        groups.append(
            f"defensive sectors (utilities, consumer staples, health care) "
            f"averaged {signed(stats['defensive'])}"
        )
    if stats.get("growth") is not None:
        groups.append(
            f"growth sectors (technology, consumer discretionary, "
            f"communication services) averaged {signed(stats['growth'])}"
        )
    if stats.get("cyclical") is not None:
        groups.append(
            f"economy-sensitive sectors (financials, energy, industrials, "
            f"materials) averaged {signed(stats['cyclical'])}"
        )
    if groups:
        lines.append("Group averages: " + "; ".join(groups) + ".")
    lines.append(f"Pattern: {stats['pattern']}.")
    return "\n".join(lines)


def facts_macro(ctx: dict) -> str:
    q = ctx["quotes"]
    lines = ["MACRO BACKDROP"]
    tnx = q.get("^TNX")
    if tnx:
        change = tnx.get("change") or 0
        move = (
            "unchanged" if abs(change) < 0.005
            else f"{'up' if change > 0 else 'down'} {abs(change):.2f} percentage points"
        )
        lines.append(
            f"- 10-year Treasury yield: {tnx['price']:.2f}%, {move} on the day "
            "(rising yields make borrowing costlier and tend to pressure "
            "stocks, especially growth stocks)."
        )
    dxy = q.get("DX-Y.NYB")
    if dxy:
        lines.append(
            f"- US Dollar Index: {dxy['price']:.2f}, {updown(dxy.get('change_pct'))}."
        )
    oil = q.get("CL=F")
    if oil:
        lines.append(
            f"- Crude oil (WTI): {money(oil['price'])} a barrel, "
            f"{updown(oil.get('change_pct'))}."
        )
    gold = q.get("GC=F")
    if gold:
        lines.append(
            f"- Gold: {money(gold['price'])} an ounce, "
            f"{updown(gold.get('change_pct'))} (a classic safe haven)."
        )
    return "\n".join(lines) if len(lines) > 1 else ""


def facts_megacaps(ctx: dict) -> str:
    q = ctx["quotes"]
    caps = [q[s] for s in md.GROUPS["megacaps"] if s in q]
    caps = [c for c in caps if c.get("change_pct") is not None]
    if not caps:
        return ""
    caps.sort(key=lambda c: c["change_pct"], reverse=True)
    lines = ["LARGEST STOCKS (they carry the most weight in the indexes)"]
    for c in caps:
        lines.append(
            f"- {c['name']} ({c['symbol']}): {signed(c['change_pct'])} on the day"
        )
    return "\n".join(lines)


def facts_risk_appetite(ctx: dict) -> str:
    """Cross-checks on investor mood beyond the VIX."""
    q = ctx["quotes"]
    lines = ["OTHER MOOD SIGNALS"]
    spx, rut = q.get("^GSPC"), q.get("^RUT")
    if spx and rut and spx.get("change_pct") is not None and rut.get("change_pct") is not None:
        gap = round(rut["change_pct"] - spx["change_pct"], 2)
        if abs(gap) >= 0.3:
            lines.append(
                f"- Small companies (Russell 2000 {signed(rut['change_pct'])}) "
                f"{'outperformed' if gap > 0 else 'lagged'} large ones "
                f"(S&P 500 {signed(spx['change_pct'])}); small companies "
                f"{'leading' if gap > 0 else 'lagging'} suggests investors are "
                f"{'willing to take' if gap > 0 else 'avoiding'} risk."
            )
        else:
            lines.append(
                f"- Small companies (Russell 2000 {signed(rut['change_pct'])}) "
                f"moved about in line with large ones (S&P 500 "
                f"{signed(spx['change_pct'])})."
            )
    stats = ctx.get("sector_stats") or {}
    if stats.get("pattern"):
        lines.append(f"- Sector pattern: {stats['pattern']}.")
        lines.append(f"- Breadth: {stats.get('up')} of {stats.get('total')} sectors rose.")
    gold = q.get("GC=F")
    if gold and gold.get("change_pct") is not None:
        lines.append(f"- Gold (safe haven): {updown(gold['change_pct'])} on the day.")
    tnx = q.get("^TNX")
    if tnx:
        lines.append(f"- 10-year Treasury yield: {tnx['price']:.2f}%.")
    return "\n".join(lines) if len(lines) > 1 else ""


# =========================================================
# Facts: crypto
# =========================================================
def _coin_line(c: dict, *, full: bool) -> str:
    pct = c.get("change_pct")
    head = (
        f"- {c['name']} ({c['short']}): {money(c['price'])}, {updown(pct)} "
        f"{_basis_words(c)}"
    )
    if full:
        extra = " ".join(b for b in (_trend_bits(c), _history_bits(c)) if b)
        return f"{head}, {move_size(pct, 'crypto')} for a cryptocurrency. {extra}"
    week = (
        f"; last 7 days {signed(c['change_week_pct'])}"
        if c.get("change_week_pct") is not None else ""
    )
    return f"{head}{week}"


def facts_crypto_majors(ctx: dict) -> str:
    q = ctx["quotes"]
    lines = ["MAJOR COINS (crypto trades 24/7; moves are over the last 24 hours)"]
    for sym in md.GROUPS["crypto_majors"]:
        if sym in q:
            lines.append(_coin_line(q[sym], full=True))
    btc, eth = q.get("BTC-USD"), q.get("ETH-USD")
    if btc and eth and btc.get("change_week_pct") is not None \
            and eth.get("change_week_pct") is not None:
        gap = eth["change_week_pct"] - btc["change_week_pct"]
        if abs(gap) >= 1:
            lines.append(
                f"- Over the last 7 days Ethereum "
                f"{'held up better than' if gap > 0 else 'did worse than'} "
                f"Bitcoin ({signed(eth['change_week_pct'])} versus "
                f"{signed(btc['change_week_pct'])})."
            )
    return "\n".join(lines)


def facts_crypto_alts(ctx: dict) -> str:
    stats = ctx.get("coin_stats") or {}
    alts = stats.get("alts") or []
    if not alts:
        return ""
    lines = ["OTHER COINS (\"altcoins\", best to worst over the last 24 hours)"]
    lines += [_coin_line(a, full=False) for a in alts]
    lines.append(
        f"Breadth: {stats['up']} of {stats['total']} tracked coins rose in the "
        "last 24 hours."
    )
    btc = ctx["quotes"].get("BTC-USD")
    if stats.get("alt_avg") is not None and btc and btc.get("change_pct") is not None:
        gap = stats.get("alts_vs_btc") or 0
        if abs(gap) >= 0.5:
            reading = (
                "altcoins outperformed Bitcoin, which usually means traders "
                "are taking more risk" if gap > 0 else
                "altcoins lagged Bitcoin, which usually means traders are "
                "being cautious"
            )
        else:
            reading = "altcoins moved roughly in line with Bitcoin"
        lines.append(
            f"Average altcoin move: {signed(stats['alt_avg'])} versus Bitcoin "
            f"{signed(btc['change_pct'])}: {reading}."
        )
    if stats.get("alt_avg_week") is not None:
        lines.append(
            f"Average altcoin move over 7 days: {signed(stats['alt_avg_week'])}."
        )
    return "\n".join(lines)


def facts_crypto_sentiment(ctx: dict) -> str:
    fng = ctx.get("fng")
    if not fng:
        return ""
    line = (
        "SENTIMENT\n"
        f"- Crypto Fear & Greed Index: {fng['value']} out of 100 "
        f"(\"{fng['label']}\")."
    )
    if fng.get("previous") is not None:
        if fng["previous"] == fng["value"]:
            line += " Unchanged from yesterday."
        else:
            line += f" Yesterday it was {fng['previous']}."
    line += " Scale: 0 is extreme fear, 50 is neutral, 100 is extreme greed."
    return line


def facts_crypto_stock_link(ctx: dict) -> str:
    q = ctx["quotes"]
    spx, ndq = q.get("^GSPC"), q.get("^IXIC")
    if not (spx and ndq):
        return ""
    return (
        "STOCK MARKET LINK (crypto often moves with technology stocks)\n"
        f"- In the most recent US stock session the Nasdaq was "
        f"{updown(ndq.get('change_pct'))} and the S&P 500 was "
        f"{updown(spx.get('change_pct'))}."
    )


# =========================================================
# Facts: Kalshi
# =========================================================
def _change_words(change: float | None) -> str:
    if change is None or abs(change) < 1:
        return ""
    return f" ({'up' if change > 0 else 'down'} {abs(change):.0f} points in 24 hours)"


def _event_line(event: dict) -> str:
    head = (
        f"- \"{event['title']}\" [{event['category']}], "
        f"{event['volume_24h']:,} contracts traded in 24 hours."
    )
    if event["binary"]:
        o = event["outcomes"][0]
        return (
            f"{head} Chance of YES: {o['pct']:.0f}% "
            f"({kalshi.likelihood_words(o['pct'])}){_change_words(o.get('change'))}."
        )
    parts = [
        f"{o['label']} {o['pct']:.0f}%{_change_words(o.get('change'))}"
        for o in event["outcomes"][:4] if o.get("label")
    ]
    return (
        f"{head} {event['outcome_count']} possible outcomes; leading: "
        + "; ".join(parts) + "."
    )


def facts_kalshi_top(ctx: dict, limit: int = 6) -> str:
    snap = ctx.get("kalshi") or {}
    events = snap.get("events") or []
    if not events:
        return ""
    totals = snap.get("totals", {})
    lines = [
        "MOST TRADED QUESTIONS ON KALSHI (last 24 hours)",
        f"Across the exchange: {totals.get('active_events', 0):,} questions saw "
        f"trading, {totals.get('volume_24h', 0):,} contracts in total.",
    ]
    lines += [_event_line(e) for e in events[:limit]]
    return "\n".join(lines)


def facts_kalshi_categories(ctx: dict, limit: int = 6) -> str:
    snap = ctx.get("kalshi") or {}
    cats = snap.get("categories") or []
    if not cats:
        return ""
    by_id = {e["id"]: e for e in snap.get("events", [])}
    lines = ["TRADING BY THEME (share of all contracts traded in 24 hours)"]
    for cat in cats[:limit]:
        examples = [
            f"\"{by_id[i]['title']}\"" for i in cat.get("top", [])[:2] if i in by_id
        ]
        example_text = f" Busiest: {'; '.join(examples)}." if examples else ""
        lines.append(
            f"- {cat['name']}: {cat['share_pct']:.1f}% of trading, "
            f"{cat['active_events']} active questions.{example_text}"
        )
    return "\n".join(lines)


def facts_kalshi_movers(ctx: dict, limit: int = 6) -> str:
    snap = ctx.get("kalshi") or {}
    movers = snap.get("movers") or []
    if not movers:
        return ""
    lines = [
        "BIGGEST SHIFTS IN ODDS (last 24 hours, only actively traded outcomes)"
    ]
    for m in movers[:limit]:
        what = f"\"{m['title']}\""
        if m.get("label"):
            what += f", outcome \"{m['label']}\""
        lines.append(
            f"- {what} [{m['category']}]: chance went from "
            f"{m['prev_pct']:.0f}% to {m['pct']:.0f}% "
            f"({'up' if m['change'] > 0 else 'down'} {abs(m['change']):.0f} "
            f"points), {m['volume_24h']:,} contracts traded."
        )
    return "\n".join(lines)


# =========================================================
# Facts: runs, records and earlier days
# =========================================================
def facts_runs(ctx: dict, symbols: list[str], *, limit: int = 5) -> str:
    """Notable runs and records among `symbols` (most have none on a given day)."""
    in_progress = ctx.get("in_progress", False)
    found = []
    for sym in symbols:
        q = ctx.get("quotes", {}).get(sym)
        if not q:
            continue
        crypto = q.get("kind") == "crypto"
        bits = _history_bits(q, in_progress=in_progress and not crypto, min_streak=4)
        if bits:
            # "It has now risen..." reads better with the name in front.
            found.append((abs(q.get("streak") or 0), f"- {q['name']}: {bits}"))
    if not found:
        return ""
    found.sort(key=lambda pair: pair[0], reverse=True)
    return "\n".join(
        ["RUNS AND RECORDS (worked out from a year of daily prices)"]
        + [line for _, line in found[:limit]]
    )


_EARLIER_NOTE = (
    "newest first. Background for comparison only: these are NOT the figures "
    "above. If you use one, name the day"
)


def _recent_by_date(ctx: dict, symbol: str) -> dict[str, dict]:
    q = ctx.get("quotes", {}).get(symbol) or {}
    return {r["date"]: r for r in q.get("recent") or [] if r.get("date")}


def _journal_headline(ctx: dict, day: str, *section_ids: str) -> str:
    """The headline an earlier briefing wrote for `day`, if it was a full day."""
    for entry in ctx.get("journal") or []:
        if entry["date"] == day and not entry["partial"]:
            for sid in section_ids:
                if entry["headlines"].get(sid):
                    return entry["headlines"][sid]
    return ""


def facts_earlier_stocks(ctx: dict, *, days: int = JOURNAL_RECALL_DAYS,
                         sectors: bool = False) -> str:
    """The sessions before this one: index moves, the VIX, and our headline."""
    rows = (ctx.get("quotes", {}).get("^GSPC") or {}).get("recent") or []
    if not rows:
        return ""
    nasdaq, vix = _recent_by_date(ctx, "^IXIC"), _recent_by_date(ctx, "^VIX")
    sector_days = {
        s: _recent_by_date(ctx, s) for s in md.GROUPS["sectors"]
    } if sectors else {}
    lines = [f"EARLIER SESSIONS ({_EARLIER_NOTE})"]
    for row in rows[:days]:
        day = row["date"]
        parts = [f"S&P 500 {updown(row.get('change_pct'))}"]
        if nasdaq.get(day, {}).get("change_pct") is not None:
            parts.append(f"Nasdaq {updown(nasdaq[day]['change_pct'])}")
        if vix.get(day, {}).get("close") is not None:
            parts.append(
                f"VIX closed at {vix[day]['close']:.2f} "
                f"({vix_mood(vix[day]['close']).lower()})"
            )
        line = f"- {day_label(day)}: " + ", ".join(parts) + "."
        moves = [
            (per_day[day]["change_pct"], ctx["quotes"][sym]["name"])
            for sym, per_day in sector_days.items()
            if per_day.get(day, {}).get("change_pct") is not None
        ]
        if len(moves) >= 4:
            best, worst = max(moves), min(moves)
            line += (
                f" Strongest sector: {best[1]} ({signed(best[0])}); "
                f"weakest: {worst[1]} ({signed(worst[0])})."
            )
        headline = _journal_headline(ctx, day, "drivers", "snapshot")
        if headline:
            line += f" Market Pulse's headline that day: \"{headline}\"."
        lines.append(line)
    return "\n".join(lines)


def facts_earlier_crypto(ctx: dict, *, days: int = JOURNAL_RECALL_DAYS) -> str:
    """The days before today: Bitcoin and Ethereum closes, and Fear & Greed."""
    rows = (ctx.get("quotes", {}).get("BTC-USD") or {}).get("recent") or []
    if not rows:
        return ""
    ether = _recent_by_date(ctx, "ETH-USD")
    mood = {r["date"]: r["value"] for r in (ctx.get("fng") or {}).get("history") or []}
    for entry in ctx.get("journal") or []:
        if "fng" in entry["numbers"]:
            mood.setdefault(entry["date"], int(entry["numbers"]["fng"]))
    lines = [f"EARLIER DAYS (daily closes, {_EARLIER_NOTE})"]
    for row in rows[:days]:
        day = row["date"]
        line = (
            f"- {day_label(day)}: Bitcoin closed at {money(row.get('close'))}, "
            f"{updown(row.get('change_pct'))} on the day"
        )
        if ether.get(day, {}).get("change_pct") is not None:
            line += f"; Ethereum {updown(ether[day]['change_pct'])}"
        line += "."
        if day in mood:
            line += f" Fear & Greed was {mood[day]}."
        headline = _journal_headline(ctx, day, "mood", "snapshot")
        if headline:
            line += f" Market Pulse's headline that day: \"{headline}\"."
        lines.append(line)
    return "\n".join(lines)


def facts_earlier_kalshi(ctx: dict, key: str = "events", *, limit: int = 6,
                         days: int = 3) -> str:
    """How today's questions were priced in earlier briefings.

    Kalshi's own data only reaches back 24 hours; anything further comes
    from the journal, so this is empty until the app has run on other days.
    """
    entries = (ctx.get("journal") or [])[:days]
    snap = ctx.get("kalshi") or {}
    if not entries or not snap:
        return ""
    tracked = []
    if key == "movers":
        for m in (snap.get("movers") or [])[:limit]:
            tracked.append((m["event_id"], m.get("label") or "", m["title"], m["pct"]))
    else:
        for e in (snap.get("events") or [])[:limit]:
            lead = e["outcomes"][0]
            label = "" if e["binary"] else (lead.get("label") or "")
            tracked.append((e["id"], label, e["title"], lead["pct"]))

    lines = []
    for event_id, label, title, now in tracked:
        odds_key = journal.odds_key(event_id, label)
        readings = [
            f"{entry['odds'][odds_key]:.0f}% on {day_label(entry['date'])}"
            for entry in reversed(entries) if odds_key in entry["odds"]
        ]
        if readings:
            what = f"\"{title}\"" + (f", outcome \"{label}\"" if label else ", chance of YES")
            lines.append(f"- {what}: " + ", then ".join(readings) + f". Now {now:.0f}%.")
    last = entries[0]
    headline = "" if last["partial"] else (
        last["headlines"].get("overview") or last["headlines"].get("movers") or ""
    )
    if headline:
        lines.append(
            f"- Market Pulse's headline on {day_label(last['date'])}: \"{headline}\"."
        )
    if not lines:
        return ""
    return "\n".join(
        ["EARLIER READINGS (odds recorded by previous briefings, oldest first. "
         "These are past values, not the current odds. If you use one, name "
         "the day)"] + lines
    )


# =========================================================
# "By the numbers" chips
# =========================================================
def _chip(q: dict, label: str | None = None) -> dict:
    pct = q.get("change_pct")
    return {
        "label": label or q.get("short") or q["name"],
        "value": level(q),
        "delta": signed(pct) if pct is not None else "",
        "dir": direction(pct),
        "symbol": q["symbol"],
    }


def chips_for(ctx: dict, symbols: list[str]) -> list[dict]:
    q = ctx.get("quotes", {})
    return [_chip(q[s]) for s in symbols if s in q]


def chips_sector_extremes(ctx: dict) -> list[dict]:
    sectors = (ctx.get("sector_stats") or {}).get("sorted") or []
    if len(sectors) < 4:
        return [_chip(s) for s in sectors]
    return [_chip(s) for s in sectors[:2] + sectors[-2:]]


def chips_alt_extremes(ctx: dict) -> list[dict]:
    alts = (ctx.get("coin_stats") or {}).get("alts") or []
    if len(alts) < 4:
        return [_chip(a) for a in alts]
    return [_chip(a) for a in alts[:2] + alts[-2:]]


def chips_fng(ctx: dict) -> list[dict]:
    chips = chips_for(ctx, ["BTC-USD", "ETH-USD"])
    fng = ctx.get("fng")
    if fng:
        chips.append({
            "label": "Fear & Greed",
            "value": f"{fng['value']}/100",
            "delta": fng["label"],
            "dir": "down" if fng["value"] < 45 else "up" if fng["value"] > 55 else "flat",
            "symbol": None,
        })
    return chips


def chips_kalshi_top(ctx: dict) -> list[dict]:
    chips = []
    for e in ((ctx.get("kalshi") or {}).get("events") or [])[:3]:
        lead = e["outcomes"][0]
        chips.append({
            "label": (lead["label"] if not e["binary"] and lead.get("label") else "Yes"),
            "value": f"{lead['pct']:.0f}%",
            "delta": e["title"][:42] + ("…" if len(e["title"]) > 42 else ""),
            "dir": direction(lead.get("change")),
            "symbol": None,
            "event": e["id"],
        })
    return chips


def chips_kalshi_categories(ctx: dict) -> list[dict]:
    return [
        {
            "label": c["name"],
            "value": f"{c['share_pct']:.0f}%",
            "delta": "of trading",
            "dir": "flat",
            "symbol": None,
        }
        for c in ((ctx.get("kalshi") or {}).get("categories") or [])[:4]
    ]


def chips_kalshi_movers(ctx: dict) -> list[dict]:
    chips = []
    for m in ((ctx.get("kalshi") or {}).get("movers") or [])[:3]:
        name = m.get("label") or m["title"]
        chips.append({
            "label": name[:30] + ("…" if len(name) > 30 else ""),
            "value": f"{m['pct']:.0f}%",
            "delta": f"{m['change']:+.0f} pts",
            "dir": direction(m["change"]),
            "symbol": None,
            "event": m["event_id"],
        })
    return chips


# =========================================================
# Data-only fallback summaries (used when the model is unavailable)
# =========================================================
def _verb(pct: float | None) -> str:
    if pct is None or abs(pct) < 0.05:
        return "was little changed"
    return f"{'rose' if pct > 0 else 'fell'} {abs(pct):.2f}%"


def fallback_stock_snapshot(ctx: dict) -> tuple[str, str]:
    q = ctx["quotes"]
    spx, dji, ndq, vix = (q.get(s) for s in ("^GSPC", "^DJI", "^IXIC", "^VIX"))
    if not spx:
        return "Market data is unavailable right now", ""
    headline = f"The S&P 500 {_verb(spx.get('change_pct'))} to {level(spx)}"
    parts = [f"The S&P 500 {_verb(spx.get('change_pct'))}, finishing at {level(spx)}."]
    if dji and ndq:
        parts.append(
            f"The Dow {_verb(dji.get('change_pct'))} and the technology-heavy "
            f"Nasdaq {_verb(ndq.get('change_pct'))}."
        )
    stats = ctx.get("sector_stats") or {}
    if stats.get("total"):
        parts.append(f"{stats['up']} of {stats['total']} sectors rose.")
    if vix:
        parts.append(
            f"The VIX volatility gauge stands at {vix['price']:.2f}, a "
            f"\"{vix_mood(vix['price']).lower()}\" reading."
        )
    return headline, " ".join(parts)


def fallback_stock_sectors(ctx: dict) -> tuple[str, str]:
    stats = ctx.get("sector_stats") or {}
    sectors = stats.get("sorted") or []
    if not sectors:
        return "Sector data is unavailable right now", ""
    best, worst = sectors[0], sectors[-1]
    headline = f"{best['name']} led and {worst['name']} lagged"
    summary = (
        f"{stats['up']} of {stats['total']} sectors rose. {best['name']} was "
        f"the strongest at {signed(best['change_pct'])}, while {worst['name']} "
        f"was the weakest at {signed(worst['change_pct'])}. Overall, "
        f"{stats['pattern']}."
    )
    return headline, summary


def fallback_stock_mood(ctx: dict) -> tuple[str, str]:
    vix = ctx["quotes"].get("^VIX")
    if not vix:
        return "Volatility data is unavailable right now", ""
    mood = vix_mood(vix["price"])
    headline = f"Investor mood reads \"{mood.lower()}\" with the VIX at {vix['price']:.2f}"
    summary = (
        f"The VIX, Wall Street's fear gauge, is at {vix['price']:.2f}, "
        f"{updown(vix.get('change_pct'))} on the day. Readings below 15 are "
        "considered calm, 15 to 20 cautious, 20 to 30 uneasy, and above 30 "
        "fearful."
    )
    return headline, summary


def fallback_generic(ctx: dict) -> tuple[str, str]:
    return (
        "The written summary is unavailable right now",
        "The numbers on this page are live and verified, but the local AI "
        "model could not write this section. Check that Ollama is running, "
        "then press Refresh.",
    )


def fallback_crypto_snapshot(ctx: dict) -> tuple[str, str]:
    q = ctx["quotes"]
    btc, eth = q.get("BTC-USD"), q.get("ETH-USD")
    if not btc:
        return "Crypto data is unavailable right now", ""
    headline = f"Bitcoin {_verb(btc.get('change_pct'))} over 24 hours to {level(btc)}"
    parts = [
        f"Bitcoin {_verb(btc.get('change_pct'))} over the last 24 hours and "
        f"trades at {level(btc)}."
    ]
    if eth:
        parts.append(
            f"Ethereum {_verb(eth.get('change_pct'))} to {level(eth)}."
        )
    stats = ctx.get("coin_stats") or {}
    if stats.get("total"):
        parts.append(
            f"{stats['up']} of {stats['total']} tracked coins rose."
        )
    fng = ctx.get("fng")
    if fng:
        parts.append(
            f"The Crypto Fear & Greed Index reads {fng['value']} out of 100 "
            f"(\"{fng['label']}\")."
        )
    return headline, " ".join(parts)


def fallback_crypto_alts(ctx: dict) -> tuple[str, str]:
    stats = ctx.get("coin_stats") or {}
    alts = stats.get("alts") or []
    if not alts:
        return "Altcoin data is unavailable right now", ""
    best, worst = alts[0], alts[-1]
    headline = f"{best['name']} led the altcoins while {worst['name']} lagged"
    summary = (
        f"Among the tracked altcoins, {best['name']} was strongest at "
        f"{signed(best['change_pct'])} over 24 hours and {worst['name']} was "
        f"weakest at {signed(worst['change_pct'])}. "
        f"{stats['up']} of {stats['total']} tracked coins rose."
    )
    return headline, summary


def fallback_kalshi_top(ctx: dict) -> tuple[str, str]:
    events = (ctx.get("kalshi") or {}).get("events") or []
    if not events:
        return "Kalshi data is unavailable right now", ""
    top = events[0]
    lead = top["outcomes"][0]
    headline = f"The busiest question on Kalshi: {top['title']}"
    if top["binary"]:
        detail = f"Traders put the chance of yes at about {lead['pct']:.0f}%."
    else:
        detail = f"The current favorite is {lead['label']} at about {lead['pct']:.0f}%."
    summary = (
        f"\"{top['title']}\" was the most traded question in the last 24 "
        f"hours, with {top['volume_24h']:,} contracts changing hands. {detail}"
    )
    return headline, summary


def fallback_kalshi_categories(ctx: dict) -> tuple[str, str]:
    cats = (ctx.get("kalshi") or {}).get("categories") or []
    if not cats:
        return "Kalshi data is unavailable right now", ""
    top = cats[0]
    headline = f"{top['name']} markets drew the most trading"
    listed = ", ".join(f"{c['name']} ({c['share_pct']:.0f}%)" for c in cats[:4])
    return headline, f"Share of contracts traded in the last 24 hours: {listed}."


def fallback_kalshi_movers(ctx: dict) -> tuple[str, str]:
    movers = (ctx.get("kalshi") or {}).get("movers") or []
    if not movers:
        return (
            "No big shifts in odds today",
            "No actively traded market moved by more than a few points in the "
            "last 24 hours.",
        )
    m = movers[0]
    name = f"{m['label']} in \"{m['title']}\"" if m.get("label") else f"\"{m['title']}\""
    headline = f"The biggest shift: {m.get('label') or m['title']}"
    summary = (
        f"The chance for {name} moved from {m['prev_pct']:.0f}% to "
        f"{m['pct']:.0f}% in the last 24 hours."
    )
    return headline, summary
