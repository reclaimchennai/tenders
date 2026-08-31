"""cache.py — per-key locking and stale-while-revalidate.

Both properties exist because of one incident. On 2026-08-31 a global lock
turned one slow cache key into the entire site being unreachable: gather_stats()
took over a minute under write load, and because every cached() call shared one
lock, every request on the site — dashboard, search, the health check — queued
behind that single computation. Fixing the missing index cut the query down but
did not remove the real hazard: any first request to see an expired entry still
had to sit through the recompute synchronously. The tests here pin the two
guarantees that close both halves of that.
"""

from __future__ import annotations

import threading
import time

import pytest

from tenders.web import cache


@pytest.fixture(autouse=True)
def _reset():
    cache.clear()
    yield
    cache.clear()


def test_a_fresh_value_is_served_without_calling_compute_again():
    calls = []
    def compute():
        calls.append(1)
        return "v"
    assert cache.cached("k", 60.0, compute) == "v"
    assert cache.cached("k", 60.0, compute) == "v"
    assert len(calls) == 1


def test_a_slow_key_never_blocks_an_unrelated_key():
    """The regression that took the site down: one global lock meant a slow
    key held up every other key, including /healthz."""
    started = threading.Event()
    release = threading.Event()

    def slow():
        started.set()
        release.wait(timeout=5)
        return "slow-done"

    def fast():
        return "fast-done"

    t = threading.Thread(target=lambda: cache.cached("slow", 60.0, slow))
    t.start()
    assert started.wait(timeout=2), "the slow computation must actually be running"

    t0 = time.monotonic()
    assert cache.cached("fast", 60.0, fast) == "fast-done"
    elapsed = time.monotonic() - t0
    release.set()
    t.join(timeout=5)

    assert elapsed < 0.5, f"fast key waited {elapsed:.2f}s on an unrelated key"


def test_first_computation_for_a_key_is_synchronous():
    """There is nothing to serve yet, so the very first call has to wait —
    stale-while-revalidate needs a value to be stale."""
    def compute():
        time.sleep(0.05)
        return "v"
    t0 = time.monotonic()
    assert cache.cached("first", 60.0, compute) == "v"
    assert time.monotonic() - t0 >= 0.05


def test_an_expired_key_serves_the_old_value_instantly_and_refreshes_behind_it():
    """The fix for the actual outage: once a key has ever been computed, no
    request may block on it again."""
    calls = {"n": 0}
    def compute():
        calls["n"] += 1
        time.sleep(0.3)
        return f"v{calls['n']}"

    assert cache.cached("k", 0.01, compute) == "v1"
    time.sleep(0.02)  # let the entry expire

    t0 = time.monotonic()
    got = cache.cached("k", 0.01, compute)
    elapsed = time.monotonic() - t0
    assert got == "v1", "the stale value, not a freshly (slowly) computed one"
    assert elapsed < 0.1, f"an expired key blocked the caller for {elapsed:.2f}s"

    # The background refresh lands shortly after.
    for _ in range(50):
        if cache.cached("k", 0.01, compute) == "v2":
            break
        time.sleep(0.02)
    else:
        pytest.fail("background refresh never landed")


def test_concurrent_expiry_triggers_exactly_one_background_refresh():
    """A stampede of readers hitting the same expired key must not spawn a
    recompute per reader."""
    calls = {"n": 0}
    lock = threading.Lock()
    def compute():
        with lock:
            calls["n"] += 1
        time.sleep(0.1)
        return "v"

    assert cache.cached("k", 0.01, compute) == "v"
    time.sleep(0.02)

    threads = [threading.Thread(target=lambda: cache.cached("k", 0.01, compute))
              for _ in range(20)]
    for t in threads: t.start()
    for t in threads: t.join(timeout=2)
    time.sleep(0.2)  # let any refresh(es) finish

    assert calls["n"] == 2, f"expected exactly one background refresh, saw {calls['n']-1}"


def test_a_failed_background_refresh_does_not_lose_the_stale_value():
    """A crash in the recompute must be invisible to callers — they keep
    getting the last good value, not an exception."""
    state = {"n": 0}
    def flaky():
        state["n"] += 1
        if state["n"] == 1:
            return "good"
        raise RuntimeError("boom")

    assert cache.cached("k", 0.01, flaky) == "good"
    time.sleep(0.02)
    got = cache.cached("k", 0.01, flaky)  # triggers the failing refresh
    assert got == "good"
    time.sleep(0.2)
    assert cache.cached("k", 0.01, flaky) == "good", "stale value must survive a crash"


def test_clear_does_not_raise():
    """A prior version of this module referenced a lock name that no longer
    existed, so clear() would NameError the moment it was called."""
    cache.cached("k", 60.0, lambda: "v")
    cache.clear()
    calls = []
    def compute():
        calls.append(1)
        return "v2"
    assert cache.cached("k", 60.0, compute) == "v2"
    assert len(calls) == 1
