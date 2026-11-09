"""What this archive keeps forever, and what it only reads.

Not every document is equally at risk, and until 2026-09-03 this project
treated them as if they were. Measured across the whole corpus, the portal's
behaviour splits cleanly in two:

===========================  =========  ==========  ==================
section                      captured   lost        observed lifetime
===========================  =========  ==========  ==================
NIT Document                    28,613  51,591      median 4 days
Work Item Documents             21,822  76,527      median 4 days
Award of Contract              104,993       0      up to 11.6 years
Stage summary                  647,452   1,956      up to 11.7 years
===========================  =========  ==========  ==================

The tender-phase documents are *ephemeral*. They are taken down within days of
bidding closing — 100% of the NIT and work-item documents for tenders
published in 2022, 2023, 2024 and 2025 were already gone before this archive
could reach them, and only the 2026 ones survive. When one of those is lost it
is lost everywhere; this archive is the only remaining copy, which is the
entire reason the project exists.

The award and stage documents are not. The portal serves them for over a
decade: 42% of the award documents here were fetched more than a year after
their tender was published, and the oldest successful fetch was 11.6 years
after. For the same 2024 tenders where all 5,145 NIT documents had already
gone, 1,903 award documents were still there to take.

So they are treated differently, at the user's direction (2026-09-03): the
data inside every document is extracted and kept forever, and the *bytes* of
the portal-durable ones are released once that extraction is safely done.
They cost 263.7 GB — 86% of storage — to hold copies of things the source
still publishes, while the 41.8 GB that can never be recovered is the part
worth paying for.

**Nothing here is a shortcut around capture.** Every document is still
downloaded and still parsed. This module runs strictly *after* the data is in
the database, and it refuses to touch a document whose data is not there yet —
see ``_ELIGIBLE`` for the exact conditions. Releasing bytes we have read is a
storage decision; not reading them would be a different and much worse one.
"""

from __future__ import annotations

import logging
from pathlib import Path

from . import objstore
from .config import load_config
from .db import connect, init_db
from .drive_archive import VERIFY_MAX_AGE_DAYS
from .site_guard import checkpoint_if_large
from .util import now_iso

log = logging.getLogger("retention")

# Sections the portal keeps for years, so a released copy can be fetched again.
# Adding to this set means deciding that the source will still have the
# document years from now — justify it with loss statistics like the table
# above, not with how big the files happen to be.
PORTAL_DURABLE = ("Award of Contract", "Stage summary")

# Everything else is kept forever and this module must never touch it. Named
# explicitly rather than derived as "not durable" so that a new section
# appearing in the corpus is retained by default: the failure mode of guessing
# wrong here is permanent, one-way data loss.
IRREPLACEABLE = ("NIT Document", "Work Item Documents", "PreBid Meeting Document",
                 "Extracted from zip", "Extracted from rar")

