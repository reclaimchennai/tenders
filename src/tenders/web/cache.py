"""Tiny TTL memo for values the whole site re-derives on every request.

Only *derived, whole-corpus* values live here — dropdown option lists, summary
counts, dashboard aggregates. Search results are deliberately never cached: this
is an evidence archive and a query must always read the database it claims to be
reporting on.

Two failures compounded into one outage on 2026-08-31, and both are fixed here.

**Locking is per key, not one lock for the whole cache.** A global lock turned
one slow key into the entire site being unreachable: gather_stats() took over
a minute under backfill write load — a missing index made two of its counts
full-table scans of 489,530 rows — and because every cached() call (dashboard,
search filters, the health check) serialised on the same lock, every request
on the site queued behind that one stats computation. A reader searching for a
tender ID has nothing to do with the summary counts on the homepage, and no
request should ever wait on a cache key it did not ask for.

**A stale value is served immediately, refreshed in the background.** The
per-key lock alone was not enough: the *first* request to miss a key's TTL
still had to sit through the recompute synchronously, and with the missing
index gone but the underlying scan still genuinely slow under load (~28s
measured, not the ~70s before), that was still a homepage a reader had to wait
on. After the first successful computation for a key, no request ever blocks
on that key again — an expired entry is returned as-is while exactly one
background thread refreshes it, and everyone else keeps reading the old value
until the new one lands. A summary count a few seconds stale costs nothing on
an evidence archive; a homepage that will not load costs the whole point of
publishing one.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable

log = logging.getLogger("web.cache")

_registry_lock = threading.Lock()
_locks: dict[Any, threading.Lock] = {}
_store: dict[Any, tuple[float, Any]] = {}
_refreshing: set[Any] = set()


def _lock_for(key: Any) -> threading.Lock:
    with _registry_lock:
        lock = _locks.get(key)
        if lock is None:
            lock = _locks[key] = threading.Lock()
        return lock


def _refresh_in_background(key: Any, ttl: float, compute: Callable[[], Any]) -> None:
    """Kick off exactly one recompute of ``key``, if one is not already running.

    Failures are logged and swallowed: the stale value already in ``_store``
    keeps being served, and the next expired read tries again. A background
    refresh crashing must never be visible to a request — the whole point of
    doing this off the request path is that a request never sees this at all.
    """
    with _registry_lock:
        if key in _refreshing:
            return
        _refreshing.add(key)

    def run() -> None:
        try:
            value = compute()
            with _lock_for(key):
                _store[key] = (time.monotonic() + ttl, value)
        except Exception:  # noqa: BLE001 - must not crash a daemon thread
            log.warning("background cache refresh failed for %r", key, exc_info=True)
        finally:
            with _registry_lock:
                _refreshing.discard(key)

    threading.Thread(target=run, name=f"cache-refresh-{key}", daemon=True).start()


def cached(key: Any, ttl: float, compute: Callable[[], Any]) -> Any:
    """Return ``compute()``'s value for ``key``, recomputing at most every ttl.

    The first call for a given key has nothing to serve yet and computes
    synchronously — there is no such thing as a stale-while-revalidate for a
    key that has never had a value. Every call after that either hits a fresh
    entry or gets the last-known one while a background thread refreshes it;
    a request never waits on ``compute()`` twice.
    """
    now = time.monotonic()
    hit = _store.get(key)
    if hit is not None:
        expires_at, value = hit
        if expires_at > now:
            return value
        _refresh_in_background(key, ttl, compute)
        return value
    with _lock_for(key):
        hit = _store.get(key)
        now = time.monotonic()
        if hit is not None:
            if hit[0] > now:
                return hit[1]
            _refresh_in_background(key, ttl, compute)
            return hit[1]
        value = compute()
        _store[key] = (now + ttl, value)
        return value


def clear() -> None:
    """Drop every memoised value (tests)."""
    with _registry_lock:
        _store.clear()
        _refreshing.clear()


# Option lists and corpus-wide counts move only when the scraper commits a batch,
# and a stale dropdown entry costs nothing; a stale *search result* would, which
# is why nothing on that path is memoised.
OPTIONS_TTL = 300.0
STATS_TTL = 60.0
DASHBOARD_TTL = 30.0
