"""Polite, stateful HTTP client for the GePNIC portal.

Wraps a single ``requests.Session`` with:
* cookie/session persistence (JSESSIONID) and a realistic User-Agent,
* a minimum-interval rate limiter with jitter (politeness by construction),
* bounded retries with exponential backoff on transient failures,
* a per-run request cap kill-switch.

Randomness for jitter uses the stdlib ``random`` module; this is fine for
politeness spacing (it never needs to be reproducible).
"""

from __future__ import annotations

import logging
import random
import threading
import time
from dataclasses import dataclass

from urllib.parse import urlsplit

import requests
from tenacity import (
    retry,
    retry_if_exception_type,
    stop_after_attempt,
    wait_exponential,
)

from . import portal_guard
from .config import Config

log = logging.getLogger("http")


class RequestCapExceeded(RuntimeError):
    """Raised when the configured per-run request cap is hit (kill-switch)."""


@dataclass
class _RateLimiter:
    min_interval: float
    jitter: float
    _last: float = 0.0

    def wait(self) -> None:
        now = time.monotonic()
        elapsed = now - self._last
        delay = self.min_interval + random.uniform(0, self.jitter)
        if elapsed < delay:
            portal_guard.sleep(delay - elapsed)
        self._last = time.monotonic()


class HttpClient:
    def __init__(self, cfg: Config, *, min_interval: float | None = None,
                 jitter: float | None = None, backfill: bool = False):
        """``min_interval``/``jitter`` override config.toml's pacing.

        ``backfill`` marks work whose material the portal keeps for years: the
        client then holds one of the host's shared session slots and pauses
        while the portal shows strain (portal_guard). Live capture leaves it
        off and is never paused.

        Each client owns its own limiter, so a pool of N clients issues roughly
        N requests per interval rather than sharing one budget. That is the
        point: the archive's default 4-7s spacing is right for the continuous
        scraper, which runs forever and has all the time in the world, and
        wrong for a one-off backfill of 134,694 tenders, which at that pace
        takes five weeks.

        A pool is also the only shape the stage-summary chain can take. Its
        second hop is a session-bound link minted by the first, so workers
        cannot share a session even if they wanted to.
        """
        self.cfg = cfg
        s = cfg.scrape
        self.timeout = int(s["timeout_s"])
        self.max_retries = int(s["max_retries"])
        self.max_requests = int(s.get("max_requests_per_run", 0))
        self._count = 0
        self._lock = threading.Lock()
        self._limiter = _RateLimiter(
            float(s["min_interval_s"] if min_interval is None else min_interval),
            float(s["jitter_s"] if jitter is None else jitter))
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": s["user_agent"],
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "en-US,en;q=0.9",
            }
        )
        self.backfill = backfill
        self._slots: dict[str, portal_guard.Slot] = {}
        self._bootstrapped = False
        # Set once a document-download captcha has been solved this session; the
        # GePNIC server then serves every tender's document links without a
        # further captcha, so we only ever solve one per run.
        self.captcha_verified = False

    def bootstrap(self) -> None:
        """Establish a session cookie by hitting the app landing page once."""
        if self._bootstrapped:
            return
        try:
            self._raw_request("GET", self.cfg.host + "/nicgep/app?page=Home&service=page")
            self._bootstrapped = True
            log.debug("session bootstrapped; cookies=%s", self.session.cookies.get_dict())
        except Exception as exc:  # noqa: BLE001
            log.warning("bootstrap failed (continuing): %s", exc)

    def _check_cap(self) -> None:
        if self.max_requests and self._count >= self.max_requests:
            raise RequestCapExceeded(f"hit per-run request cap of {self.max_requests}")

    def _raw_request(self, method: str, url: str, **kwargs) -> requests.Response:
        from .db import warn_open_writes

        warn_open_writes()
        host = urlsplit(url).netloc or self.cfg.host
        @retry(
            retry=retry_if_exception_type(
                (requests.ConnectionError, requests.Timeout)
            ),
            stop=stop_after_attempt(self.max_retries),
            wait=wait_exponential(multiplier=2, min=2, max=30),
            sleep=portal_guard.sleep,
            reraise=True,
        )
        def _do() -> requests.Response:
            portal_guard.check()
            if self.backfill:
                portal_guard.wait_while_strained(self.cfg, host)
                slot = self._slots.get(host)
                if slot is None:
                    slot = self._slots[host] = portal_guard.Slot(self.cfg, host)
                slot.acquire()
            with self._lock:
                self._check_cap()
                self._limiter.wait()
                self._count += 1
            try:
                with portal_guard.in_request():
                    resp = self.session.request(
                        method, url, timeout=self.timeout, **kwargs
                    )
            except (requests.ConnectionError, requests.Timeout) as exc:
                portal_guard.note_strain(self.cfg, host, type(exc).__name__)
                raise
            # Time to the response headers, not to the end of the body: a
            # large document legitimately takes a while to arrive.
            took = resp.elapsed.total_seconds()
            if resp.status_code >= 500 or resp.status_code == 429:
                portal_guard.note_strain(self.cfg, host, f"HTTP {resp.status_code}")
            elif took > float(portal_guard.settings(self.cfg)["slow_s"]):
                portal_guard.note_strain(self.cfg, host, f"{took:.0f}s answer")
            # Retry on transient server errors.
            if resp.status_code in (502, 503, 504):
                raise requests.ConnectionError(f"server {resp.status_code}")
            return resp

        return _do()

    def close(self) -> None:
        """Give back any backfill slots (also done when the client is freed)."""
        for slot in self._slots.values():
            slot.release()
        self._slots.clear()

    def __del__(self):  # pragma: no cover - interpreter-dependent timing
        try:
            self.close()
        except Exception:  # noqa: BLE001
            pass

    def get(self, url: str, **kwargs) -> requests.Response:
        if not self._bootstrapped:
            self.bootstrap()
        return self._raw_request("GET", url, **kwargs)

    def post(self, url: str, data=None, **kwargs) -> requests.Response:
        if not self._bootstrapped:
            self.bootstrap()
        return self._raw_request("POST", url, data=data, **kwargs)

    @property
    def request_count(self) -> int:
        return self._count
