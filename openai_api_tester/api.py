"""Client for OpenAI-compatible HTTP APIs (model health checks)."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import datetime

import requests

DEFAULT_TIMEOUT = 30
CHAT_TIMEOUT = 60

HTTP_URL_RE = re.compile(r"^https?://[^\s/?#]+(/[^\s]*)?$", re.IGNORECASE)


@dataclass
class ModelInfo:
    id: str
    owned_by: str = ""
    created: str = ""  # human-readable, e.g. "2024-06-01"

    def to_dict(self) -> dict:
        return {"id": self.id, "owned_by": self.owned_by, "created": self.created}


@dataclass
class TestResult:
    ok: bool
    kind: str  # "models" | "chat"
    url_used: str = ""
    status_code: int | None = None
    latency_ms: float = 0.0
    models: list = field(default_factory=list)
    error: str | None = None
    raw_sample: str = ""

    def summary(self) -> str:
        if self.ok:
            return f"OK in {self.latency_ms:.0f} ms"
        return self.error or "failed"


def normalize_base_url(url: str) -> str:
    url = (url or "").strip()
    if not url:
        raise ValueError("Base URL is required.")
    if not re.match(r"^https?://", url, re.IGNORECASE):
        # Convenience: prepend https:// when the scheme is missing.
        url = "https://" + url
    url = url.rstrip("/")
    if not HTTP_URL_RE.match(url):
        raise ValueError("URL must be an absolute http:// or https:// URL with no spaces.")
    return url


def resolve_api_key(key_mode: str, key: str | None, env_var: str | None) -> str:
    """Resolve the API key; raises ValueError with a readable message."""
    import os

    if key_mode == "direct":
        if not key:
            raise ValueError("No API key provided.")
        return key
    if key_mode == "env":
        if not env_var:
            raise ValueError("No environment variable name provided.")
        value = os.environ.get(env_var)
        if not value:
            raise ValueError(f"Environment variable '{env_var}' is not set or is empty.")
        return value
    raise ValueError(f"Unknown key mode {key_mode!r}.")


def _fmt_created(value) -> str:
    if value is None:
        return ""
    try:
        if isinstance(value, str) and value.isdigit():
            value = int(value)
        if isinstance(value, (int, float)):
            return datetime.fromtimestamp(value).strftime("%Y-%m-%d")
        return str(value)
    except Exception:
        return str(value)


def parse_models(payload) -> list | None:
    """Extract model info from a /models response. Returns None if shape is wrong."""
    if not isinstance(payload, dict):
        return None
    object_val = payload.get("object")
    data = payload.get("data")
    if not (isinstance(data, list) and (object_val is None or object_val == "list")):
        return None
    models = []
    for item in data:
        if isinstance(item, dict):
            mid = item.get("id")
            if mid:
                models.append(
                    ModelInfo(
                        id=str(mid),
                        owned_by=str(item.get("owned_by", "")),
                        created=_fmt_created(item.get("created")),
                    )
                )
    return models


def _headers(api_key: str) -> dict:
    return {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}


def _classify_error(request_exc: Exception | None, status: int | None, body: str) -> str:
    if request_exc is not None:
        if isinstance(request_exc, requests.exceptions.Timeout):
            return f"Request timed out ({DEFAULT_TIMEOUT}s)."
        if isinstance(request_exc, requests.exceptions.ConnectionError):
            return f"Connection error: {request_exc}"
        return f"Request error: {request_exc}"
    if status is not None:
        if status in (401, 403):
            return f"HTTP {status} - authentication failed. Check the API key."
        if status == 404:
            return "HTTP 404 Not Found"
        if 400 <= status < 500:
            return f"HTTP {status} - the endpoint rejected the request."
        if status >= 500:
            return f"HTTP {status} - the server returned an error ({body[:120]})."
        return f"HTTP {status}"
    return "Unexpected failure."


def fetch_models(base_url: str, api_key: str, timeout: int = DEFAULT_TIMEOUT, log=None) -> TestResult:
    """GET /models (trying the plain path, then /v1/models)."""
    base = normalize_base_url(base_url)
    headers = _headers(api_key)
    last_error = None
    last_latency = 0.0
    attempts = []

    # Try the exact base path first (handles endpoints that mount /models at
    # root), then /v1/models.
    for suffix in ("/models", "/v1/models"):
        path_url = base + suffix
        started = time.perf_counter()
        try:
            resp = requests.get(path_url, headers=headers, timeout=(10, timeout))
            latency = (time.perf_counter() - started) * 1000
            last_latency = latency
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError,
                requests.exceptions.RequestException) as e:
            attempts.append((path_url, None))
            last_error = _classify_error(e, None, "")
            continue
        attempts.append((path_url, resp.status_code))
        if resp.status_code == 200:
            try:
                payload = resp.json()
            except ValueError:
                return TestResult(
                    ok=False, kind="models", url_used=path_url,
                    status_code=200, latency_ms=latency,
                    error="Response was not valid JSON.",
                    raw_sample=resp.text[:300],
                )
            models = parse_models(payload)
            if models is None:
                return TestResult(
                    ok=False, kind="models", url_used=path_url,
                    status_code=200, latency_ms=latency,
                    error="Unexpected JSON shape: expected {\"object\": \"list\", \"data\": [...]}.",
                    raw_sample=resp.text[:300],
                )
            return TestResult(
                ok=True, kind="models", url_used=path_url,
                status_code=200, latency_ms=latency, models=models,
            )
        if resp.status_code in (401, 403):
            return TestResult(
                ok=False, kind="models", url_used=path_url,
                status_code=resp.status_code, latency_ms=latency,
                error=_classify_error(None, resp.status_code, resp.text),
                raw_sample=resp.text[:300],
            )
        if resp.status_code == 404:
            last_error = f"HTTP 404 Not Found at {path_url}"
            continue
        # 4xx/5xx other than 404: report immediately (no point trying /v1).
        return TestResult(
            ok=False, kind="models", url_used=path_url,
            status_code=resp.status_code, latency_ms=latency,
            error=_classify_error(None, resp.status_code, resp.text),
            raw_sample=resp.text[:300],
        )

    tried = " and ".join(u for u, _ in attempts)
    return TestResult(
        ok=False, kind="models", url_used=tried,
        status_code=None, latency_ms=last_latency,
        error=f"{last_error} (tried {tried})" if attempts else "No request was made.",
    )


def test_chat(base_url: str, api_key: str, model: str, timeout: int = CHAT_TIMEOUT) -> TestResult:
    """Send a 1-token chat completion; returns a TestResult with kind='chat'."""
    base = normalize_base_url(base_url)
    headers = {**_headers(api_key), "Content-Type": "application/json"}
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": "ping"}],
        "max_tokens": 1,
    }
    last_error = None
    last_latency = 0.0

    for suffix in ("/chat/completions", "/v1/chat/completions"):
        path_url = base + suffix
        started = time.perf_counter()
        try:
            resp = requests.post(path_url, headers=headers, json=payload,
                                 timeout=(10, timeout))
            latency = (time.perf_counter() - started) * 1000
            last_latency = latency
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError,
                requests.exceptions.RequestException) as e:
            last_error = _classify_error(e, None, "")
            continue
        if resp.status_code == 200:
            try:
                body = resp.json()
            except ValueError:
                return TestResult(ok=False, kind="chat", url_used=path_url,
                                  status_code=200, latency_ms=latency,
                                  error="Response was not valid JSON.",
                                  raw_sample=resp.text[:300])
            if isinstance(body, dict) and body.get("choices"):
                return TestResult(ok=True, kind="chat", url_used=path_url,
                                  status_code=200, latency_ms=latency)
            return TestResult(ok=False, kind="chat", url_used=path_url,
                              status_code=200, latency_ms=latency,
                              error="Response was 200 but had no choices.",
                              raw_sample=resp.text[:300])
        if resp.status_code in (401, 403):
            return TestResult(ok=False, kind="chat", url_used=path_url,
                              status_code=resp.status_code, latency_ms=latency,
                              error=_classify_error(None, resp.status_code, resp.text))
        if resp.status_code == 404:
            last_error = f"HTTP 404 Not Found at {path_url}"
            continue
        return TestResult(ok=False, kind="chat", url_used=path_url,
                          status_code=resp.status_code, latency_ms=latency,
                          error=_classify_error(None, resp.status_code, resp.text),
                          raw_sample=resp.text[:300])

    return TestResult(ok=False, kind="chat", url_used=base,
                      status_code=None, latency_ms=last_latency,
                      error=last_error or "Chat request failed.")
