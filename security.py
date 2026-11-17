"""
Security hardening for the local dashboard.

The app only listens on 127.0.0.1, but "local only" is not the same as
"safe": any web page open in the same browser can try to send requests to
http://127.0.0.1:5000. This module closes those holes.

  * Host allow-list      blocks DNS-rebinding (a hostile site pointing its
                         own domain at 127.0.0.1 to read local data).
  * Same-origin POSTs    blocks cross-site request forgery: another site
                         cannot make your machine run the LLM or searches.
  * Security headers     a strict Content-Security-Policy (no inline or
                         third-party scripts), no framing, no MIME sniffing.
  * Rate limits          a runaway tab cannot hammer Yahoo, Kalshi or Ollama.
  * Small request bodies and generic error messages (no stack traces or
    internal details sent to the browser).
"""

import logging
import threading
import time
from collections import deque

from flask import Flask, jsonify, request

from config import HOST, PORT

log = logging.getLogger(__name__)

CSRF_HEADER = "X-Market-Pulse"
MAX_BODY_BYTES = 8 * 1024

_ALLOWED_HOSTS = {
    f"127.0.0.1:{PORT}", f"localhost:{PORT}", f"[::1]:{PORT}",
}
if PORT == 80:
    _ALLOWED_HOSTS |= {"127.0.0.1", "localhost", "[::1]"}
_ALLOWED_ORIGINS = {f"http://{h}" for h in _ALLOWED_HOSTS}

CONTENT_SECURITY_POLICY = "; ".join([
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self' https://fonts.googleapis.com",
    "font-src 'self' https://fonts.gstatic.com",
    "img-src 'self' data:",
    "connect-src 'self'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
    "frame-ancestors 'none'",
])

# requests allowed per window (seconds), per route group
_LIMITS: dict[str, tuple[int, int]] = {
    "generate": (8, 60),
    "ask": (12, 60),
    "explain": (15, 60),
    "search": (60, 60),
    "data": (240, 60),
}
_hits: dict[str, deque] = {name: deque() for name in _LIMITS}
_hits_lock = threading.Lock()


def rate_limited(group: str) -> bool:
    """True if this request should be rejected for exceeding the group's limit."""
    limit, window = _LIMITS[group]
    now = time.time()
    with _hits_lock:
        hits = _hits[group]
        while hits and now - hits[0] > window:
            hits.popleft()
        if len(hits) >= limit:
            return True
        hits.append(now)
        return False


def too_many():
    resp = jsonify({"error": "Too many requests. Please wait a moment."})
    resp.status_code = 429
    resp.headers["Retry-After"] = "20"
    return resp


def init_security(app: Flask) -> None:
    app.config["MAX_CONTENT_LENGTH"] = MAX_BODY_BYTES
    app.config["JSON_SORT_KEYS"] = False

    @app.before_request
    def _guard():
        host = (request.host or "").lower()
        if host not in _ALLOWED_HOSTS:
            log.warning("rejected request with Host %r", host[:80])
            return jsonify({"error": "Unknown host."}), 400

        if request.method in ("GET", "HEAD", "OPTIONS"):
            # Never serve data to another site's page (defence in depth: the
            # browser's same-origin policy already hides the response).
            site = request.headers.get("Sec-Fetch-Site")
            if site == "cross-site" and request.path.startswith("/api/"):
                return jsonify({"error": "Cross-site requests are not allowed."}), 403
            return None

        # State-changing requests must come from this app's own pages.
        origin = request.headers.get("Origin")
        if origin is not None and origin.lower() not in _ALLOWED_ORIGINS:
            log.warning("rejected POST from origin %r", origin[:120])
            return jsonify({"error": "Cross-site requests are not allowed."}), 403
        if request.headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none"):
            return jsonify({"error": "Cross-site requests are not allowed."}), 403
        # A custom header cannot be sent cross-site without a CORS preflight,
        # which this app never approves.
        if request.headers.get(CSRF_HEADER) != "1":
            return jsonify({"error": "Missing request header."}), 403
        if request.content_length and not request.is_json:
            return jsonify({"error": "JSON body required."}), 415
        return None

    @app.after_request
    def _headers(resp):
        resp.headers["Content-Security-Policy"] = CONTENT_SECURITY_POLICY
        resp.headers["X-Content-Type-Options"] = "nosniff"
        resp.headers["X-Frame-Options"] = "DENY"
        resp.headers["Referrer-Policy"] = "no-referrer"
        resp.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        resp.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        resp.headers["Permissions-Policy"] = (
            "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
        )
        if request.path.startswith("/api/") or request.path == "/health":
            resp.headers["Cache-Control"] = "no-store"
        resp.headers.pop("Server", None)
        return resp

    @app.errorhandler(404)
    def _not_found(_e):
        return jsonify({"error": "Not found."}), 404

    @app.errorhandler(405)
    def _bad_method(_e):
        return jsonify({"error": "Method not allowed."}), 405

    @app.errorhandler(413)
    def _too_large(_e):
        return jsonify({"error": "Request too large."}), 413

    @app.errorhandler(Exception)
    def _unhandled(e):
        # Log the detail locally; never send internals to the browser.
        log.exception("unhandled error on %s", request.path)
        return jsonify({"error": "Something went wrong."}), 500


def bind_address() -> tuple[str, int]:
    """The app is local-only by design; it never binds to a public interface."""
    return HOST, PORT
