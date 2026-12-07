"""Frequent, lightweight retry sweep for tenders whose documents are incomplete.

The gap this closes: a tender is discoverable — and, per watches.py, can
already be *notified about* — the moment the fast "latest" listing poll sees it
(minutes after the portal posts it). Actually reading its detail page and
downloading its documents is separate work, and until now the only thing doing
it was ``forward_capture.run_forward``'s once-a-cycle pass. A cycle processes
its whole row list before looping, so a tender that appears mid-cycle — with no
urgent deadline to jump the queue via ``latest_active._capture_urgent`` — could
sit for the rest of that cycle's runtime, which for a several-thousand-row
live queue is measured in hours. The portal deletes documents at close, so
hours of exposure on a tender nobody has told to wait is exactly the risk this
archive exists to avoid.

This module is that missing "tell it to wait, on a schedule" layer: a small,
cheap DB query — no listing captcha, no full enumeration — that finds tenders
due for another capture attempt right now and drives them through the same
``fetch_and_store_detail`` every other capture path uses, on the progressive
schedule in ``doc_lifecycle.next_attempt_after`` (1m, 5m, 15m, 30m, then
hourly). It is ticked from the same call sites as ``latest_active.LatestWatch``
— inside ``forward_capture``'s row loop and during ``continuous._pause`` — so
it runs at whatever cadence those already check in at (a few seconds), far
finer than the schedule itself needs, which is exactly what makes 1-minute and
5-minute retries actually land on time rather than being a lower bound nobody
reaches.

Eligibility is deliberately narrow, mirroring ``forward_capture.run_forward``'s
own ``is_open`` (see its comment): ``closing_date`` must be known and still in
the future. A NULL closing_date must NEVER count as open here — that exact
mistake once let 62,334 undated backfill rows flood the unbounded "open"
bucket and grew a single forward_capture cycle to 80,813 rows over two days.
Undated or already-closed tenders are out of scope for this fast path; they
are recovered, unhurried, by the ration in forward_capture instead.
"""

from __future__ import annotations

import logging
import time

from .doc_lifecycle import next_attempt_after
from .http_client import RequestCapExceeded

log = logging.getLogger("capture_retry")

_DEFAULTS = {
    "enabled": True,
    # How often this sweep itself is allowed to run. Deliberately much shorter
    # than the retry schedule's own steps (1m) so that "due at t+60s" actually
    # fires within a few seconds of t+60s rather than whenever the next big
    # cycle happens to reach it.
    "check_interval_s": 20,
    # Tenders taken per sweep. Small: this runs dozens of times an hour, so a
    # deep backlog drains quickly without ever taking a large bite at once.
    "batch_size": 10,
}


def settings(cfg) -> dict:
    out = dict(_DEFAULTS)
    out.update(cfg.raw.get("capture_retry", {}))
    return out


# See the module docstring: NULL must not count as open. Kept as its own
# string (not shared with forward_capture.run_forward's is_open) because that
# one is already deployed and tested; duplicating a well-commented three-line
# fragment is cheaper than coupling two modules over it.
# The raw-string bound lets idx_tenders_closing find the ~8,000 open tenders;
# datetime() around the column hides it from the index, and the scan of all
# 750k rows took 2-5 s per call (more under load) on a query run every few
# seconds — long enough that SIGTERM, which Python handles only between C
# calls, waited behind it until systemd killed the scraper (2026-12-07, seen
# with faulthandler). Every stored closing_date is YYYY-MM-DDTHH:MM:SS, so the
# string comparison is the same test; the datetime() form stays as the check.
_IS_OPEN = ("(t.closing_date > strftime('%Y-%m-%dT%H:%M:%S', 'now', '+5 hours', '+30 minutes')"
           " AND datetime(t.closing_date) > datetime('now', '+5 hours', '+30 minutes'))")

