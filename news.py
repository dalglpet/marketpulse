"""
News context from a local SearXNG instance.

Search results and article text are UNTRUSTED input: they come from arbitrary
websites. This module therefore

  * only fetches public http(s) URLs (no localhost, private or link-local
    addresses, no odd ports, no credentials in the URL) and re-checks every
    redirect hop, which blocks server-side request forgery (SSRF);
  * caps download size and time, and only parses HTML/text responses;
  * hands the text to the LLM clearly fenced as data, never as instructions.
"""

import ipaddress
import logging
import re
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from urllib.parse import urljoin, urlsplit

import requests
import trafilatura

from config import (
    ARTICLE_FETCH_TIMEOUT,
    ARTICLE_MAX_BYTES,
    NEWS_TTL,
    SEARXNG_TIMEOUT,
    SEARXNG_URL,
)

log = logging.getLogger(__name__)

_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36"
)
_MAX_REDIRECTS = 3
_ALLOWED_PORTS = {None, 80, 443}

# Article downloads go to arbitrary websites, so this session ignores the
# environment entirely: no ~/.netrc credentials and no proxy settings can
# ever be attached to a request for someone else's page.
_web = requests.Session()
_web.trust_env = False
_web.max_redirects = 0

_cache_lock = threading.Lock()
_search_cache: dict[tuple, tuple[float, list[dict]]] = {}
_article_cache: dict[str, tuple[float, str | None]] = {}

# Outlets that do original markets reporting get a ranking boost.
_TRUSTED_SOURCES = (
    "reuters.com", "apnews.com", "bloomberg.com", "cnbc.com", "wsj.com",
    "ft.com", "marketwatch.com", "barrons.com", "finance.yahoo.com",
    "investopedia.com", "nytimes.com", "washingtonpost.com", "bbc.com",
    "bbc.co.uk", "axios.com", "economist.com", "fortune.com", "forbes.com",
    "businessinsider.com", "thestreet.com", "investors.com", "morningstar.com",
    "coindesk.com", "cointelegraph.com", "theblock.co", "decrypt.co",
    "npr.org", "cnn.com", "politico.com", "seekingalpha.com",
)

# Headline patterns that are promotion or noise rather than news.
_JUNK_RE = re.compile(
    r"presale|pre-sale|price prediction|to buy (right )?now|best crypto|"
    r"\b\d{2,5}x\b|casino|sponsored|press release|airdrop|giveaway|"
    r"millionaire|get rich|next big (crypto|coin)|could turn \$|"
    r"top \d+ (stocks|coins|cryptos|altcoins)|stocks? to buy|"
    r"should you buy|is it too late|motley fool|"
    r"horoscope|coupon|promo code",
    re.IGNORECASE,
)

# Non-US market live blogs that swamp "stock market today" searches.
_FOREIGN_MARKET_RE = re.compile(
    r"\b(sensex|nifty|bse|nse|ftse|dax|nikkei|hang seng|asx|kospi|"
    r"shanghai composite|tsx|ibovespa|dalal street|rupee)\b",
    re.IGNORECASE,
)


# =========================================================
# URL safety (SSRF guard)
# =========================================================
def _ip_is_public(ip_text: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_text)
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return not (
        ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
        or ip.is_reserved or ip.is_unspecified
        or (ip.version == 4 and ip in ipaddress.ip_network("100.64.0.0/10"))
    )


def is_safe_public_url(url: str) -> bool:
    """True only for plain http(s) URLs whose host resolves to public IPs."""
    if not isinstance(url, str) or len(url) > 2000:
        return False
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return False
    if parts.scheme not in ("http", "https"):
        return False
    if parts.username or parts.password:
        return False
    host = (parts.hostname or "").strip(".").lower()
    if not host or port not in _ALLOWED_PORTS:
        return False
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
        return False
    try:
        infos = socket.getaddrinfo(host, port or 443, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError):
        return False
    addresses = {info[4][0] for info in infos}
    return bool(addresses) and all(_ip_is_public(a) for a in addresses)


def safe_link(url: str) -> str | None:
    """A URL that is safe to render as a link (http/https only), else None."""
    if not isinstance(url, str):
        return None
    url = url.strip()
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    if parts.username or parts.password or len(url) > 600:
        return None
    return url


