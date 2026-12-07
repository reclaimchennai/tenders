"""Re-read every open tender's detail page at least every REFRESH_HOURS.

The forward cycle (forward_capture.py) re-reads open tenders as its clause
(c), but in one session: at the portal's politeness spacing that is ~5.5 s a
request, and 7,000 open tenders are over ten hours of requests before the
org-tree walk and the short-window polls take their share. On 2026-11-13
5,149 of 7,348 open tenders had not been re-read for over three days. A
corrigendum, an added document or a cancellation published in that time was
seen late, or, for a document added and deleted again before close, never.

So the continuous daemon runs this beside its cycle: a few workers, each with
its own session, connection and politeness spacing, taking the stalest open
tender first (those closing within two days ahead of the rest). Each read is
the same fetch_and_store_detail the cycle does, documents included, so a new
document is captured on the read that finds it.

Bounded: a worker sleeps when nothing is due, and the queue is only tenders
still open, so the work per period is the open-tender count.
"""

from __future__ import annotations

import logging
import queue
import threading
import time

log = logging.getLogger("open_refresh")

REFRESH_HOURS = 6
# A read that failed is tried again after this long, not after REFRESH_HOURS.
FAILED_RETRY_HOURS = 1
# Sessions are renewed this often: an expired JSESSIONID keeps answering
# detail pages but no longer serves documents, which would read as failures.
SESSION_MAX_S = 30 * 60
# A read that raised is not retried before this. Without it a tender that
# fails every time stays the stalest in the queue and is retried back to back
# by every worker (the first test run of this module did exactly that).
ERROR_COOLDOWN_S = 15 * 60
DONE_COOLDOWN_S = 10 * 60

# Files without a link are re-read this often while the tender is open: the
# link can appear on any read (2026_RDTN_720723_1 listed four files unlinked
# on its one read, a day after its download window opened, and was not read
# again before close).
UNLINKED_HOURS = 2

# The raw-string bound lets idx_tenders_closing find the ~8,000 open tenders;
# datetime() around the column hides it from the index, and the scan of all
# 750k rows took 2-5 s per call (more under load) on a query run every few
# seconds — long enough that SIGTERM, which Python handles only between C
# calls, waited behind it until systemd killed the scraper (2026-12-07, seen
# with faulthandler). Every stored closing_date is YYYY-MM-DDTHH:MM:SS, so the
# string comparison is the same test; the datetime() form stays as the check.
_IS_OPEN = ("closing_date > strftime('%Y-%m-%dT%H:%M:%S', 'now', '+5 hours', '+30 minutes')"
            " AND datetime(closing_date) > datetime('now', '+5 hours', '+30 minutes')")
# Read before the portal's document-download start, which is when links appear
# (portal dates are IST; detail_read_at is UTC).
_WINDOW_OPENED = ("doc_start_at IS NOT NULL"
                  " AND datetime(doc_start_at) <= datetime('now', '+5 hours', '+30 minutes')"
                  " AND (detail_read_at IS NULL OR datetime(detail_read_at)"
                  "      < datetime(doc_start_at, '-5 hours', '-30 minutes'))")
_UNLINKED = ("EXISTS (SELECT 1 FROM documents d INDEXED BY idx_docs_tender"
             " WHERE d.tender_id = tenders.tender_id AND d.status != 'captured'"
             " AND d.link_first_seen_at IS NULL)")

QUEUE_SQL = f"""
    SELECT tender_id, detail_url FROM tenders
    WHERE detail_url IS NOT NULL AND status != 'discovered'
      AND {_IS_OPEN}
      AND (detail_read_at IS NULL
           OR datetime(detail_read_at) < datetime('now', '-{REFRESH_HOURS} hours')
           OR (status = 'failed'
               AND datetime(detail_read_at) < datetime('now', '-{FAILED_RETRY_HOURS} hours'))
           OR ({_WINDOW_OPENED})
           OR (datetime(detail_read_at) < datetime('now', '-{UNLINKED_HOURS} hours')
               AND {_UNLINKED}))
    ORDER BY ({_WINDOW_OPENED}) DESC,
             datetime(closing_date) > datetime('now', '+2 days', '+5 hours', '+30 minutes'),
             datetime(detail_read_at)
    LIMIT ?
"""

BACKLOG_SQL = f"""
    SELECT count(*) AS open,
           sum(detail_read_at IS NULL
               OR datetime(detail_read_at) < datetime('now', '-{REFRESH_HOURS} hours')) AS due,
           sum(detail_read_at IS NULL
               OR datetime(detail_read_at) < datetime('now', '-{2 * REFRESH_HOURS} hours')) AS late,
           sum({_WINDOW_OPENED}) AS window_opened
    FROM tenders
    WHERE detail_url IS NOT NULL AND status != 'discovered' AND {_IS_OPEN}
"""


def settings(cfg) -> dict:
    o = cfg.raw.get("open_refresh", {})
    return {"enabled": bool(o.get("enabled", True)),
            "workers": int(o.get("workers", 3)),
            "interval": float(o.get("interval", 1.5)),
            "jitter": float(o.get("jitter", 1.0))}