# A NULL next_capture_at means "never armed", and it must count as due now,
# not as "not due". Arming happens in exactly one place — latest_active's
# listing-poll upsert — so a tender only ever gets a schedule if the *latest*
# listing happens to carry it. Two routes leave an open tender permanently
# invisible to this sweep:
#
#   * run_due_captures clears the schedule to NULL the moment a tender looks
#     complete. If the portal later adds a document, or a re-check marks a
#     stored one lost, the tender is incomplete again with no schedule — and
#     the listing poll no longer carries it, because it is no longer among the
#     newest tenders. Nothing re-arms it.
#   * it was discovered by archive/CSV enumeration rather than the listing
#     poll, so it was never armed in the first place.
#
# Both end the same way: documents that were still downloadable sit untried
# until the portal deletes them at close. Treating NULL as due is bounded by
# the two conditions that follow it — the tender must still be open, and must
# actually have something outstanding — so this cannot reopen the 62,334-row
# flood the module docstring describes; that came from NULL *closing_date*
# being treated as open, which _IS_OPEN still forbids.
#
# Ordering is by closing date, not by how overdue the schedule is: when the
# batch cap bites, the tender that disappears from the portal soonest is the
# one that has to be tried first.
_DUE_TENDERS_SQL = f"""
    SELECT t.tender_id, t.detail_url, t.capture_attempts
    FROM tenders t
    WHERE t.detail_url IS NOT NULL
      AND (t.next_capture_at IS NULL
           OR datetime(t.next_capture_at) <= datetime('now'))
      AND {_IS_OPEN}
      AND (t.status != 'detailed'
           OR EXISTS (SELECT 1 FROM documents d WHERE d.tender_id = t.tender_id
                      AND d.status IN ('pending', 'failed', 'lost')))
    ORDER BY datetime(t.closing_date) ASC
    LIMIT ?
"""


# A share of each batch for tenders whose documents have never been tried,
# newest first. Closing-date order alone made a tender published with a two
# week window wait behind every tender closing before it: on 2026-11-13,
# 2026_CUMTA_725674_1 was 1,329th of 1,811 due, about 15 hours away, with its
# documents untried since discovery. Nothing was being lost (no linked
# document left pending at close since October; the nearest-closing due tender
# was three days out), so the rest of the batch keeps the closing order.
FRESH_SLOTS = 3
# Two plain queries joined here rather than one: ordering tenders by
# first_seen_at with an EXISTS on documents walked the whole tenders table
# (19 s). The pending, never-tried documents are a few thousand rows, reached
# through the status index; the tenders are then looked up by key.
_FRESH_DOCS_SQL = """
    SELECT DISTINCT tender_id FROM documents
    WHERE status = 'pending' AND download_url IS NOT NULL AND last_attempt_at IS NULL
"""
_FRESH_TENDERS_SQL = f"""
    SELECT t.tender_id, t.detail_url, t.capture_attempts, t.first_seen_at
    FROM tenders t
    WHERE t.tender_id = ?
      AND t.detail_url IS NOT NULL
      AND (t.next_capture_at IS NULL
           OR datetime(t.next_capture_at) <= datetime('now'))
      AND {_IS_OPEN}
"""


def due_rows(conn, limit: int) -> list:
    """This sweep's tenders: up to FRESH_SLOTS never-tried ones, newest
    first, then the closing-soonest fill the rest."""
    fresh = []
    for (tid,) in conn.execute(_FRESH_DOCS_SQL).fetchall():
        r = conn.execute(_FRESH_TENDERS_SQL, (tid,)).fetchone()
        if r is not None:
            fresh.append(r)
    fresh.sort(key=lambda r: r["first_seen_at"] or "", reverse=True)
    fresh = fresh[:min(FRESH_SLOTS, limit)]
    seen = {r["tender_id"] for r in fresh}
    rest = [r for r in conn.execute(_DUE_TENDERS_SQL, (limit,)).fetchall()
            if r["tender_id"] not in seen]
    return list(fresh) + rest[:max(0, limit - len(fresh))]


def _is_complete(conn, tender_id: str) -> bool:
    row = conn.execute("SELECT status FROM tenders WHERE tender_id = ?",
                       (tender_id,)).fetchone()
    if row is None or row["status"] != "detailed":
        return False
    outstanding = conn.execute(
        "SELECT 1 FROM documents WHERE tender_id = ? AND status IN"
        " ('pending', 'failed', 'lost') LIMIT 1", (tender_id,)).fetchone()
    return outstanding is None


# Set by _record_attempt so the caller's tally does not need a second read.
_last_was_complete = [0]