def _fetch_html(url: str) -> str | None:
    """Download a page with redirect re-validation and a hard size cap."""
    current = url
    for _ in range(_MAX_REDIRECTS + 1):
        if not is_safe_public_url(current):
            log.info("blocked unsafe article URL: %s", current[:120])
            return None
        with _web.get(
            current,
            headers={"User-Agent": _UA, "Accept": "text/html,application/xhtml+xml"},
            timeout=(4, ARTICLE_FETCH_TIMEOUT),
            allow_redirects=False,
            stream=True,
        ) as resp:
            if resp.is_redirect or resp.is_permanent_redirect:
                location = resp.headers.get("Location")
                if not location:
                    return None
                current = urljoin(current, location)
                continue
            if resp.status_code != 200:
                return None
            ctype = resp.headers.get("Content-Type", "").lower()
            if ctype and "html" not in ctype and "text/plain" not in ctype:
                return None
            chunks, size = [], 0
            deadline = time.time() + ARTICLE_FETCH_TIMEOUT + 2
            for chunk in resp.iter_content(chunk_size=32_768):
                size += len(chunk)
                if size > ARTICLE_MAX_BYTES or time.time() > deadline:
                    break
                chunks.append(chunk)
            raw = b"".join(chunks)
            encoding = resp.encoding or "utf-8"
            try:
                return raw.decode(encoding, errors="replace")
            except LookupError:
                return raw.decode("utf-8", errors="replace")
    return None


def fetch_article_text(url: str, max_chars: int = 900) -> str | None:
    """Lead text of a news article, or None. Cached for NEWS_TTL."""
    now = time.time()
    with _cache_lock:
        hit = _article_cache.get(url)
        if hit and now - hit[0] < NEWS_TTL:
            return hit[1]
    text = None
    try:
        html = _fetch_html(url)
        if html:
            extracted = trafilatura.extract(
                html, include_comments=False, include_tables=False,
            )
            if extracted:
                text = _tidy(extracted)[:max_chars] or None
    except Exception as e:
        log.info("article fetch failed for %s: %s", url[:100], e)
    with _cache_lock:
        if len(_article_cache) > 400:
            _article_cache.clear()
        _article_cache[url] = (now, text)
    return text


# =========================================================
# Search
# =========================================================
def _tidy(text: str) -> str:
    """Collapse whitespace and drop control characters."""
    text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", " ", text or "")
    return re.sub(r"\s+", " ", text).strip()


def _source_of(url: str) -> str:
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def _published(raw) -> tuple[str | None, float | None]:
    """(short label, age in hours) from a SearXNG publishedDate."""
    if not raw or not isinstance(raw, str):
        return None, None
    try:
        when = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None, None
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    age_h = (datetime.now(timezone.utc) - when).total_seconds() / 3600
    return f"{when.strftime('%b')} {when.day}", max(age_h, 0)


def _searxng(query: str, time_range: str, news: bool) -> list[dict]:
    params = {"q": query, "format": "json", "language": "en"}
    if time_range:
        params["time_range"] = time_range
    if news:
        params["categories"] = "news"
    resp = requests.get(
        f"{SEARXNG_URL}/search", params=params, timeout=SEARXNG_TIMEOUT,
    )
    resp.raise_for_status()
    out = []
    for r in resp.json().get("results", [])[:14]:
        url = safe_link(r.get("url") or "")
        title = _tidy(r.get("title") or "")[:220]
        if not url or not title:
            continue
        label, age_h = _published(r.get("publishedDate"))
        out.append({
            "title": title,
            "snippet": _tidy(r.get("content") or "")[:420],
            "url": url,
            "source": _source_of(url),
            "published": label,
            "age_hours": age_h,
        })
    return out


def search(query: str, *, time_range: str = "day", news: bool = True) -> list[dict]:
    """One SearXNG query, cached. Falls back to a wider window if it is thin."""
    key = (query, time_range, news)
    now = time.time()
    with _cache_lock:
        hit = _search_cache.get(key)
        if hit and now - hit[0] < NEWS_TTL:
            return hit[1]
    results: list[dict] = []
    try:
        results = _searxng(query, time_range, news)
        if len(results) < 4 and time_range == "day":
            wider = _searxng(query, "week", news)
            seen = {r["url"] for r in results}
            results += [r for r in wider if r["url"] not in seen]
    except Exception as e:
        log.warning("SearXNG failed for %r: %s", query, e)
    with _cache_lock:
        if len(_search_cache) > 200:
            _search_cache.clear()
        if results:
            _search_cache[key] = (now, results)
    return results


def _title_key(title: str) -> str:
    words = re.findall(r"[a-z0-9]+", title.lower())
    return " ".join(words[:8])


def _score(item: dict, must_terms: tuple[str, ...]) -> float:
    text = f"{item['title']} {item['snippet']}".lower()
    score = 0.0
    if any(item["source"].endswith(t) for t in _TRUSTED_SOURCES):
        score += 3
    score += min(sum(1 for term in must_terms if term in text), 4) * 0.8
    if item.get("age_hours") is not None:
        score += 1.5 if item["age_hours"] <= 24 else (0.5 if item["age_hours"] <= 72 else -1)
    if len(item["snippet"]) > 120:
        score += 0.5
    return score


