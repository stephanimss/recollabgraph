"""
Klien HTTP tahan banting.

Di sinilah tiga masalah utama diselesaikan:
  1. Rate limit  -> token bucket per host + patuh header Retry-After
  2. Timeout     -> timeout terpisah connect/read + retry berjenjang
  3. Proses mati -> cache SQLite, jalan ulang tidak mengulang request sukses
"""
from __future__ import annotations

import hashlib
import json
import logging
import random
import threading
import time
from typing import Any

import httpx

log = logging.getLogger("sre.http")


class RateLimiter:
    """Token bucket sederhana, satu ember per host, aman untuk banyak thread."""

    def __init__(self, limits: dict[str, float], default: float = 1.0):
        self._limits = limits
        self._default = default
        self._last: dict[str, float] = {}
        self._lock = threading.Lock()

    def _interval(self, host: str) -> float:
        rps = self._limits.get(host, self._default)
        if rps <= 0:
            return 0.0
        return 1.0 / rps

    def wait(self, host: str) -> None:
        interval = self._interval(host)
        if interval <= 0:
            return
        with self._lock:
            now = time.monotonic()
            last = self._last.get(host, 0.0)
            elapsed = now - last
            if elapsed < interval:
                sleep_for = interval - elapsed
                # jitter kecil supaya pola request tidak terlihat seperti robot
                sleep_for += random.uniform(0, interval * 0.15)
                time.sleep(sleep_for)
            self._last[host] = time.monotonic()


class TransientError(Exception):
    """Error yang layak dicoba ulang."""


class PermanentError(Exception):
    """Error yang tidak ada gunanya dicoba ulang (401/403/404)."""


class HttpClient:
    RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504, 522, 524}

    def __init__(self, cfg, store=None):
        self.cfg = cfg
        self.store = store
        self.max_retries = int(cfg.get("http.max_retries", 5))
        self.backoff_base = float(cfg.get("http.backoff_base", 2.0))
        self.backoff_max = float(cfg.get("http.backoff_max", 120.0))
        self.respect_retry_after = bool(cfg.get("http.respect_retry_after", True))
        self.max_retry_after = float(cfg.get("http.max_retry_after", 300))
        self.cache_enabled = bool(cfg.get("http.cache_enabled", True))
        self.cache_ttl_days = int(cfg.get("http.cache_ttl_days", 14))

        self.limiter = RateLimiter(
            cfg.get("rate_limits", {}) or {},
            float(cfg.get("rate_limits.default", 1.0)),
        )

        timeout = httpx.Timeout(
            connect=float(cfg.get("http.timeout_connect", 10)),
            read=float(cfg.get("http.timeout_read", 45)),
            write=30.0,
            pool=30.0,
        )
        self._client = httpx.Client(
            timeout=timeout,
            follow_redirects=True,
            headers={
                "User-Agent": cfg.user_agent,
                "Accept-Language": "en-US,en;q=0.9,id;q=0.8",
            },
            limits=httpx.Limits(max_connections=8, max_keepalive_connections=4),
        )

    # ------------------------------------------------------------------
    def close(self) -> None:
        self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ------------------------------------------------------------------
    @staticmethod
    def _cache_key(method: str, url: str, params: dict | None, headers: dict | None) -> str:
        # header rahasia sengaja tidak ikut di-hash agar kunci stabil
        payload = json.dumps(
            {"m": method, "u": url, "p": params or {}}, sort_keys=True, default=str
        )
        return hashlib.sha256(payload.encode()).hexdigest()

    # ------------------------------------------------------------------
    def request(
        self,
        method: str,
        url: str,
        *,
        params: dict | None = None,
        headers: dict | None = None,
        json_body: Any = None,
        use_cache: bool = True,
        expect_json: bool = False,
    ) -> tuple[int, str]:
        """Kembalikan (status_code, body_text). Melempar PermanentError bila gagal total."""
        key = self._cache_key(method, url, params, headers)

        if self.cache_enabled and use_cache and self.store is not None:
            cached = self.store.cache_get(key, self.cache_ttl_days)
            if cached is not None:
                log.debug("cache hit %s", url)
                return 200, cached

        host = httpx.URL(url).host or "unknown"
        last_exc: Exception | None = None

        for attempt in range(1, self.max_retries + 1):
            self.limiter.wait(host)
            try:
                resp = self._client.request(
                    method, url, params=params, headers=headers, json=json_body
                )
            except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as exc:
                last_exc = exc
                delay = self._backoff(attempt)
                log.warning(
                    "%s %s -> %s (percobaan %d/%d), tunggu %.1fs",
                    method, url, type(exc).__name__, attempt, self.max_retries, delay,
                )
                time.sleep(delay)
                continue

            # ---- sukses ----
            if 200 <= resp.status_code < 300:
                body = resp.text
                if expect_json:
                    try:
                        json.loads(body)
                    except json.JSONDecodeError:
                        # kadang server balas HTML padahal diminta JSON -> anggap sementara
                        last_exc = TransientError("balasan bukan JSON")
                        time.sleep(self._backoff(attempt))
                        continue
                if self.cache_enabled and use_cache and self.store is not None:
                    self.store.cache_put(key, url, body)
                return resp.status_code, body

            # ---- gagal permanen ----
            if resp.status_code in (401, 403):
                raise PermanentError(
                    f"{resp.status_code} untuk {url} - periksa API key / hak akses. "
                    f"(Scopus: perlu jaringan kampus berlangganan. "
                    f"CORE: perlu CORE_API_KEY di .env.)"
                )
            if resp.status_code == 404:
                raise PermanentError(f"404 tidak ditemukan: {url}")

            # ---- gagal sementara ----
            if resp.status_code in self.RETRYABLE_STATUS:
                delay = self._retry_after(resp) or self._backoff(attempt)
                if delay > self.max_retry_after:
                    raise PermanentError(
                        f"Server minta tunggu {delay:.0f}s (> batas). Coba lagi nanti: {url}"
                    )
                log.warning(
                    "HTTP %d dari %s (percobaan %d/%d), tunggu %.1fs",
                    resp.status_code, host, attempt, self.max_retries, delay,
                )
                time.sleep(delay)
                last_exc = TransientError(f"HTTP {resp.status_code}")
                continue

            raise PermanentError(f"HTTP {resp.status_code} untuk {url}")

        raise PermanentError(
            f"Gagal setelah {self.max_retries} percobaan: {url} ({last_exc})"
        )

    # ------------------------------------------------------------------
    def _backoff(self, attempt: int) -> float:
        delay = min(self.backoff_base ** attempt, self.backoff_max)
        return delay + random.uniform(0, delay * 0.25)   # jitter

    def _retry_after(self, resp: httpx.Response) -> float | None:
        if not self.respect_retry_after:
            return None
        raw = resp.headers.get("Retry-After")
        if not raw:
            return None
        try:
            return float(raw)
        except ValueError:
            return None

    # ------------------------------------------------------------------
    def get_json(self, url: str, **kw) -> Any:
        _, body = self.request("GET", url, expect_json=True, **kw)
        return json.loads(body)

    def get_text(self, url: str, **kw) -> str:
        _, body = self.request("GET", url, **kw)
        return body

    def post_json(self, url: str, json_body: Any, **kw) -> Any:
        _, body = self.request(
            "POST", url, json_body=json_body, expect_json=True, use_cache=False, **kw
        )
        return json.loads(body)
