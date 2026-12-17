"""Shared HTTP plumbing for live clients: pooled httpx.Client, retry with backoff + jitter, OAuth token cache."""

from __future__ import annotations

import random
import threading
import time
from collections.abc import Callable, Iterable
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

# Module-level httpx functions as they were at import time. When a test (or caller) monkeypatches
# `httpx.get` / `httpx.post` / ..., requests are routed through the patched function instead of the
# pooled client so existing mocks keep working.
_ORIGINAL_FUNCS: dict[str, Any] = {m: getattr(httpx, m) for m in ("get", "post", "put", "patch", "delete", "head")}

RETRYABLE_STATUSES: frozenset[int] = frozenset({429, 502, 503, 504})
# Non-idempotent requests only retry when the server certainly did not process them.
RETRYABLE_STATUSES_UNSAFE: frozenset[int] = frozenset({429, 503})
_IDEMPOTENT_METHODS = frozenset({"GET", "HEAD", "PUT", "DELETE", "OPTIONS"})

DEFAULT_TIMEOUT = httpx.Timeout(30.0, connect=10.0)
DEFAULT_LIMITS = httpx.Limits(max_connections=20, max_keepalive_connections=10, keepalive_expiry=60.0)


def _retry_after_seconds(resp: httpx.Response) -> float | None:
    try:
        raw = resp.headers.get("Retry-After")
    except Exception:
        return None
    if not raw:
        return None
    raw = str(raw).strip()
    try:
        return max(0.0, float(raw))
    except ValueError:
        pass
    try:
        return max(0.0, parsedate_to_datetime(raw).timestamp() - time.time())
    except Exception:
        return None


class HttpSession:
    """Lazily created, thread-safe pooled `httpx.Client` with retry/backoff for transient failures."""

    def __init__(
        self,
        timeout: httpx.Timeout | float = DEFAULT_TIMEOUT,
        limits: httpx.Limits = DEFAULT_LIMITS,
        max_attempts: int = 4,
        base_backoff_s: float = 0.5,
        max_backoff_s: float = 20.0,
        max_total_wait_s: float = 60.0,
    ) -> None:
        self._timeout = timeout
        self._limits = limits
        self.max_attempts = max(1, max_attempts)
        self.base_backoff_s = base_backoff_s
        self.max_backoff_s = max_backoff_s
        self.max_total_wait_s = max_total_wait_s
        self._client: httpx.Client | None = None
        self._lock = threading.Lock()

    @property
    def client(self) -> httpx.Client:
        if self._client is None:
            with self._lock:
                if self._client is None:
                    self._client = httpx.Client(timeout=self._timeout, limits=self._limits, follow_redirects=False)
        return self._client

    def close(self) -> None:
        with self._lock:
            if self._client is not None:
                self._client.close()
                self._client = None

    def _send(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        m = method.lower()
        module_fn = getattr(httpx, m, None)
        if module_fn is not None and module_fn is not _ORIGINAL_FUNCS.get(m):
            return module_fn(url, **kwargs)  # monkeypatched: honour the patch
        return self.client.request(method.upper(), url, **kwargs)

    def _backoff(self, attempt: int) -> float:
        delay = min(self.max_backoff_s, self.base_backoff_s * (2**attempt))
        return delay * (0.5 + random.random() / 2)  # jitter in [50%, 100%]

    def request(
        self,
        method: str,
        url: str,
        *,
        retry_statuses: Iterable[int] | None = None,
        max_attempts: int | None = None,
        **kwargs: Any,
    ) -> httpx.Response:
        """Sends a request, retrying connect errors and transient statuses (honouring Retry-After, capped)."""
        method_u = method.upper()
        if retry_statuses is None:
            statuses = RETRYABLE_STATUSES if method_u in _IDEMPOTENT_METHODS else RETRYABLE_STATUSES_UNSAFE
        else:
            statuses = frozenset(retry_statuses)
        attempts = max(1, max_attempts or self.max_attempts)
        waited = 0.0
        last_exc: Exception | None = None
        for attempt in range(attempts):
            try:
                resp = self._send(method_u, url, **kwargs)
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.RemoteProtocolError) as exc:
                # Connection could not be established (or dropped before a response): safe to retry.
                last_exc = exc
                delay = self._backoff(attempt)
                if attempt == attempts - 1 or waited + delay > self.max_total_wait_s:
                    raise
                time.sleep(delay)
                waited += delay
                continue
            status = getattr(resp, "status_code", 200)
            if status not in statuses or attempt == attempts - 1:
                return resp
            ra = _retry_after_seconds(resp)
            delay = min(ra, self.max_backoff_s) if ra is not None else self._backoff(attempt)
            if waited + delay > self.max_total_wait_s:
                return resp
            time.sleep(delay)
            waited += delay
        assert last_exc is not None
        raise last_exc

    def get(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("GET", url, **kwargs)

    def post(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("POST", url, **kwargs)

    def put(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("PUT", url, **kwargs)

    def patch(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("PATCH", url, **kwargs)

    def delete(self, url: str, **kwargs: Any) -> httpx.Response:
        return self.request("DELETE", url, **kwargs)


class TokenCache:
    """Thread-safe access-token cache keyed by scope; refreshes `skew_s` seconds before expiry."""

    def __init__(self, skew_s: float = 60.0) -> None:
        self._skew_s = skew_s
        self._tokens: dict[str, tuple[str, float]] = {}
        self._lock = threading.Lock()
        self._fetch_locks: dict[str, threading.Lock] = {}

    def _fetch_lock(self, key: str) -> threading.Lock:
        with self._lock:
            return self._fetch_locks.setdefault(key, threading.Lock())

    def peek(self, key: str) -> str | None:
        with self._lock:
            hit = self._tokens.get(key)
        if hit and hit[1] - self._skew_s > time.monotonic():
            return hit[0]
        return None

    def put(self, key: str, token: str, expires_in: float | int | str | None) -> None:
        try:
            ttl = float(expires_in) if expires_in is not None else 3600.0
        except (TypeError, ValueError):
            ttl = 3600.0
        with self._lock:
            self._tokens[key] = (token, time.monotonic() + max(0.0, ttl))

    def invalidate(self, key: str | None = None) -> None:
        with self._lock:
            if key is None:
                self._tokens.clear()
            else:
                self._tokens.pop(key, None)

    def get_or_fetch(self, key: str, fetch: Callable[[], tuple[str, float | int | str | None]]) -> str:
        """Returns a cached token, or calls `fetch() -> (token, expires_in)` once (other threads wait)."""
        cached = self.peek(key)
        if cached:
            return cached
        with self._fetch_lock(key):
            cached = self.peek(key)
            if cached:
                return cached
            token, expires_in = fetch()
            self.put(key, token, expires_in)
            return token


class TTLCache:
    """Tiny thread-safe TTL cache for list results."""

    def __init__(self, ttl_s: float = 300.0) -> None:
        self.ttl_s = ttl_s
        self._data: dict[Any, tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def get(self, key: Any) -> Any | None:
        with self._lock:
            hit = self._data.get(key)
            if hit is None:
                return None
            if hit[0] < time.monotonic():
                self._data.pop(key, None)
                return None
            return hit[1]

    def set(self, key: Any, value: Any) -> None:
        with self._lock:
            self._data[key] = (time.monotonic() + self.ttl_s, value)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()