def gather(
    queries: list[str],
    *,
    relevance_terms: tuple[str, ...] = (),
    max_items: int = 7,
    fetch_bodies: int = 4,
    us_only: bool = False,
    on_progress=None,
    extra_headlines: int = 0,
    breadth_queries: tuple[str, ...] = (),
) -> list[dict]:
    """Search, dedupe, rank, and enrich the best results with article text.

    Returns a numbered list of items:
        {n, title, snippet, body, url, source, published}

    With `extra_headlines`, up to that many further results follow, marked
    "headline_only": their titles give the model a sense of what else is in
    the news without the cost of reading them. `breadth_queries` are wider
    searches that feed only those extra headlines.
    """
    found: list[dict] = []
    wider: list[dict] = []
    breadth = [q for q in breadth_queries if q not in queries] if extra_headlines else []
    if queries or breadth:
        with ThreadPoolExecutor(max_workers=min(4, len(queries) + len(breadth))) as pool:
            futures = {pool.submit(search, q): q for q in list(queries) + breadth}
            for fut in as_completed(futures):
                try:
                    (wider if futures[fut] in breadth else found).extend(fut.result())
                except Exception as e:
                    log.warning("search task failed: %s", e)

    seen_urls: set[str] = set()
    seen_titles: set[str] = set()

    def fresh(results: list[dict]) -> list[dict]:
        """Drop duplicates, promotional junk and (optionally) foreign markets."""
        kept = []
        for item in results:
            key = _title_key(item["title"])
            if item["url"] in seen_urls or key in seen_titles:
                continue
            text = f"{item['title']} {item['snippet']}"
            if _JUNK_RE.search(text):
                continue
            if us_only and _FOREIGN_MARKET_RE.search(text):
                continue
            seen_urls.add(item["url"])
            seen_titles.add(key)
            kept.append(item)
        return kept

    unique = fresh(found)

    if relevance_terms:
        relevant = [
            i for i in unique
            if any(t in f"{i['title']} {i['snippet']}".lower() for t in relevance_terms)
        ]
        # A keyword filter is coarse: keep everything rather than starve a section.
        if len(relevant) >= 3:
            unique = relevant

    unique.sort(key=lambda i: _score(i, relevance_terms), reverse=True)
    chosen = unique[:max_items]
    if on_progress:
        on_progress("reading", len(chosen))

    to_fetch = chosen[:fetch_bodies]
    bodies: dict[str, str | None] = {}
    if to_fetch:
        with ThreadPoolExecutor(max_workers=len(to_fetch)) as pool:
            fmap = {pool.submit(fetch_article_text, i["url"]): i["url"] for i in to_fetch}
            for fut in as_completed(fmap):
                try:
                    bodies[fmap[fut]] = fut.result()
                except Exception:
                    bodies[fmap[fut]] = None

    items = []
    for n, item in enumerate(chosen, 1):
        items.append({
            "n": n,
            "title": item["title"],
            "snippet": item["snippet"],
            "body": bodies.get(item["url"]) or "",
            "url": item["url"],
            "source": item["source"],
            "published": item["published"],
        })

    if extra_headlines > 0:
        # Leftovers from this section's searches, then the wider searches.
        pool = unique[max_items:] + fresh(wider)
        pool = [i for i in pool if i.get("age_hours") is None or i["age_hours"] <= 96]
        pool.sort(key=lambda i: _score(i, relevance_terms), reverse=True)
        per_source: dict[str, int] = {i["source"]: 1 for i in items}
        for item in pool:
            if len(items) >= len(chosen) + extra_headlines:
                break
            # Breadth means different outlets, not ten takes from one.
            if per_source.get(item["source"], 0) >= 2:
                continue
            per_source[item["source"]] = per_source.get(item["source"], 0) + 1
            items.append({
                "n": len(items) + 1,
                "title": item["title"],
                "snippet": "",
                "body": "",
                "url": item["url"],
                "source": item["source"],
                "published": item["published"],
                "headline_only": True,
            })
    return items


def format_for_prompt(items: list[dict], body_chars: int = 700) -> str:
    """Numbered news block for an LLM prompt."""
    if not items:
        return "(no relevant news items were found)"
    lines, titles = [], []
    for item in items:
        when = f", {item['published']}" if item.get("published") else ""
        if item.get("headline_only"):
            titles.append(f"[{item['n']}] ({item['source']}{when}) {item['title']}")
            continue
        text = (item["body"] or item["snippet"])[:body_chars]
        lines.append(f"[{item['n']}] ({item['source']}{when}) {item['title']}\n    {text}")
    if titles:
        lines.append(
            "MORE HEADLINES (titles only; these articles were not read, so "
            "report nothing beyond what a title itself says)"
        )
        lines += titles
    return "\n".join(lines)


def count_read(items: list[dict]) -> int:
    """How many items were read in full (not just seen as a headline)."""
    return sum(1 for i in items if not i.get("headline_only"))


def public_sources(items: list[dict], cited: set[int] | None = None) -> list[dict]:
    """The fields of each item that are safe and useful to show in the UI.

    Headline-only items are listed only when the text actually cites them.
    """
    return [
        {
            "n": i["n"],
            "title": i["title"],
            "url": i["url"],
            "source": i["source"],
            "published": i["published"],
        }
        for i in items
        if not i.get("headline_only") or (cited and i["n"] in cited)
    ]
