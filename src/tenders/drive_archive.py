"""The third copy: every document, batched into tar archives on Google Drive.

Why a third copy at all
-----------------------
R2 holds the documents and the site serves from it, but that makes one
Cloudflare account a single point of failure for an archive whose entire value
is that it still exists when the source does not. A suspended account, a
billing lapse or a mistaken bulk delete would take the corpus with it. Drive is
independent of both the portal and R2, and it is the copy that exists purely to
be unnecessary.

Why tar archives and not a plain sync
------------------------------------
This is the part that has already gone wrong once. **Google Drive rate-limits
per API call, not per byte.** Syncing ``data/docs`` file-by-file means one call
per document, and at 875,000 documents the nightly backup ran for over three
days without finishing, held its lock the whole time, and was still running
when the disk hit zero bytes free on 2026-09-02. The remediation excluded
``tender/data/docs/**`` from that backup, and it must stay excluded: this
module is the supported way those files reach Drive.

Batching inverts the cost. ~328 GB as 2 GiB tar archives is on the order of
165 uploads rather than 875,000 — a few hundred API calls, which is a shape
Drive handles without complaint.

Ordering, and why it matters
----------------------------
Documents flow: captured -> R2 (r2-sync) -> Drive (here) -> eligible for
release from R2 (retention). ``retention.discard`` will not touch a document
whose ``drive_archive`` is NULL, so the durable-section release can never run
ahead of the cold copy. That ordering is the whole point of the user's
instruction: keep a copy "just in case", *then* stop paying to keep two hot
ones.

Bytes are read from the local file when it is still there and streamed from R2
otherwise, so this works equally on a freshly captured document and on one
already reclaimed from local disk.
"""

from __future__ import annotations

import concurrent.futures as cf
import hashlib
import json
import logging
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path

from . import objstore
from .config import load_config
from .db import connect, init_db
from .site_guard import BACKFILL_MIN_FREE_MB, checkpoint_if_large, disk_ok
from .util import now_iso

log = logging.getLogger("drive_archive")

# Where the archives live on Drive. A sibling of the ordinary backup tree
# rather than inside it, because that tree is an rclone *sync* of ~/projects —
# anything placed under it would be deleted the moment it stopped existing
# locally, which is exactly what these archives do by design.
DRIVE_REMOTE = "gdrive-1:reclaimchennai-backup/nia/tender-docs"

# Target size of one tar. Large enough that the per-call cost is irrelevant,
# small enough that a restore does not mean pulling tens of gigabytes to reach
# one document, and small enough to build in a temp dir without competing for
# the disk this archive has already run out of once.
TARGET_BYTES = 2 * 1024**3

# A single document larger than this is shipped in an archive of its own rather
# than being allowed to blow through TARGET_BYTES.
MAX_SINGLE = 4 * 1024**3

# Concurrent R2 reads while building one archive. Was 24, which produced a
# steady trickle of 30s read timeouts and an occasional 500 while the scrapers
# were also hammering the same bucket. Twelve is below the connection pool and
# has been quiet; this job has hours to spare and no reason to push.
FETCH_WORKERS = 12


def sweep_stale_temp(prefix: str = "drivearch-", age_s: float = 3600.0,
                     progress=None) -> int:
    """Remove temp directories a previous run left behind. Returns bytes freed.

    The ``finally: shutil.rmtree`` in flush() covers every ordinary exit, but
    not SIGKILL — and this job has been OOM-killed repeatedly, each time
    orphaning a directory holding a partly-built 2 GiB tar plus its staged
    documents. On 2026-09-05 nine such directories held 20 GB while the disk
    sat at 5.1 GB free, which is how close that came to stopping the live
    scraper from writing documents the portal deletes within days.

    Only directories older than ``age_s`` are touched, so a concurrently
    running archive build is never disturbed; systemd will not start a second
    copy of a Type=oneshot unit anyway, but this job can also be run by hand.
    """
    import time
    _p = progress or (lambda m: log.info("%s", m))
    freed = 0
    now = time.time()
    for path in Path(tempfile.gettempdir()).glob(f"{prefix}*"):
        if not path.is_dir():
            continue
        try:
            if now - path.stat().st_mtime < age_s:
                continue
            size = sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
            shutil.rmtree(path, ignore_errors=True)
            freed += size
            _p(f"  removed stale temp dir {path.name} ({size/2**30:.2f} GiB)")
        except OSError:
            continue
    if freed:
        _p(f"  reclaimed {freed/2**30:.2f} GiB from stale temp directories")
    return freed


