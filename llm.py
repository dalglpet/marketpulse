"""
Ollama client.

Two calls are used by the app:

  chat_json(...)   structured output: the model must return JSON matching a
                   schema, so there is no free-form formatting to clean up.
  chat_text(...)   plain streamed text, for the "Ask" box.

Both stream tokens so the UI can show the answer being written.
"""

import json
import logging
import re
import threading
import time

import requests

from config import (
    LLM_CONCURRENCY,
    LLM_KEEP_ALIVE,
    LLM_NUM_CTX,
    LLM_TEMPERATURE,
    MODEL,
    MODEL_FALLBACKS,
    OLLAMA_CONNECT_TIMEOUT,
    OLLAMA_READ_TIMEOUT,
    OLLAMA_URL,
)

log = logging.getLogger(__name__)

MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/\-]{0,79}$")

_slots = threading.BoundedSemaphore(LLM_CONCURRENCY)
_lock = threading.Lock()
_models_cache: tuple[float, list[dict]] = (0.0, [])
_caps_cache: dict[str, list[str]] = {}
_session = requests.Session()


class LLMError(RuntimeError):
    """Raised when Ollama is unreachable or returns something unusable."""


def list_models(max_age: float = 30) -> list[dict]:
    """Installed chat-capable models: [{name, size_gb, params}]."""
    global _models_cache
    now = time.time()
    with _lock:
        if now - _models_cache[0] < max_age and _models_cache[1]:
            return _models_cache[1]
    try:
        resp = _session.get(f"{OLLAMA_URL}/api/tags", timeout=4)
        resp.raise_for_status()
        raw = resp.json().get("models", [])
    except Exception as e:
        log.warning("Ollama model list failed: %s", e)
        return []
    models = []
    for m in raw:
        name = str(m.get("name", ""))
        details = m.get("details") or {}
        family = str(details.get("family", "")).lower()
        if not MODEL_NAME_RE.match(name) or "embed" in name or "bert" in family:
            continue
        models.append({
            "name": name,
            "size_gb": round((m.get("size") or 0) / 1e9, 1),
            "params": str(details.get("parameter_size", "")),
        })
    with _lock:
        _models_cache = (now, models)
    return models


def resolve_model(requested: str | None = None) -> str:
    """Pick the model to use: the requested one if installed, else the
    configured default, else the best installed fallback."""
    installed = [m["name"] for m in list_models()]
    for candidate in (requested, MODEL):
        if candidate and candidate in installed:
            return candidate
    for candidate in MODEL_FALLBACKS:
        if candidate in installed:
            return candidate
    if installed:
        return installed[0]
    return requested or MODEL


def _capabilities(model: str) -> list[str]:
    with _lock:
        if model in _caps_cache:
            return _caps_cache[model]
    caps: list[str] = []
    try:
        resp = _session.post(f"{OLLAMA_URL}/api/show", json={"model": model}, timeout=6)
        if resp.ok:
            caps = list(resp.json().get("capabilities") or [])
    except Exception as e:
        log.debug("capabilities lookup failed for %s: %s", model, e)
    with _lock:
        _caps_cache[model] = caps
    return caps


def _stream_chat(body: dict, on_token=None) -> tuple[str, dict]:
    """POST /api/chat with streaming; returns (full text, final stats)."""
    text_parts: list[str] = []
    stats: dict = {}
    with _slots:
        try:
            with _session.post(
                f"{OLLAMA_URL}/api/chat",
                json=body,
                stream=True,
                timeout=(OLLAMA_CONNECT_TIMEOUT, OLLAMA_READ_TIMEOUT),
            ) as resp:
                if resp.status_code == 404:
                    raise LLMError(
                        f"The model '{body['model']}' is not installed in Ollama."
                    )
                resp.raise_for_status()
                for line in resp.iter_lines():
                    if not line:
                        continue
                    try:
                        chunk = json.loads(line)
                    except ValueError:
                        continue
                    if chunk.get("error"):
                        raise LLMError(str(chunk["error"])[:200])
                    piece = (chunk.get("message") or {}).get("content") or ""
                    if piece:
                        text_parts.append(piece)
                        if on_token:
                            on_token(piece)
                    if chunk.get("done"):
                        stats = chunk
                        break
        except requests.ConnectionError as e:
            raise LLMError(
                "Could not reach Ollama. Is it running (ollama serve)?"
            ) from e
        except requests.Timeout as e:
            raise LLMError("Ollama took too long to respond.") from e
        except requests.HTTPError as e:
            raise LLMError(f"Ollama returned an error ({e.response.status_code}).") from e
    return "".join(text_parts), stats


