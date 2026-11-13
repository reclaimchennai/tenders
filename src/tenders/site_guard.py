"""Keep the public site answering while a backfill is running.

On 2026-08-21 the lifecycle backfill — 14 workers at 0.4s, plus the historical
enumeration, plus the award sweep — drove the box to a load average of 4.6 and
the site to a 30-second timeout. Readers in a Telegram group reported "server
down" while the archive was, from its own point of view, working perfectly. It
was not a crash: every service was active, every probe eventually returned. The
site was simply starved behind the writes.

That is the same shape as the 2026-08-15 outage the watchdog exists for, and
the watchdog could not have helped with either. Restarting tenders-web does
nothing when the cause is another process holding the disk, which is precisely
what happened on 15 August too.

So the backfill yields instead. Before each batch it asks the site how it is
doing, and if the answer is slow it waits. The archive has weeks to catch up
and the readers have now; a backfill that finishes a day later costs nothing,
and a site that stops answering costs the trust the whole project runs on.

Deliberately measured from *outside* the process: an in-process check would
share the same connection pool and the same interpreter, and would report
health the readers are not getting.
"""

from __future__ import annotations

import logging
import pathlib
import time
import urllib.error
import urllib.request

log = logging.getLogger("site_guard")

# The public site's own health endpoint. Cheap by design — the watchdog hits it
# every two minutes — so polling it between batches costs nothing.
HEALTH_URL = "http://127.0.0.1:8013/healthz"

# Above this the site is being starved. Chosen from measurement, not taste: a
# healthy response to this endpoint is a few milliseconds, and it reached 30
# seconds under the backfill. One second already means readers are waiting.
SLOW_S = 1.0

# How long to stand down once the site is slow, and how long to keep trying
# before giving up and running anyway — a permanently unhealthy site must not
# silently stop the archive from ever catching up.
BACKOFF_S = 20.0
MAX_WAIT_S = 600.0


def probe(url: str = HEALTH_URL, timeout: float = 10.0) -> float | None:
    """Seconds for the site to answer, or None if it did not."""
    started = time.monotonic()
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            resp.read(2048)
    except (urllib.error.URLError, OSError, ValueError):
        return None
    return time.monotonic() - started


# WAL growth ceiling. On 2026-08-29 a full-throttle backfill wrote faster than
# SQLite's nightly checkpoint could drain, growing the WAL to 13.6 GB against a
# 2.9 GB database and taking the disk from comfortable to 799 MB free in under
# an hour — the same failure mode as the 44 GB WAL that caused the 2026-08-15
# outage. tenders-dbmaint only checkpoints once a day at 04:30, which is fine
# at normal write rates and was nowhere near fine at backfill rates.
#
# Rather than trust a nightly timer to keep pace with however fast a backfill
# happens to be running, the backfill checks its own WAL and truncates it
# itself, at the same cadence it already checks site health.
WAL_CEILING_MB = 500.0
# How long a TRUNCATE checkpoint may wait for readers, holding writers off.
CHECKPOINT_WAIT_MS = 1000


# 2026-08-29: ENOSPC crashed the stage sweep on every single tender once the
# disk hit zero, tripped systemd's restart-storm limit within four minutes, and
# left the unit dead (not paused, not retrying — dead) for twelve hours until a
# human restarted it by hand. wait_until_healthy and checkpoint_if_large guard
# against the write pressure that leads to a full disk; this guards against the
# disk actually being full, which is a different failure and needs its own
# check — a slow site or a large WAL do not necessarily mean no space is left,
# and no space left crashes every writer regardless of how healthy the site is.
MIN_FREE_MB = 500.0