class OpenRefresher:
    """Worker threads that keep open tenders fresh until ``stop()``."""

    def __init__(self, cfg, db_path, *, workers: int = 3, interval: float = 1.5,
                 jitter: float = 1.0, batch: int = 200, idle_s: float = 300,
                 fetch=None, client_factory=None, connect_fn=None):
        self.cfg = cfg
        self.db_path = db_path
        self.workers = workers
        self.interval = interval
        self.jitter = jitter
        self.batch = batch
        self.idle_s = idle_s
        self._stop = threading.Event()
        self._jobs: queue.Queue = queue.Queue()
        self._claimed: set[str] = set()
        self._cooldown: dict[str, float] = {}
        self.error_cooldown_s = ERROR_COOLDOWN_S
        self._lock = threading.Lock()
        self._threads: list[threading.Thread] = []
        self.totals = {"read": 0, "ok": 0, "failed": 0, "captured": 0}
        self._fetch = fetch
        self._client_factory = client_factory
        self._connect = connect_fn

    # -- plumbing kept injectable for tests --------------------------------
    def _new_client(self):
        if self._client_factory:
            return self._client_factory()
        from .http_client import HttpClient

        return HttpClient(self.cfg, min_interval=self.interval, jitter=self.jitter)

    def _open_conn(self):
        if self._connect:
            return self._connect()
        from .db import connect

        return connect(self.db_path, busy_timeout_ms=120_000)

    def _do(self, conn, client, tid, url) -> dict:
        if self._fetch:
            return self._fetch(conn, client, tid, url)
        from .pipeline import fetch_and_store_detail

        return fetch_and_store_detail(conn, client, self.cfg, tid, url, download=True)

    # -- queue ---------------------------------------------------------------
    def _refill(self, conn) -> int:
        """Load the next batch of due tenders not already in hand."""
        # Over-fetch by the number cooling down so they cannot fill a batch.
        with self._lock:
            now = time.monotonic()
            self._cooldown = {t: u for t, u in self._cooldown.items() if u > now}
            extra = len(self._cooldown)
        rows = conn.execute(QUEUE_SQL, (self.batch + extra,)).fetchall()
        n = 0
        with self._lock:
            for r in rows:
                if r[0] not in self._claimed and r[0] not in self._cooldown:
                    self._claimed.add(r[0])
                    self._jobs.put((r[0], r[1]))
                    n += 1
        return n

    def _next(self, conn):
        try:
            return self._jobs.get_nowait()
        except queue.Empty:
            pass
        with self._lock:
            refill = self._jobs.empty()
        if refill:
            try:
                self._refill(conn)
            except Exception as exc:  # noqa: BLE001
                log.warning("open refresh: queue read failed: %s", exc)
        try:
            return self._jobs.get_nowait()
        except queue.Empty:
            return None

    # -- workers -------------------------------------------------------------
    def _worker(self) -> None:
        conn = self._open_conn()
        client, born = self._new_client(), time.monotonic()
        try:
            while not self._stop.is_set():
                job = self._next(conn)
                if job is None:
                    self._stop.wait(self.idle_s)
                    continue
                tid, url = job
                if time.monotonic() - born > SESSION_MAX_S:
                    client, born = self._new_client(), time.monotonic()
                try:
                    res = self._do(conn, client, tid, url)
                    ok = bool(res.get("ok"))
                    got = (res.get("downloaded") or {}).get("captured", 0)
                except Exception as exc:  # noqa: BLE001 - one tender, never the worker
                    from .http_client import RequestCapExceeded

                    if isinstance(exc, RequestCapExceeded):
                        client, born = self._new_client(), time.monotonic()
                    log.warning("open refresh %s failed: %s", tid, exc)
                    try:
                        conn.rollback()
                    except Exception:  # noqa: BLE001
                        pass
                    ok, got = False, 0
                with self._lock:
                    self._claimed.discard(tid)
                    # A just-read tender is held back too: another worker's
                    # queue read may predate this read's commit and still
                    # list it as due.
                    self._cooldown[tid] = time.monotonic() + (
                        self.error_cooldown_s if not ok else DONE_COOLDOWN_S)
                    self.totals["read"] += 1
                    self.totals["ok" if ok else "failed"] += 1
                    self.totals["captured"] += got
                    if self.totals["read"] % 500 == 0:
                        log.info("open refresh: %s", self.totals)
        finally:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass

    def start(self) -> "OpenRefresher":
        for i in range(self.workers):
            t = threading.Thread(target=self._worker, name=f"open-refresh-{i}",
                                 daemon=True)
            t.start()
            self._threads.append(t)
        log.info("open refresh: %d worker(s), every open tender at least every %dh",
                 self.workers, REFRESH_HOURS)
        return self

    def stop(self, timeout: float = 60) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout)


def backlog(conn) -> dict:
    r = conn.execute(BACKLOG_SQL).fetchone()
    return {"open": r[0], "due": r[1] or 0, "late": r[2] or 0,
            "window_opened": r[3] or 0}