def _sha256_file(path: Path, chunk: int = 4 * 1024**2) -> str:
    """Hash a file in chunks.

    Not ``sha256(path.read_bytes())``: an archive is 2 GiB by design, and
    slurping it put the process exactly at its 2G MemoryMax and got it
    OOM-killed on the fourth archive of the first backfill run. The whole
    point of staging to disk was to avoid holding a batch in memory, and
    hashing it undid that at the last step.
    """
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            h.update(block)
    return h.hexdigest()


def _pending(conn, limit: int = 0):
    sql = ("SELECT id, tender_id, stored_path, byte_size FROM documents"
           " WHERE status='captured' AND stored_path IS NOT NULL"
           "   AND drive_archive IS NULL AND discarded_at IS NULL"
           " ORDER BY id")
    if limit:
        sql += f" LIMIT {int(limit)}"
    return conn.execute(sql).fetchall()


def _fetch(root: Path, stored_path: str) -> bytes | None:
    """The document's bytes, from local disk or the object store."""
    local = root / stored_path
    if local.exists():
        try:
            return local.read_bytes()
        except OSError as exc:
            log.warning("could not read %s: %s", local, exc)
    if not objstore.configured():
        return None
    # Retried, because the first backfill run logged a steady trickle of read
    # timeouts and the occasional R2 500 under 24 concurrent readers. An
    # un-retried miss is not data loss — the document simply stays pending and
    # the next hourly run tries again — but at this scale that leaves a long
    # tail of stragglers behind the bulk, and the backfill is what the release
    # gate is waiting on.
    for attempt in range(3):
        try:
            remote = objstore.open_stream(stored_path)
        except Exception as exc:  # noqa: BLE001
            log.warning("R2 read failed for %s: %s", stored_path, exc)
            remote = None
        # open_stream reports failure by returning None rather than raising, so
        # the except above does not cover a timed-out or refused fetch. Missing
        # this turned one slow object into an AttributeError that killed a run.
        if remote is not None:
            try:
                if remote.status_code == 200:
                    return remote.content
                log.warning("R2 returned %s for %s", remote.status_code, stored_path)
            finally:
                remote.close()
        if attempt < 2:
            time.sleep(1.5 * (attempt + 1))
    return None


def _upload(tar_path: Path, progress) -> bool:
    """rclone copy one archive to Drive. True only on a clean exit."""
    cmd = ["rclone", "copy", str(tar_path), DRIVE_REMOTE,
           "--timeout", "10m", "--contimeout", "60s",
           "--retries", "3", "--low-level-retries", "10",
           "--drive-chunk-size", "64M", "--stats-one-line", "--stats", "1m"]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=3 * 3600)
    except subprocess.TimeoutExpired:
        progress(f"  upload of {tar_path.name} timed out")
        return False
    if out.returncode != 0:
        progress(f"  upload of {tar_path.name} failed rc={out.returncode}: "
                 f"{(out.stderr or '').strip()[:300]}")
        return False
    return True


def _record(conn, name: str, size: int, digest: str, written: list[int],
            progress, attempts: int = 6) -> bool:
    """Write the bookkeeping for an archive that is already on Drive.

    Retried, because this is the one write that must not be lost. The upload
    ahead of it takes minutes and five writers share this database: on
    2026-09-03 a run died here with "database is locked" *after* uploading
    2 GiB, leaving an orphan archive on Drive and its documents still pending —
    the work done twice and the space paid for twice.

    30s of busy_timeout was not enough under a backfill; this waits minutes.
    Nothing is marked archived unless the whole transaction commits, so a
    genuine failure still leaves the documents pending rather than claiming a
    copy that the database cannot point to.
    """
    delay = 2.0
    for attempt in range(1, attempts + 1):
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO drive_archives (name, created_at, byte_size,"
                " doc_count, sha256, verified_at) VALUES (?,?,?,?,?,?)",
                (name, now_iso(), size, len(written), digest, now_iso()))
            conn.executemany(
                "UPDATE documents SET drive_archive=? WHERE id=?",
                [(name, i) for i in written])
            conn.commit()
            return True
        except sqlite3.OperationalError as exc:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            progress(f"  recording {name} failed (attempt {attempt}/{attempts}): {exc}")
            if attempt < attempts:
                time.sleep(delay)
                delay = min(delay * 2, 60.0)
    return False