# A much higher floor for *backfills*, which capture documents the portal will
# still have tomorrow — stage summaries and award documents it serves for a
# decade. The live scraper keeps the 500 MB floor above because what it
# captures disappears from the portal within days of bidding closing and is
# genuinely unrepeatable; it should be the last thing on this box to stop.
#
# 20 GB, not 500 MB, because 500 MB is a floor for "about to crash", not for
# "safe". On 2026-09-05 the stage backfill captured at 37 documents/second
# against extraction's 8.8/second, and since durable documents no longer go to
# R2 they can only be freed after extraction reads them — so the local tree
# grew to 98.9 GB and the disk reached 5.1 GB free with this guard never
# firing, because 5.1 GB is still comfortably above 500 MB. At that point the
# live scraper was a few hours from being unable to write at all.
BACKFILL_MIN_FREE_MB = 20_000.0


# How much unextracted work the archive tolerates before it stops collecting
# more of the kind that has to be extracted before it can be freed.
#
# This is the imbalance that caused the 2026-09-05 disk emergency. The stage
# sweep captures at ~37 documents/second; extraction reads them at ~3.6. Since
# durable documents no longer go to R2, extraction is the *only* thing that can
# release them, so every second the sweep ran at full speed added ~33 documents
# that could not be freed. The local tree reached 98.9 GB and the disk 5.1 GB
# free, and the only reason it stopped was a human noticing.
#
# The disk floor catches that eventually, but only once the disk is nearly
# gone. This catches it at the cause: a producer that outruns its consumer
# stops until the consumer catches up. 50,000 documents is roughly 16 GB at the
# observed ~330 KB average — large enough that the sweep runs in long useful
# stretches, small enough that a full backlog never approaches the disk floor.
MAX_EXTRACTION_BACKLOG = 50_000


def extraction_backlog(db_path) -> int:
    """Documents captured but not yet successfully extracted.

    Counted rather than estimated because the number is the whole point: this
    is what a producer checks before deciding it has produced enough.
    """
    import sqlite3

    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=30)
    except sqlite3.Error:
        return 0  # cannot measure -> do not block collection on that basis
    try:
        conn.execute("PRAGMA busy_timeout = 30000")
        return conn.execute(
            "SELECT COUNT(*) FROM documents d"
            " LEFT JOIN doc_text x ON x.document_id = d.id"
            " WHERE d.status='captured'"
            "   AND (x.document_id IS NULL OR x.method IN ('missing','deferred'))"
        ).fetchone()[0]
    except sqlite3.Error:
        return 0
    finally:
        conn.close()


# The count above takes ~90 s once its pages are out of memory (a random read
# of every captured document's text row), and the stage sweep asked it after
# every tender: on 2026-10-08 the guard, not the sweep, held the disk at 99%.
# A reading stays good for as long as the fastest producer could not have used
# up the headroom it showed: at 40 documents a second, 58 against a ceiling of
# 50,000 is good for the full ten minutes, and near the ceiling every call
# measures again.
_PRODUCER_DOCS_PER_S = 40
_BACKLOG_MAX_AGE_S = 600
_backlog_seen: dict = {}


def _backlog_cached(db_path, max_backlog: int) -> int:
    import time
    key = str(db_path)
    hit = _backlog_seen.get(key)
    now = time.monotonic()
    if hit:
        value, at = hit
        allowed = min(_BACKLOG_MAX_AGE_S,
                      max(0, max_backlog - value) / _PRODUCER_DOCS_PER_S)
        if now - at < allowed:
            return value
    value = extraction_backlog(db_path)
    _backlog_seen[key] = (value, now)
    return value


def extraction_keeping_up(db_path, *, max_backlog: int = MAX_EXTRACTION_BACKLOG,
                          progress=None) -> bool:
    """False when there is more unextracted work than the archive should add to.

    Only for producers of documents that must be extracted before they can be
    released — the stage sweep above all. Metadata-only backfills (tender
    detail, status enumeration) create no such work and must not be gated on
    it, or they would stall behind a queue they are not filling.
    """
    _p = progress or (lambda m: log.info("%s", m))
    backlog = _backlog_cached(db_path, max_backlog)
    if backlog <= max_backlog:
        return True
    _p(f"  extraction backlog is {backlog:,} (ceiling {max_backlog:,});"
       f" pausing collection until it drains")
    return False


