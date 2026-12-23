"""The transport layer: one place that decides how we talk to other people's servers.

Responsibilities
----------------
* politeness  -- per-host concurrency caps, a real ``User-Agent`` with contact info,
                 conditional GETs, and generous TTLs.
* resilience  -- bounded retries with jittered exponential backoff, ``Retry-After``
                 support, and a per-provider circuit breaker so a dead upstream costs
                 one timeout, not one timeout per request for the next minute.
* reproducibility -- optional fixture record/replay, so a whole run can be frozen and
                 replayed in CI without touching the internet.
"""

from __future__ import annotations

import asyncio
import json
import random
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from .cache import ResponseCache, dumps
from .config import Settings, get_settings


class UpstreamError(RuntimeError):
    """A provider could not be reached, or refused us. Carries no secrets."""

    def __init__(self, provider: str, message: str, *, status: int | None = None,
                 kind: str = "error"):
        super().__init__(f"{provider}: {message}")
        self.provider = provider
        self.status = status
        self.kind = kind


class Unsupported(RuntimeError):
    """Raised by a provider when the request is outside its coverage (e.g. NWS outside the US)."""


@dataclass
class FetchResult:
    provider: str
    url: str
    status: int
    text: str
    elapsed_ms: float
    cached: bool = False
    fixture: bool = False
    revalidated: bool = False
    headers: dict[str, str] = field(default_factory=dict)

    def json(self) -> Any:
        try:
            return json.loads(self.text)
        except json.JSONDecodeError as exc:  # pragma: no cover - defensive
            raise UpstreamError(self.provider, f"invalid JSON: {exc}", kind="decode") from exc


@dataclass
class _Breaker:
    failures: int = 0
    opened_at: float = 0.0

    def is_open(self, cooldown_s: float) -> bool:
        return self.failures >= 1 and (time.time() - self.opened_at) < cooldown_s

    def record_success(self) -> None:
        self.failures = 0
        self.opened_at = 0.0

    def record_failure(self) -> None:
        self.failures += 1
        self.opened_at = time.time()