def _record_attempt(conn, row, tender_id: str, attempts_max: int = 6) -> bool:
    """Record the outcome of one capture attempt, tolerating a busy database.

    Returns False only if every attempt failed, in which case the tender stays
    due and will be tried again sooner than the schedule intends — degraded,
    but never worse than the behaviour this replaces.
    """
    import sqlite3
    import time as _time

    delay = 0.5
    for attempt in range(1, attempts_max + 1):
        try:
            if _is_complete(conn, tender_id):
                _last_was_complete[0] = 1
                conn.execute(
                    "UPDATE tenders SET capture_attempts=0, next_capture_at=NULL"
                    " WHERE tender_id=?", (tender_id,))
            else:
                _last_was_complete[0] = 0
                attempts = (row["capture_attempts"] or 0) + 1
                conn.execute(
                    "UPDATE tenders SET capture_attempts=?, next_capture_at=?"
                    " WHERE tender_id=?",
                    (attempts, next_attempt_after(attempts), tender_id))
            conn.commit()
            return True
        except sqlite3.OperationalError:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            if attempt < attempts_max:
                _time.sleep(delay)
                delay = min(delay * 2, 10.0)
    return False


def run_due_captures(conn, client, cfg, *, limit: int = 10, progress=None) -> dict:
    """Advance every tender currently due for a capture attempt, once each.

    A tender that comes back complete (detailed, nothing pending/failed/lost)
    has its schedule cleared — done, stop asking. One that is still incomplete
    is rescheduled one step further along the progressive backoff. Nothing is
    ever silently dropped: a tender not reached this sweep (the batch cap) is
    simply still due and is first in line next time (see due_rows for the
    order).
    """
    from .pipeline import fetch_and_store_detail

    _p = progress or (lambda m: log.debug(m))
    rows = due_rows(conn, limit)
    attempted = completed = 0
    for row in rows:
        tender_id = row["tender_id"]
        try:
            fetch_and_store_detail(conn, client, cfg, tender_id, row["detail_url"],
                                   download=True)
        except RequestCapExceeded:
            _p("  capture_retry: request cap reached; stopping sweep")
            break
        except Exception as exc:  # noqa: BLE001
            log.warning("capture retry failed for %s: %s", tender_id, exc)
        attempted += 1
        # Retried, because losing this write is not "one lost update" — it is
        # the backoff itself. next_capture_at is what stops a tender being
        # picked again immediately, so a failure here leaves it due, and the
        # next tick retries it, and fails to record that too. The backoff can
        # never be applied because applying it needs the lock that is
        # contended, which is exactly the pressure it exists to relieve.
        #
        # Seen on 2026-09-08: 36 of 99 lock failures in half an hour were two
        # tenders being retried in a tight loop, one of them at
        # capture_attempts=15 with no download_url on any of its documents —
        # a tender that can never complete, retried as fast as the loop came
        # round, spending portal requests each time.
        if not _record_attempt(conn, row, tender_id):
            log.warning("could not record capture attempt for %s; it will be "
                        "retried too soon", tender_id)
        else:
            completed += _last_was_complete[0]
    if attempted:
        _p(f"  capture_retry: {attempted} due tender(s), {completed} now complete")
    return {"attempted": attempted, "completed": completed}


class CaptureRetryWatch:
    """Wall-clock scheduler for ``run_due_captures``, ticked the same way as
    ``latest_active.LatestWatch`` so the two run on one shared clock without
    either call site needing to know both exist.
    """

    def __init__(self, cfg, *, interval_s: float | None = None, progress=None):
        opts = settings(cfg)
        self.cfg = cfg
        self.opts = opts
        self.interval = float(interval_s if interval_s is not None
                              else opts["check_interval_s"])
        self.progress = progress
        self.totals = {"ticks": 0, "attempted": 0, "completed": 0}
        self._next_due = 0.0
        self._running = False

    def due(self) -> bool:
        return time.monotonic() >= self._next_due

    def tick(self, conn, client, *, force: bool = False) -> dict | None:
        if self._running or not (force or self.due()):
            return None
        self._running = True
        try:
            res = run_due_captures(conn, client, self.cfg,
                                   limit=int(self.opts["batch_size"]),
                                   progress=self.progress)
            self.totals["ticks"] += 1
            self.totals["attempted"] += res["attempted"]
            self.totals["completed"] += res["completed"]
            return res
        except Exception as exc:  # noqa: BLE001
            # Ticked from inside other passes; must never be the reason one dies.
            log.warning("capture retry tick failed: %s", exc)
            return None
        finally:
            self._next_due = time.monotonic() + self.interval
            self._running = False