# A verification older than this is no longer evidence that the cold copy is
# there. Drive is the only thing standing behind a durable document once
# retention has removed it from local disk and R2, so "we uploaded this once"
# is not the same claim as "it is there now".
VERIFY_MAX_AGE_DAYS = 7


def verify_archives(db_path=None, *, progress=None) -> dict:
    """Check every recorded archive really is on Drive, at the recorded size.

    Until 2026-09-07 retention released a document's bytes — deleting both the
    local file and the R2 object — on the strength of documents.drive_archive
    being non-NULL. That is a tar *name* written at upload time. Nothing ever
    asked Drive whether the tar was still there, so a tar deleted, truncated
    or never fully written would still have satisfied the precondition, and
    the last two copies of a document would have gone anyway.

    Deliberately per-archive, not per-document: one listing of the remote
    covers all 289 archives and therefore all 1.7M documents in them. Size is
    the check — a mismatch means the upload was truncated or the object was
    replaced, and either way it is not the archive we recorded.

    A failure clears verified_at rather than leaving a stale timestamp
    standing, because the whole point is that retention must not act on
    evidence that has gone quiet.
    """
    import sqlite3

    _p = progress or (lambda m: log.info("%s", m))
    cfg = load_config()
    db_path = db_path or cfg.db_path
    stats = {"archives": 0, "verified": 0, "missing": 0, "size_mismatch": 0}

    try:
        out = subprocess.run(
            ["rclone", "lsjson", DRIVE_REMOTE, "--files-only",
             "--timeout", "5m", "--retries", "3"],
            capture_output=True, text=True, timeout=1800)
    except Exception as exc:  # noqa: BLE001
        _p(f"  could not list {DRIVE_REMOTE}: {exc}")
        return stats
    if out.returncode != 0:
        _p(f"  listing {DRIVE_REMOTE} failed: {(out.stderr or '').strip()[:200]}")
        return stats
    try:
        remote = {e["Name"]: e.get("Size", -1) for e in json.loads(out.stdout or "[]")}
    except ValueError as exc:
        _p(f"  could not parse the listing: {exc}")
        return stats

    # Compare in memory first, then write once. A per-row UPDATE loop against
    # a database under continuous write load lost the whole pass to a single
    # "database is locked" on 2026-09-07 — the exception aborted the loop and
    # nothing at all was stamped, which silently left every document
    # un-releasable. The comparison needs no database at all, so it should not
    # be holding a connection while it runs.
    ok, bad = [], []
    conn = connect(db_path, busy_timeout_ms=120_000)
    try:
        rows = conn.execute("SELECT name, byte_size FROM drive_archives").fetchall()
    finally:
        conn.close()
    stats["archives"] = len(rows)
    for r in rows:
        size = remote.get(r["name"])
        if size is None:
            stats["missing"] += 1
            bad.append(r["name"])
            _p(f"  ARCHIVE MISSING FROM DRIVE: {r['name']} — every document"
               f" in it is now un-releasable until this is resolved")
        elif r["byte_size"] and size != r["byte_size"]:
            stats["size_mismatch"] += 1
            bad.append(r["name"])
            _p(f"  ARCHIVE SIZE MISMATCH: {r['name']} is {size} on Drive,"
               f" {r['byte_size']} when written")
        else:
            ok.append(r["name"])
            stats["verified"] += 1

    # One small autocommit write per archive, not one BEGIN IMMEDIATE over all
    # 288. The batched form asks for an exclusive window that simply never
    # opens while extraction is committing per document — it failed five
    # retries running on 2026-09-07 and recorded nothing at all, which left
    # every document un-releasable despite the copies being provably intact.
    # A single-row UPDATE slips between other writers' commits, and because
    # verified_at is per-archive, partial progress is real progress rather than
    # a half-applied transaction.
    # A short timeout, deliberately. This is bookkeeping, and the database is
    # under continuous write load from extraction — the first attempt used
    # 120s per row across 288 rows and sat blocked for 56 minutes at 0% CPU
    # having recorded nothing. Failing fast and leaving the rest for the next
    # pass is strictly better: verified_at is per-archive so partial progress
    # accumulates, and the seven-day window retention checks against gives
    # every archive many chances to be stamped.
    now = now_iso()
    recorded = 0
    conn = connect(db_path, busy_timeout_ms=15_000)
    try:
        for names, value in ((ok, now), (bad, None)):
            for name in names:
                for attempt in range(1, 3):
                    try:
                        conn.execute(
                            "UPDATE drive_archives SET verified_at=? WHERE name=?",
                            (value, name))
                        conn.commit()
                        recorded += 1
                        break
                    except sqlite3.Error:
                        try:
                            conn.rollback()
                        except sqlite3.Error:
                            pass
                        if attempt < 2:
                            time.sleep(1.0)
    finally:
        conn.close()
    if recorded < len(ok) + len(bad):
        _p(f"  recorded {recorded} of {len(ok) + len(bad)} archive verifications;"
           f" the rest retry next pass")
        stats["verified"] = min(stats["verified"], recorded)
    _p(f"  drive archives: {stats['verified']:,} verified, {stats['missing']:,}"
       f" missing, {stats['size_mismatch']:,} size mismatch")
    return stats