def disk_ok(path=".", *, min_free_mb: float = MIN_FREE_MB) -> bool:
    """False if the filesystem holding ``path`` is below the free-space floor.

    Backfills should pass ``min_free_mb=BACKFILL_MIN_FREE_MB``: they collect
    documents the portal will still serve tomorrow, so pausing one costs a
    delay, while letting the disk fill costs the live scraper the documents
    that vanish within days.
    """
    import shutil

    try:
        free = shutil.disk_usage(path).free
    except OSError:
        return True  # cannot check -> do not block a sweep on that basis
    return free / 2**20 >= min_free_mb


def checkpoint_if_large(db_path, *, ceiling_mb: float = WAL_CEILING_MB,
                        progress=None) -> bool:
    """Truncate the WAL if it has grown past ``ceiling_mb``. Never raises.

    TRUNCATE requires no other connection to be mid-transaction; if one is, it
    checkpoints what it can and leaves the rest for next time rather than
    blocking the caller. That is what "never raises" is protecting: a
    checkpoint failing must not be the reason a backfill stops.
    """
    import sqlite3

    _p = progress or (lambda m: log.info("%s", m))
    wal = pathlib.Path(str(db_path) + "-wal")
    try:
        size_mb = wal.stat().st_size / 2**20
    except OSError:
        return False
    if size_mb < ceiling_mb:
        return False
    # PASSIVE first: it writes back every frame it can without taking the
    # write lock or waiting on anyone. TRUNCATE then only has to reset the
    # file, and it is given CHECKPOINT_WAIT_MS, not 30 s, because while it
    # waits for readers it blocks every writer. With the web app always
    # reading, the 30 s wait ran to the end each time: measured on
    # 2026-11-13, the stage sweep and retention each held the write lock for
    # 30-31 s inside this call, which is what put other writers past their
    # own 30 s timeout. A WAL that cannot be reset now is reset next pass.
    try:
        conn = sqlite3.connect(str(db_path), timeout=CHECKPOINT_WAIT_MS / 1000)
        conn.execute(f"PRAGMA busy_timeout = {int(CHECKPOINT_WAIT_MS)}")
        conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
        result = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        conn.close()
    except sqlite3.Error as exc:
        _p(f"  WAL checkpoint failed (will retry next pass): {exc}")
        return False
    # (busy, total_frames_in_wal, frames_checkpointed) — that is the order
    # SQLite documents, and the two trailing values were previously read the
    # other way round. It logged "checkpointed 57432/57432" during the
    # 2026-08-31 incident, which read as "everything is fine, it just could not
    # truncate" — in fact both numbers being equal was the tell that the frames
    # were all written back and something was holding the file open anyway.
    # Naming them correctly is what makes the difference visible next time.
    busy, wal_frames, checkpointed = result
    if busy:
        _p(f"  WAL was {size_mb:.0f} MB; wrote back {checkpointed}/{wal_frames} "
           f"frames but could not truncate — another connection is still on an "
           f"older snapshot, so the file cannot be reused yet")
    else:
        _p(f"  WAL was {size_mb:.0f} MB; checkpointed and truncated")
    return True


def wait_until_healthy(*, slow_s: float = SLOW_S, backoff_s: float = BACKOFF_S,
                       max_wait_s: float = MAX_WAIT_S, progress=None) -> bool:
    """Block while the site is slow. True if it is healthy, False if we gave up.

    Giving up still returns and lets the caller proceed: an archive that stops
    collecting because a health endpoint is unreachable has traded a slow site
    for a missing one, and the documents it is chasing disappear on a schedule
    the portal sets.
    """
    _p = progress or (lambda m: log.info("%s", m))
    waited = 0.0
    while True:
        took = probe()
        if took is not None and took <= slow_s:
            return True
        if waited >= max_wait_s:
            _p(f"  site still slow after {waited:.0f}s; continuing anyway")
            return False
        why = "unreachable" if took is None else f"{took:.1f}s"
        _p(f"  site is {why} — pausing {backoff_s:.0f}s so readers get served")
        time.sleep(backoff_s)
        waited += backoff_s
