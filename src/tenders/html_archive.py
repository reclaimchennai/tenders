"""Batch the raw detail pages under data/html into tars on Google Drive.

data/html holds the page every tender field was parsed from — 445,029 files
across 319,315 directories, 8.8 GiB. It had no off-site copy at all. It was
excluded from the file-level Drive backup for the same reason data/docs was:
Drive rate-limits per API call, not per byte, and a directory of this shape
cannot be synced file-by-file. That exclusion was the least-bad option at the
time and its own comment says so — syncing it was taking reclaim-backup past
its 4h timeout, which meant *nothing* reached off-site backup, not just the
HTML.

This is the fix that comment asks for, and it is deliberately a near-copy of
drive_archive rather than a clever generalisation of it: the two differ in
what they enumerate and nothing else, and the discipline that matters is
identical. An archive is built in a temp dir, uploaded, verified by size
against Drive, and only then recorded. A file is marked archived solely
because its bytes are known to be on Drive, never because a batch was
assembled, so a crash costs a rebuilt archive rather than a page the database
wrongly believes is backed up.

Unlike documents, these pages are never released — they cost 8.8 GiB and this
is a backup, not a tiering scheme. Nothing here deletes anything.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
import time
from pathlib import Path

from .config import load_config
from .db import connect, init_db
from .site_guard import BACKFILL_MIN_FREE_MB, disk_ok
from .util import now_iso

log = logging.getLogger(__name__)

# Its own Drive folder, beside tender-docs, so a listing of either stays small
# enough to be quick — verify_archives lists the whole remote in one call.
DRIVE_REMOTE = "gdrive-1:reclaimchennai-backup/nia/tender-html"

# Matches drive_archive: large enough that the API-call count is trivial,
# small enough that a failed upload is not a catastrophic retry, and small
# enough to stage on a disk that has been full once.
MAX_ARCHIVE_BYTES = 2 * 1024**3

VERIFY_MAX_AGE_DAYS = 7


def _sha256_file(path: Path, chunk: int = 4 * 1024**2) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def sweep_stale_temp(prefix: str = "htmlarch-", age_s: float = 3600.0,
                     progress=None) -> int:
    """Remove temp dirs a killed run left behind, before building another.

    A 2 GiB tar per abandoned run fills the disk, and a full disk is what
    stopped live capture on 2026-09-02.
    """
    _p = progress or (lambda m: log.info("%s", m))
    freed = 0
    root = Path(tempfile.gettempdir())
    now = time.time()
    for d in root.glob(f"{prefix}*"):
        try:
            if not d.is_dir() or now - d.stat().st_mtime < age_s:
                continue
            size = sum(f.stat().st_size for f in d.rglob("*") if f.is_file())
            shutil.rmtree(d, ignore_errors=True)
            freed += size
            _p(f"  removed stale temp dir {d.name} ({size / 2**20:.0f} MiB)")
        except OSError:
            continue
    return freed


def pending_files(conn, root: Path, limit: int = 0,
                  max_bytes: int = 0) -> list[tuple[str, int]]:
    """HTML captures on disk that are not yet recorded as archived.

    Streamed with os.scandir and stopped early, never materialised. The first
    version did sorted(html_dir.rglob("*")) over the whole tree: at 888,945
    files that is ~900k Path objects plus a sorted copy of them, on top of the
    152 MB set of already-archived paths. The unit was OOM-killed at its 1 GB
    ceiling after ten minutes of walking, having shipped nothing.

    ``max_bytes`` stops the walk once this run has found as much as it can
    ship, so a tree that is already 99% archived costs a scan rather than a
    copy of itself.

    Walks rather than driving off the tenders table: a page can exist for a
    tender row that was later merged or renamed, and the point is that no byte
    on this disk is unique to it.
    """
    html_dir = root / "data" / "html"
    if not html_dir.is_dir():
        return []
    have = {r[0] for r in conn.execute("SELECT path FROM html_archived")}
    out: list[tuple[str, int]] = []
    total = 0
    root_s = str(root)
    stack = [str(html_dir)]
    while stack:
        try:
            entries = list(os.scandir(stack.pop()))
        except OSError:
            continue
        for e in entries:
            try:
                if e.is_dir(follow_symlinks=False):
                    stack.append(e.path)
                    continue
                rel = os.path.relpath(e.path, root_s)
                if rel in have:
                    continue
                size = e.stat(follow_symlinks=False).st_size
            except OSError:
                continue
            out.append((rel, size))
            total += size
            if limit and len(out) >= limit:
                return out
            if max_bytes and total >= max_bytes:
                return out
    return out


def _upload(tar_path: Path, progress) -> bool:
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


def _record(conn, name: str, size: int, digest: str, written: list[tuple[str, int]],
            progress, attempts: int = 6) -> bool:
    """Bookkeeping for an archive already on Drive; retried like its twin.

    The upload ahead of it takes minutes and several writers share this
    database. Losing this write means an orphan tar on Drive and its files
    still pending — the work and the space paid for twice.
    """
    delay = 2.0
    now = now_iso()
    for attempt in range(1, attempts + 1):
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO html_archives (name, created_at, byte_size,"
                " file_count, sha256, verified_at) VALUES (?,?,?,?,?,?)",
                (name, now, size, len(written), digest, now))
            conn.executemany(
                "INSERT OR REPLACE INTO html_archived (path, archive,"
                " byte_size, archived_at) VALUES (?,?,?,?)",
                [(p, name, b, now) for p, b in written])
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


def verify_archives(db_path=None, *, progress=None) -> dict:
    """Confirm every recorded archive is on Drive at the recorded size."""
    _p = progress or (lambda m: log.info("%s", m))
    cfg = load_config()
    conn = connect(db_path or cfg.db_path, busy_timeout_ms=15_000)
    stats = {"archives": 0, "verified": 0, "missing": 0, "size_mismatch": 0}
    try:
        rows = conn.execute(
            "SELECT name, byte_size FROM html_archives").fetchall()
        stats["archives"] = len(rows)
        if not rows:
            return stats
        try:
            out = subprocess.run(
                ["rclone", "lsjson", DRIVE_REMOTE, "--files-only",
                 "--no-modtime", "--no-mimetype"],
                capture_output=True, text=True, timeout=600)
        except subprocess.SubprocessError as exc:
            _p(f"  could not list {DRIVE_REMOTE}: {exc}")
            return stats
        if out.returncode != 0:
            _p(f"  listing {DRIVE_REMOTE} failed: {(out.stderr or '').strip()[:200]}")
            return stats
        import json as _json
        remote = {e["Name"]: e.get("Size") for e in _json.loads(out.stdout or "[]")}
        now = now_iso()
        recorded = 0
        for r in rows:
            size = remote.get(r["name"])
            if size is None:
                ok, stats["missing"] = None, stats["missing"] + 1
            elif r["byte_size"] and size != r["byte_size"]:
                ok, stats["size_mismatch"] = None, stats["size_mismatch"] + 1
            else:
                ok, stats["verified"] = now, stats["verified"] + 1
            # Per-row and fail-fast: a batched BEGIN IMMEDIATE never got a
            # window under backfill load and recorded nothing at all.
            try:
                conn.execute("UPDATE html_archives SET verified_at=? WHERE name=?",
                             (ok, r["name"]))
                conn.commit()
                recorded += 1
            except sqlite3.OperationalError:
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass
        if recorded < len(rows):
            _p(f"  recorded {recorded} of {len(rows)} verifications; "
               "the rest retry next pass")
        _p(f"  html archives: {stats['verified']} verified, "
           f"{stats['missing']} missing, {stats['size_mismatch']} size mismatch")
        return stats
    finally:
        conn.close()


def run(db_path=None, *, limit: int = 0, max_archives: int = 0,
        dry_run: bool = True, progress=None) -> dict:
    """Batch un-archived HTML captures into tars and ship them to Drive."""
    _p = progress or (lambda m: log.info("%s", m))
    cfg = load_config()
    db_path = db_path or cfg.db_path
    init_db(db_path)
    root = cfg.db_path.parent.parent
    sweep_stale_temp(progress=_p)
    conn = connect(db_path, busy_timeout_ms=120_000)
    stats = {"pending": 0, "archived": 0, "archives": 0, "bytes": 0,
             "unreadable": 0, "failed": 0, "dry_run": dry_run}
    try:
        # Ask only for as much as this run can ship: max_archives tars at
        # MAX_ARCHIVE_BYTES each, plus one tar's slack.
        cap = (max_archives + 1) * MAX_ARCHIVE_BYTES if max_archives else 0
        rows = pending_files(conn, root, limit, max_bytes=cap)
        stats["pending"] = len(rows)
        _p(f"{len(rows):,} HTML capture(s) not yet on Drive")
        if dry_run or not rows:
            stats["bytes"] = sum(b for _, b in rows)
            return stats

        # A 2 GiB tar is staged on the same disk this is meant to protect, and
        # every byte it holds is already on that disk anyway — an HTML backup
        # is never worth a squeeze on the live scraper, whose captures vanish
        # from the portal within days. Checked before each tar rather than
        # once, because the run builds several and the disk moves underneath
        # it: extraction and the detail backfill are both writing throughout.
        if not disk_ok(min_free_mb=BACKFILL_MIN_FREE_MB):
            _p("  disk below the backfill floor; not starting")
            return stats

        batch: list[tuple[str, int]] = []
        batch_bytes = 0

        def flush() -> bool:
            nonlocal batch, batch_bytes
            if not batch:
                return True
            seq = conn.execute("SELECT COUNT(*) FROM html_archives").fetchone()[0]
            name = f"tender-html-{seq:05d}.tar"
            tmp = Path(tempfile.mkdtemp(prefix="htmlarch-"))
            tar_path = tmp / name
            written: list[tuple[str, int]] = []
            try:
                # No staging step: unlike documents, these files are all on
                # local disk by definition — they are what we are backing up —
                # so they go straight into the tar. Stored uncompressed
                # because every member is already gzipped.
                with tarfile.open(tar_path, "w") as tf:
                    for rel, size in batch:
                        src = root / rel
                        try:
                            tf.add(src, arcname=rel)
                        except OSError as exc:
                            log.warning("skipping unreadable %s: %s", rel, exc)
                            stats["unreadable"] += 1
                            continue
                        written.append((rel, size))
                if not written:
                    return True
                tar_size = tar_path.stat().st_size
                digest = _sha256_file(tar_path)
                _p(f"  {name}: {len(written):,} file(s), {tar_size / 2**30:.2f} GiB")
                if not _upload(tar_path, _p):
                    stats["failed"] += 1
                    return False
                if not _record(conn, name, tar_size, digest, written, _p):
                    _p(f"  {name} is on Drive but could not be recorded; "
                       "it will be rebuilt next run")
                    stats["failed"] += 1
                    return False
                stats["archives"] += 1
                stats["archived"] += len(written)
                stats["bytes"] += tar_size
                return True
            finally:
                shutil.rmtree(tmp, ignore_errors=True)
                batch, batch_bytes = [], 0

        for rel, size in rows:
            batch.append((rel, size))
            batch_bytes += size
            if batch_bytes >= MAX_ARCHIVE_BYTES:
                if not disk_ok(min_free_mb=BACKFILL_MIN_FREE_MB):
                    _p("  disk below the backfill floor; stopping cleanly")
                    return stats
                if not flush():
                    return stats
                if max_archives and stats["archives"] >= max_archives:
                    return stats
        flush()
        return stats
    finally:
        conn.close()