def _request_body(model: str, system: str, user: str, *, max_tokens: int,
                  temperature: float) -> dict:
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "stream": True,
        "keep_alive": LLM_KEEP_ALIVE,
        "options": {
            "temperature": temperature,
            "num_ctx": LLM_NUM_CTX,
            "num_predict": max_tokens,
        },
    }
    # Reasoning models think out loud by default, which triples the wait for
    # no gain on a summarising task. Turn it off where it exists.
    if "thinking" in _capabilities(model):
        body["think"] = False
    return body


def _tokens_per_sec(stats: dict) -> float | None:
    count, dur = stats.get("eval_count"), stats.get("eval_duration")
    if count and dur:
        return round(count / (dur / 1e9), 1)
    return None


def chat_json(
    system: str,
    user: str,
    schema: dict,
    *,
    model: str,
    max_tokens: int = 900,
    temperature: float = LLM_TEMPERATURE,
    on_text=None,
) -> tuple[dict, dict]:
    """Ask for JSON matching `schema`. Returns (parsed object, stats).

    `on_text(raw_so_far)` is called as the JSON streams in, so callers can
    surface a live preview.
    """
    body = _request_body(model, system, user, max_tokens=max_tokens,
                         temperature=temperature)
    body["format"] = schema

    buffer: list[str] = []
    last_emit = [0.0]

    def handle(piece: str) -> None:
        buffer.append(piece)
        if on_text and time.time() - last_emit[0] > 0.12:
            last_emit[0] = time.time()
            on_text("".join(buffer))

    t0 = time.time()
    raw, stats = _stream_chat(body, handle)
    parsed = _parse_json(raw)
    if parsed is None:
        log.warning("model returned unparseable JSON: %s", raw[:240])
        raise LLMError("The model returned a malformed answer.")
    return parsed, {
        "model": model,
        "seconds": round(time.time() - t0, 1),
        "tokens": stats.get("eval_count"),
        "tokens_per_sec": _tokens_per_sec(stats),
        "truncated": stats.get("done_reason") == "length",
    }


def chat_text(
    system: str,
    user: str,
    *,
    model: str,
    max_tokens: int = 500,
    temperature: float = LLM_TEMPERATURE,
    on_token=None,
) -> tuple[str, dict]:
    body = _request_body(model, system, user, max_tokens=max_tokens,
                         temperature=temperature)
    t0 = time.time()
    text, stats = _stream_chat(body, on_token)
    return text.strip(), {
        "model": model,
        "seconds": round(time.time() - t0, 1),
        "tokens": stats.get("eval_count"),
        "tokens_per_sec": _tokens_per_sec(stats),
    }


def _closers(text: str) -> str | None:
    """The characters needed to close every string/array/object left open."""
    stack: list[str] = []
    in_string = escaped = False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]":
            if not stack or stack.pop() != ch:
                return None
    return ('"' if in_string else "") + "".join(reversed(stack))


def _repair_truncated(raw: str) -> dict | None:
    """Salvage JSON that was cut off mid-answer (the token limit was hit).

    Walks backwards to the last point where closing the open brackets yields
    valid JSON, so every field the model finished is kept.
    """
    start = raw.find("{")
    if start < 0:
        return None
    raw = raw[start:]
    cuts = [len(raw)] + [
        i + 1 for i in range(len(raw) - 1, 0, -1) if raw[i] in '}]",'
    ][:400]
    for cut in cuts:
        candidate = raw[:cut].rstrip().rstrip(",")
        closers = _closers(candidate)
        if closers is None:
            continue
        try:
            value = json.loads(candidate + closers)
        except ValueError:
            continue
        if isinstance(value, dict) and value:
            return value
    return None


def _parse_json(raw: str) -> dict | None:
    raw = (raw or "").strip()
    if raw.startswith("```"):
        raw = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", raw)
    try:
        value = json.loads(raw)
    except ValueError:
        value = None
        match = re.search(r"\{.*\}", raw, re.DOTALL)
        if match:
            try:
                value = json.loads(match.group(0))
            except ValueError:
                value = None
        if value is None:
            value = _repair_truncated(raw)
    return value if isinstance(value, dict) else None


_PARTIAL_FIELD = r'"%s"\s*:\s*"((?:[^"\\]|\\.)*)'


def partial_field(raw: str, field: str) -> str:
    """Best-effort value of a string field from JSON that is still streaming."""
    match = re.search(_PARTIAL_FIELD % re.escape(field), raw, re.DOTALL)
    if not match:
        return ""
    text = match.group(1)
    text = re.sub(r"\\u[0-9a-fA-F]{0,3}$|\\$", "", text)   # half-written escape
    try:
        return json.loads(f'"{text}"')
    except ValueError:
        return text.replace('\\"', '"').replace("\\n", " ")