# A document is eligible to have its bytes released only when everything it
# carries is already recorded somewhere else:
#
#   * ``doc_text`` holds its extracted text, so the words remain searchable and
#     quotable without the file;
#   * for an award document, ``tenders.award_probed_at`` is set, which is what
#     enrich_awards writes once it has read the PDF. That matters beyond the
#     text: the award date and signing officer come out of the PDF's *digital
#     signature dictionary*, not its text, so text alone is not proof the
#     document has been fully mined;
#   * for a stage document, ``tenders.stage_summary_at`` is set, which is when
#     stage_summary parsed the bid table into ``stage_summary_json``.
#
#   * ``drive_archive`` names the tar on Google Drive that holds its bytes,
#     AND that tar has been confirmed present on Drive at its recorded size
#     within VERIFY_MAX_AGE_DAYS. Until 2026-09-07 only the name was checked,
#     which is a database string written at upload time — a tar deleted,
#     truncated or never fully written still satisfied it, and this function
#     would then delete the last two copies of the document anyway. "We
#     uploaded this once" is not the same claim as "it is there now".
#     This is the "just in case" copy, and it is a hard precondition: R2 is one
#     Cloudflare account, and releasing a document on the strength of the
#     portal alone would leave the archive with no copy of its own of something
#     a department could stop publishing tomorrow. The portal's ten-year
#     retention is why re-fetching is *possible*; the Drive copy is why we do
#     not have to rely on it.
#
# The ordering is the whole safety property. Discarding before extraction would
# turn a storage saving into silent data loss, and 42,058 documents were still
# waiting on extraction when this was written; discarding before the Drive copy
# exists would make the portal the only holder of 86% of the corpus.
_ELIGIBLE = """
    SELECT d.id, d.stored_path, d.byte_size, d.section
      FROM documents d
      JOIN doc_text x ON x.document_id = d.id AND x.char_count > 0
                     -- Text read from these bytes, not an earlier copy: the
                     -- extractor re-queues on extracted_at < downloaded_at, and
                     -- releasing in that gap let re-extraction find no file and
                     -- erase the text (24,427 documents, found 2026-11-09).
                     AND (d.downloaded_at IS NULL OR x.extracted_at >= d.downloaded_at)
                     AND x.method NOT IN ('error', 'missing', 'timeout', 'deferred')
      JOIN tenders  t ON t.tender_id   = d.tender_id
      JOIN drive_archives a ON a.name = d.drive_archive
     WHERE d.status = 'captured'
       AND d.stored_path IS NOT NULL
       AND d.discarded_at IS NULL
       AND d.section IN (?, ?)
       AND d.drive_archive IS NOT NULL
       AND a.verified_at IS NOT NULL
       AND a.verified_at > datetime('now', ?)
       AND ( (d.section = 'Award of Contract' AND t.award_probed_at IS NOT NULL)
          OR (d.section = 'Stage summary'     AND t.stage_summary_at IS NOT NULL) )
"""

# How often the connection is closed and reopened during a pass. Matches
# value_estimate.REOPEN_READER_EVERY and the same fix applied to
# drive_archive.py the same day: a connection held for the whole run keeps an
# aging read snapshot alive, and other connections' writes can start failing
# against it with SQLITE_BUSY_SNAPSHOT (fails in well under a second, not the
# 60s busy_timeout — retrying the identical statement fails identically every
# time) long before this pass itself hits a checkpoint-truncation problem. A
# run releasing thousands of documents at roughly one every few seconds
# (each costs an R2 DELETE round trip) can run for the better part of an hour;
# reopening periodically caps how long any one snapshot can go stale.
REOPEN_EVERY = 200


def eligible_count(db_path=None, *, before: str | None = None) -> dict:
    """How many documents could be released, and how much they hold."""
    cfg = load_config()
    conn = connect(db_path or cfg.db_path, read_only=True)
    sql = _ELIGIBLE
    params: list = [*PORTAL_DURABLE, f"-{VERIFY_MAX_AGE_DAYS} days"]
    if before:
        sql += " AND t.published_date < ?"
        params.append(before)
    try:
        rows = conn.execute(
            f"SELECT COUNT(*) n, COALESCE(SUM(byte_size),0) b FROM ({sql})",
            params).fetchone()
        return {"documents": rows[0], "bytes": rows[1]}
    finally:
        conn.close()


def cutoff_for_days(days: int) -> str:
    """ISO date ``days`` before today, for use as ``before``."""
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) - timedelta(days=days)).date().isoformat()


def _mark_discarded(conn, document_id: int, attempts: int = 6) -> bool:
    """Record a release that has already happened, tolerating a busy database.

    Called only after both copies of a document are already gone, which is
    what makes retrying essential rather than merely nice: an ordinary write
    that fails leaves the prior state standing, but this one's prior state was
    already destroyed by the two deletes before it. A 30s busy_timeout was not
    enough under five concurrent writers on 2026-09-03 — it self-healed on the
    next pass only because objstore.delete() treats a 404 as success, not
    because anything here caught the failure.
    """
    import sqlite3
    import time as _time

    delay = 1.0
    for attempt in range(1, attempts + 1):
        try:
            conn.execute("UPDATE documents SET discarded_at=? WHERE id=?",
                        (now_iso(), document_id))
            conn.commit()
            return True
        except sqlite3.OperationalError:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            if attempt < attempts:
                _time.sleep(delay)
                delay = min(delay * 2, 30.0)
    return False