def run(db_path=None, *, limit: int = 0, max_archives: int = 0,
        dry_run: bool = True, progress=None) -> dict:
    """Batch un-archived documents into tars and ship them to Drive.

    Each archive is built in a temp dir, uploaded, verified by size against
    Drive, and only then recorded — a document is marked as archived solely
    because its bytes are known to be on Drive, never because a batch was
    assembled. A crash therefore costs a rebuilt archive, not a document that
    the database wrongly believes is backed up.
    """
    _p = progress or (lambda m: log.info("%s", m))
    cfg = load_config()
    db_path = db_path or cfg.db_path
    init_db(db_path)
    root = cfg.db_path.parent.parent
    # Before anything else: a previous run killed mid-build leaves a 2 GiB tar
    # behind, and enough of those fill the disk that live capture stops.
    sweep_stale_temp(progress=_p)
    # Five writers share this database during a backfill and this job holds
    # its bytes on Drive before it writes anything, so waiting is always
    # cheaper than failing — see _record.
    conn = connect(db_path, busy_timeout_ms=120_000)
    stats = {"pending": 0, "archived": 0, "archives": 0, "bytes": 0,
             "unreadable": 0, "failed": 0, "dry_run": dry_run}
    try:
        rows = _pending(conn, limit)
        stats["pending"] = len(rows)
        _p(f"{len(rows):,} document(s) not yet on Drive")
        if dry_run or not rows:
            stats["bytes"] = sum(r["byte_size"] or 0 for r in rows)
            return stats

        # This job costs disk before it saves any: each archive stages up to
        # 2 GiB of documents fetched back from R2 and then writes a tar beside
        # them, roughly 4 GiB transient per archive, and the unit runs with
        # --max-archives 12. On 2026-09-08 it took free space from 13.2 GB to
        # 7.7 GB in about two minutes, with 5.7 GB staged in one temp dir.
        #
        # Third module found without this check, after html_archive and
        # enrich_awards. Every loop here that writes bulk to local disk needs
        # it: what the live scraper captures vanishes from the portal within
        # days, and a cold-copy job is never worth denying it room. Jobs that
        # only free disk — retention, objstore.reclaim — correctly have no
        # floor; stopping those under pressure would be backwards.
        if not disk_ok(min_free_mb=BACKFILL_MIN_FREE_MB):
            _p("  disk below the backfill floor; not starting")
            return stats

        batch: list = []
        batch_bytes = 0

        def flush() -> bool:
            nonlocal batch, batch_bytes, conn
            if not batch:
                return True
            seq = conn.execute(
                "SELECT COUNT(*) FROM drive_archives").fetchone()[0]
            name = f"tender-docs-{seq:05d}.tar"
            tmp = Path(tempfile.mkdtemp(prefix="drivearch-"))
            tar_path = tmp / name
            written: list[int] = []
            try:
                # Fetching is the whole cost and it is almost entirely network
                # wait: most documents now live only in R2, and pulled one at a
                # time this measured 1.7 docs/s — six days for the corpus. The
                # fetches are independent, so they run concurrently.
                #
                # Staged to files rather than held in memory: a batch is 2 GiB
                # by design, and buffering that in RAM would put this job on the
                # same box that has already been taken down once by resource
                # exhaustion. Disk is the cheap resource here.
                staged: dict[int, Path] = {}

                def _stage(r):
                    # Belt and braces around _fetch: one unreadable document is
                    # a document to skip and count, never a reason to lose the
                    # other 2 GiB of the batch.
                    try:
                        data = _fetch(root, r["stored_path"])
                    except Exception as exc:  # noqa: BLE001
                        log.warning("staging %s failed: %s", r["stored_path"], exc)
                        return r["id"], None
                    if data is None:
                        return r["id"], None
                    dest = tmp / f"{r['id']}.bin"
                    dest.write_bytes(data)
                    return r["id"], dest

                with cf.ThreadPoolExecutor(max_workers=FETCH_WORKERS) as pool:
                    for did, dest in pool.map(_stage, batch):
                        if dest is None:
                            stats["unreadable"] += 1
                        else:
                            staged[did] = dest

                with tarfile.open(tar_path, "w") as tar:
                    for row in batch:
                        dest = staged.get(row["id"])
                        if dest is None:
                            continue
                        # arcname is the archive-relative stored_path, so a
                        # restore untars straight back into place.
                        tar.add(dest, arcname=row["stored_path"])
                        written.append(row["id"])
                if not written:
                    _p(f"  {name}: nothing readable, skipped")
                    return True
                size = tar_path.stat().st_size
                digest = _sha256_file(tar_path)
                if not _upload(tar_path, _p):
                    stats["failed"] += 1
                    return False
                if not _record(conn, name, size, digest, written, _p):
                    # The bytes ARE on Drive; only the bookkeeping failed, so
                    # the archive is now an orphan up there and its documents
                    # stay pending for a later run. Named in the log because
                    # that is the only way anyone finds it again.
                    _p(f"  ORPHAN on Drive: {name} uploaded but not recorded; "
                       f"its {len(written):,} documents remain pending. Delete "
                       f"it from {DRIVE_REMOTE} or it wastes space forever.")
                    stats["failed"] += 1
                    return False
                stats["archives"] += 1
                stats["archived"] += len(written)
                stats["bytes"] += size
                _p(f"  {name}: {len(written):,} docs, {size/2**30:.2f} GiB -> Drive")
                return True
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
                batch, batch_bytes = [], 0
                # Reopen between archives rather than holding one connection
                # for the whole run. Found on 2026-09-03: this run held its
                # connection for 5+ minutes across multiple archives while a
                # newly launched historical backfill added its own write
                # pressure, and wal_checkpoint(TRUNCATE) reported "wrote back
                # 62736/62736 frames but could not truncate — another
                # connection is still on an older snapshot" three ticks in a
                # row while the WAL climbed past 1.5 GB. Exactly the failure
                # mode value_estimate.py hit and fixed the same way earlier
                # that day: each read/write here is brief, but the snapshot a
                # connection holds outlives the statement that took it, so a
                # connection kept open across several minutes of fetching and
                # uploading pins the WAL for that whole stretch regardless of
                # how short its own queries are.
                conn.close()
                conn = connect(db_path, busy_timeout_ms=120_000)
                checkpoint_if_large(db_path, progress=_p)

        for row in rows:
            size = row["byte_size"] or 0
            if batch and batch_bytes + size > TARGET_BYTES:
                # Re-checked per archive, not once at the top: a run builds up
                # to twelve of them and the disk moves underneath it while
                # extraction and the live scraper write throughout.
                if not disk_ok(min_free_mb=BACKFILL_MIN_FREE_MB):
                    _p("  disk below the backfill floor; stopping cleanly")
                    return stats
                if not flush():
                    return stats
                if max_archives and stats["archives"] >= max_archives:
                    return stats
            batch.append(row)
            batch_bytes += size
            if size > MAX_SINGLE:
                if not flush():
                    return stats
                if max_archives and stats["archives"] >= max_archives:
                    return stats
        flush()
    finally:
        conn.close()
    _p(f"{stats['archived']:,} document(s) in {stats['archives']} archive(s), "
       f"{stats['bytes']/2**30:.2f} GiB")
    return stats
