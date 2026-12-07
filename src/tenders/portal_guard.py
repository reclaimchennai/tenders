"""What this host may ask of a portal, across every process that asks.

Two limits, both enforced inside HttpClient so no job can forget them:

**Stopping.** A stop request (the scraper's SIGTERM handler) makes every client
refuse its next request with :class:`Stopping`, and cuts short the waits
between requests and retries. Stopping derives from BaseException so that the
per-tender ``except Exception`` handlers, which exist so one bad tender cannot
end a run, do not swallow it and walk on through the queue. Before this the
flag was read only between cycles, a cycle runs for hours, and systemd killed
the scraper after its 20 s stop timeout on every restart.

**Load.** On 2026-12-07 a six-session detail catch-up ran beside the scraper's
four sessions on the morning the rebuilt portal reopened. Detail reads fell
from 385 to 59 per ten minutes, the service's own health call took 10 s, and
it then went down for both portals; whether we contributed cannot be known,
but nothing stopped the catch-up from pressing on except a person watching.
So:

- Backfill clients (``HttpClient(..., backfill=True)``: stage, award and
  detail backfills — work whose material the portal keeps for years) share
  ``[portal] backfill_sessions`` slots per host across all processes. A slot
  is an flock on a file under data/run, so the OS frees it if a process dies.
- Any client, live or backfill, that sees a connection reset, a timeout, a
  5xx/429 or an answer slower than ``slow_s`` marks the host strained. Every
  backfill client then pauses until ``strain_pause_s`` has passed since the
  last such sign. Live capture is never paused: its documents are deleted at
  close and it already backs off per request.
"""

from __future__ import annotations

import fcntl
import logging
import threading
import time
from pathlib import Path

log = logging.getLogger("portal_guard")

DEFAULTS = {"backfill_sessions": 6, "strain_pause_s": 600, "slow_s": 10.0}


class Stopping(BaseException):
    """A stop was requested; unwind without starting more portal work."""


_stop = threading.Event()
_main_in_request = 0


def request_stop() -> None:
    _stop.set()


def stop_requested() -> bool:
    return _stop.is_set()


def check() -> None:
    if _stop.is_set():
        raise Stopping()


def sleep(seconds: float) -> None:
    """time.sleep that a stop request cuts short (and then raises)."""
    if seconds > 0 and _stop.wait(seconds):
        raise Stopping()
    check()


class in_request:
    """Marks the main thread as blocked on the network, where a signal may
    safely abort it: no write transaction is open across a request
    (db.warn_open_writes)."""

    def __enter__(self):
        global _main_in_request
        if threading.current_thread() is threading.main_thread():
            _main_in_request += 1
        return self

    def __exit__(self, *exc):
        global _main_in_request
        if threading.current_thread() is threading.main_thread():
            _main_in_request -= 1
        return False


def on_signal() -> None:
    """Call from a signal handler (main thread). Requests the stop, and aborts
    a portal request the main thread is blocked in rather than letting it run
    to its 60 s timeout."""
    request_stop()
    if _main_in_request > 0:
        raise Stopping()


def _quiet_thread_stop(args) -> None:
    if args.exc_type is not None and issubclass(args.exc_type, Stopping):
        return
    _previous_hook(args)


_previous_hook = threading.excepthook
threading.excepthook = _quiet_thread_stop


# -- load ----------------------------------------------------------------------

def settings(cfg) -> dict:
    raw = getattr(cfg, "raw", None) or {}
    return {**DEFAULTS, **(raw.get("portal") or {})}


def _run_dir(cfg) -> Path:
    d = Path(cfg.db_path).parent / "run"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _host_key(host: str) -> str:
    return host.split("://", 1)[-1].split("/", 1)[0].replace(":", "_")


def _strain_file(cfg, host: str) -> Path:
    return _run_dir(cfg) / f"portal-strain-{_host_key(host)}"


_last_noted: dict[str, float] = {}


def note_strain(cfg, host: str, why: str) -> None:
    """Record a sign that the portal is struggling (cheap; at most every 5 s)."""
    key = _host_key(host)
    now = time.time()
    if now - _last_noted.get(key, 0) < 5:
        return
    _last_noted[key] = now
    try:
        _strain_file(cfg, host).write_text(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {why}\n")
    except OSError as exc:  # never let the guard break a request
        log.debug("strain marker not written: %s", exc)


def strained_for(cfg, host: str) -> float:
    """Seconds a backfill should still wait; 0 when the host looks healthy."""
    try:
        since = time.time() - _strain_file(cfg, host).stat().st_mtime
    except OSError:
        return 0.0
    return max(0.0, float(settings(cfg)["strain_pause_s"]) - since)


def wait_while_strained(cfg, host: str) -> None:
    announced = False
    while True:
        left = strained_for(cfg, host)
        if left <= 0:
            if announced:
                log.info("portal %s calm again; backfill resuming", _host_key(host))
            return
        if not announced:
            try:
                why = _strain_file(cfg, host).read_text().strip()
            except OSError:
                why = "?"
            log.info("portal %s strained (%s); backfill pausing %.0fs",
                     _host_key(host), why, left)
            announced = True
        sleep(min(left, 30))


class Slot:
    """One of a host's backfill session slots, held until released."""

    def __init__(self, cfg, host: str):
        self.cfg, self.host = cfg, host
        self._fh = None

    @property
    def held(self) -> bool:
        return self._fh is not None

    def acquire(self) -> None:
        if self._fh is not None:
            return
        n = max(1, int(settings(self.cfg)["backfill_sessions"]))
        d = _run_dir(self.cfg)
        waited = False
        while True:
            for i in range(n):
                fh = open(d / f"portal-slot-{_host_key(self.host)}-{i}.lock", "a")
                try:
                    fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    fh.close()
                    continue
                self._fh = fh
                if waited:
                    log.info("backfill session slot %d free; continuing", i)
                return
            if not waited:
                log.info("all %d backfill session slots for %s in use; waiting",
                         n, _host_key(self.host))
                waited = True
            sleep(5)

    def release(self) -> None:
        fh, self._fh = self._fh, None
        if fh is not None:
            try:
                fcntl.flock(fh, fcntl.LOCK_UN)
            finally:
                fh.close()


def slots_in_use(cfg, host: str) -> int:
    """For status pages and tests: how many slots another holder has."""
    n = max(1, int(settings(cfg)["backfill_sessions"]))
    used = 0
    for i in range(n):
        path = _run_dir(cfg) / f"portal-slot-{_host_key(host)}-{i}.lock"
        with open(path, "a") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(fh, fcntl.LOCK_UN)
            except OSError:
                used += 1
    return used


__all__ = ["Stopping", "Slot", "check", "in_request", "note_strain", "on_signal",
           "request_stop", "sleep", "stop_requested", "strained_for",
           "wait_while_strained", "slots_in_use"]