def discard(db_path=None, *, limit: int = 0, before: str | None = None,
            dry_run: bool = True, progress=None) -> dict:
    """Release the bytes of documents whose data is already extracted.

    ``before`` restricts to tenders published before an ISO date, which is how
    a first bulk pass is kept to older material while the mechanism is watched.

    Local file first, then the bucket, and only then is ``discarded_at``
    written. In that order a crash anywhere leaves the row still claiming the
    document is held, which costs a retry; the reverse order would leave the
    database asserting we hold bytes that are gone, and a reader would find a
    dead link where the archive promised evidence.

    ``dry_run`` defaults to True, matching objstore.reclaim — this deletes
    things, so it does not do so by accident.
    """
    _p = progress or (lambda m: log.info("%s", m))
    cfg = load_config()
    db_path = db_path or cfg.db_path
    init_db(db_path)
    root = cfg.db_path.parent.parent
    # Five writers share this database during a backfill, and this pass runs
    # for its whole duration on one connection — see _mark_discarded for why a
    # short timeout here is worse than usual.
    conn = connect(db_path, busy_timeout_ms=60_000)
    stats = {"examined": 0, "released": 0, "freed_bytes": 0,
             "local_removed": 0, "remote_removed": 0, "failed": 0,
             "dry_run": dry_run}
    if not objstore.configured():
        _p("no object store configured; refusing to discard")
        return stats
    sql = _ELIGIBLE
    params: list = [*PORTAL_DURABLE, f"-{VERIFY_MAX_AGE_DAYS} days"]
    if before:
        sql += " AND t.published_date < ?"
        params.append(before)
    sql += " ORDER BY d.id"
    if limit:
        sql += f" LIMIT {int(limit)}"
    try:
        for row in conn.execute(sql, params).fetchall():
            stats["examined"] += 1
            if stats["examined"] % REOPEN_EVERY == 0:
                # Unconditional, checked before any of this row's own outcome
                # is known — not only on the success path. A stretch of
                # consecutive local-unlink or remote-delete failures (the
                # continue targets below) must not be able to skip this and
                # extend exactly the stale-snapshot window it exists to bound.
                conn.close()
                conn = connect(db_path, busy_timeout_ms=60_000)
                checkpoint_if_large(db_path, progress=_p)
            stored = row["stored_path"]
            if dry_run:
                stats["released"] += 1
                stats["freed_bytes"] += row["byte_size"] or 0
                continue
            local = root / stored
            if local.exists():
                try:
                    local.unlink()
                    stats["local_removed"] += 1
                except OSError as exc:
                    log.warning("could not remove %s: %s", local, exc)
                    stats["failed"] += 1
                    continue
            if not objstore.delete(stored):
                # The bucket copy is still there; leaving discarded_at unset
                # means the next pass tries again rather than the row silently
                # claiming a release that only half happened.
                stats["failed"] += 1
                continue
            stats["remote_removed"] += 1
            # Both copies are already gone by this point, which is what makes
            # this write different from an ordinary update: failing to record
            # it does not leave the old state intact, it leaves the database
            # believing bytes exist that do not. On 2026-09-03 this hit
            # "database is locked" under five concurrent writers after 2,000
            # clean releases and crashed the whole run uncaught — one document
            # was left claiming its bytes were held when they were not, until
            # the next pass's objstore.delete() returned true-on-404 and
            # self-healed it. Retrying here is what stops that gap opening at
            # all rather than relying on the next run to close it.
            if not _mark_discarded(conn, row["id"]):
                stats["failed"] += 1
                _p(f"  COULD NOT RECORD the release of {stored} (id={row['id']}) "
                   f"after retries; its bytes are already gone from disk and R2 "
                   f"but the database still shows it held — will retry next pass")
                continue
            stats["released"] += 1
            stats["freed_bytes"] += row["byte_size"] or 0
            if stats["released"] % 500 == 0:
                _p(f"  released {stats['released']:,} "
                   f"({stats['freed_bytes']/2**30:.2f} GiB)")
    finally:
        conn.close()
    _p(f"{stats['examined']:,} examined | {stats['released']:,} released "
       f"{stats['freed_bytes']/2**30:.2f} GiB | {stats['failed']:,} failed")
    return stats