class HttpClient:
    def __init__(self, settings: Settings | None = None, cache: ResponseCache | None = None):
        self.settings = settings or get_settings()
        self.cache = cache or ResponseCache(self.settings.cache_path, self.settings.cache_enabled)
        self._client: httpx.AsyncClient | None = None
        self._semaphores: dict[str, asyncio.Semaphore] = {}
        self._breakers: dict[str, _Breaker] = {}
        self._lock = asyncio.Lock()

    # --- lifecycle ---------------------------------------------------------
    async def client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self.settings.timeout_s,
                                      connect=self.settings.connect_timeout_s),
                follow_redirects=True,
                headers={
                    "User-Agent": self.settings.user_agent,
                    "Accept": "application/json, text/html;q=0.8, */*;q=0.5",
                    "Accept-Language": "en-GB,en;q=0.9",
                },
                limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
            )
        return self._client

    async def aclose(self) -> None:
        if self._client and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    # --- plumbing ----------------------------------------------------------
    def _semaphore(self, host: str) -> asyncio.Semaphore:
        if host not in self._semaphores:
            self._semaphores[host] = asyncio.Semaphore(self.settings.per_host_concurrency)
        return self._semaphores[host]

    def _breaker(self, provider: str) -> _Breaker:
        return self._breakers.setdefault(provider, _Breaker())

    @staticmethod
    def _key(provider: str, url: str, params: dict[str, Any] | None) -> str:
        if not params:
            return f"{provider}|{url}"
        ordered = "&".join(f"{k}={params[k]}" for k in sorted(params))
        return f"{provider}|{url}?{ordered}"

    def _fixture_path(self, provider: str, fixture: str | None) -> Path | None:
        if not fixture:
            return None
        base = self.settings.fixture_dir() / provider
        for suffix in (".json", ".txt", ".html"):
            candidate = base / f"{fixture}{suffix}"
            if candidate.exists():
                return candidate
        return None

    # --- core verbs --------------------------------------------------------
    async def get(
        self,
        provider: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        ttl_s: float = 600,
        fixture: str | None = None,
        expect: str = "json",
    ) -> FetchResult:
        started = time.perf_counter()
        key = self._key(provider, url, params)
        entry = self.cache.get(key)

        # 1. Fresh cache hit: no network at all.
        if entry and entry.fresh:
            self.cache.bump(provider, "cache_hit")
            return FetchResult(provider, url, entry.status, entry.body,
                               (time.perf_counter() - started) * 1000, cached=True)

        # 2. Offline mode / fixture replay.
        if self.settings.offline:
            return self._replay(provider, url, fixture, started)

        # 3. Circuit breaker.
        breaker = self._breaker(provider)
        if breaker.is_open(self.settings.breaker_cooldown_s):
            self.cache.bump(provider, "breaker_open")
            if self._may_replay(fixture):
                return self._replay(provider, url, fixture, started)
            raise UpstreamError(provider, "circuit open after repeated failures", kind="breaker")

        # 4. Network with retries.
        last_error: Exception | None = None
        for attempt in range(self.settings.max_retries + 1):
            if attempt:
                delay = self.settings.backoff_base_s * (2 ** (attempt - 1))
                await asyncio.sleep(delay + random.uniform(0, delay / 2))
            try:
                result = await self._request(provider, url, params, headers, entry, ttl_s, key)
                breaker.record_success()
                self.cache.bump(provider, "ok")
                return result
            except UpstreamError as exc:
                last_error = exc
                retryable = exc.kind in {"timeout", "network", "breaker"} or (
                    exc.status is not None and (exc.status == 429 or exc.status >= 500))
                if not retryable:
                    breaker.record_failure()
                    break
                self.cache.bump(provider, "retry")
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = exc
                self.cache.bump(provider, "retry")

        breaker.record_failure()
        self.cache.bump(provider, "error")
        if self._may_replay(fixture):
            return self._replay(provider, url, fixture, started)
        # Report the real cause: "no route to host" is actionable, "no fixture" is not.
        raise UpstreamError(provider, str(last_error) or "unreachable", kind="network")

    async def _request(self, provider: str, url: str, params: dict[str, Any] | None,
                       headers: dict[str, str] | None, entry, ttl_s: float,
                       key: str) -> FetchResult:
        started = time.perf_counter()
        client = await self.client()
        host = urlsplit(url).netloc
        request_headers = {"User-Agent": self.settings.user_agent}
        if headers:
            request_headers.update(headers)
        # Conditional GET on a stale-but-present entry: the cheapest possible refresh.
        if entry and entry.etag:
            request_headers["If-None-Match"] = entry.etag
        if entry and entry.last_modified:
            request_headers["If-Modified-Since"] = entry.last_modified

        async with self._semaphore(host):
            try:
                response = await client.get(url, params=params, headers=request_headers)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                raise UpstreamError(provider, f"{type(exc).__name__}: {exc}", kind="timeout") from exc

        elapsed = (time.perf_counter() - started) * 1000
        if response.status_code == 304 and entry:
            self.cache.touch(key, ttl_s)
            self.cache.bump(provider, "revalidated")
            return FetchResult(provider, str(response.url), entry.status, entry.body, elapsed,
                               cached=True, revalidated=True, headers=dict(response.headers))

        if response.status_code == 429 or response.status_code >= 400:
            retry_after = response.headers.get("Retry-After")
            if retry_after and retry_after.isdigit():
                await asyncio.sleep(min(float(retry_after), 5.0))
            raise UpstreamError(provider, f"HTTP {response.status_code}",
                                status=response.status_code, kind="http")

        body = response.text
        self.cache.put(key, provider, str(response.url), body, ttl_s,
                       status=response.status_code,
                       etag=response.headers.get("ETag"),
                       last_modified=response.headers.get("Last-Modified"))
        if self.settings.record:
            self._record(provider, url, body)
        return FetchResult(provider, str(response.url), response.status_code, body, elapsed,
                           headers=dict(response.headers))

    # --- fixture handling --------------------------------------------------
    def _may_replay(self, fixture: str | None) -> bool:
        if not fixture:
            return False
        return self.settings.offline or self.settings.fixture_fallback

    def _replay(self, provider: str, url: str, fixture: str | None,
                started: float) -> FetchResult:
        path = self._fixture_path(provider, fixture)
        if not path:
            raise UpstreamError(provider, f"no fixture for {fixture!r}", kind="fixture")
        self.cache.bump(provider, "fixture")
        return FetchResult(provider, url, 200, path.read_text(encoding="utf-8"),
                           (time.perf_counter() - started) * 1000, fixture=True)

    def _record(self, provider: str, url: str, body: str) -> None:  # pragma: no cover - io
        out = self.settings.fixture_dir() / provider
        out.mkdir(parents=True, exist_ok=True)
        name = url.split("?")[0].rstrip("/").split("/")[-1] or "index"
        (out / f"recorded_{name}.json").write_text(body, encoding="utf-8")

    # --- introspection -----------------------------------------------------
    def health(self) -> dict[str, Any]:
        now = time.time()
        return {
            "providers": {
                p: {"failures": b.failures,
                    "state": "open" if b.failures and now - b.opened_at < self.settings.breaker_cooldown_s
                    else "closed"}
                for p, b in self._breakers.items()
            },
            "cache": self.cache.stats(),
            "metrics": self.cache.metrics(),
            "offline": self.settings.offline,
        }


def to_query(url: str, params: dict[str, Any] | None) -> str:
    """Human-readable URL for logs and attribution (never contains secrets we minted)."""
    if not params:
        return url
    from urllib.parse import urlencode
    return f"{url}?{urlencode(params)}"


def compact(obj: Any) -> str:
    return dumps(obj)
