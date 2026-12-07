"""The two guards that keep the disk from stopping live capture.

Both come from 2026-09-05, when the disk reached 5.1 GB free (98% used) and
the live scraper was hours from being unable to write. What it captures — NIT
and work-item documents — is gone from the portal within days of bidding
closing, so it failing is the one failure in this project that destroys
something permanently. Everything else on the box is re-fetchable.
"""

from __future__ import annotations

import time
from pathlib import Path

from tenders import drive_archive
from tenders.site_guard import BACKFILL_MIN_FREE_MB, MIN_FREE_MB, disk_ok


# ---------------------------------------------------------------------------
# The free-space floors
# ---------------------------------------------------------------------------

def test_backfills_stop_far_sooner_than_live_capture():
    """The whole point of having two floors.

    A backfill collects documents the portal will still serve tomorrow, so
    pausing one costs a delay. The live scraper collects documents that vanish
    in days, so it must be the last thing on the box to stop.
    """
    assert BACKFILL_MIN_FREE_MB > MIN_FREE_MB * 20


def test_the_backfill_floor_would_have_caught_the_real_incident(tmp_path, monkeypatch):
    """5.1 GB free is comfortably above the 500 MB live floor, which is why
    nothing fired while the local tree grew to 98.9 GB."""
    import shutil as _shutil

    class _Usage:
        free = int(5.1 * 2**30)   # the real figure when this was found

    monkeypatch.setattr(_shutil, "disk_usage", lambda p: _Usage())
    assert disk_ok(tmp_path) is True, "the live floor tolerates it, as it did"
    assert disk_ok(tmp_path, min_free_mb=BACKFILL_MIN_FREE_MB) is False, \
        "the backfill floor must stop the durable capture well before this"


def test_an_unreadable_filesystem_does_not_block_capture(tmp_path, monkeypatch):
    """Failing to measure free space must never be the reason the archive
    stops collecting — that would turn a monitoring fault into data loss."""
    import shutil as _shutil

    def boom(_p):
        raise OSError("cannot stat")

    monkeypatch.setattr(_shutil, "disk_usage", boom)
    assert disk_ok(tmp_path) is True


# ---------------------------------------------------------------------------
# Stale temp directories
# ---------------------------------------------------------------------------

def test_a_killed_run_s_temp_directory_is_swept(tmp_path, monkeypatch):
    """drive_archive's own `finally` covers every ordinary exit but not
    SIGKILL, and this job has been OOM-killed repeatedly. Nine orphaned
    directories held 20 GB while the disk sat at 5.1 GB free."""
    monkeypatch.setattr(drive_archive.tempfile, "gettempdir", lambda: str(tmp_path))
    stale = tmp_path / "drivearch-old"
    stale.mkdir()
    (stale / "part.tar").write_bytes(b"x" * 4096)
    old = time.time() - 7200
    import os
    os.utime(stale, (old, old))

    freed = drive_archive.sweep_stale_temp(age_s=3600.0)
    assert freed >= 4096
    assert not stale.exists()


def test_a_running_build_is_never_swept(tmp_path, monkeypatch):
    """A directory younger than the age threshold may belong to a build in
    progress; deleting it would destroy the archive being assembled."""
    monkeypatch.setattr(drive_archive.tempfile, "gettempdir", lambda: str(tmp_path))
    fresh = tmp_path / "drivearch-live"
    fresh.mkdir()
    (fresh / "part.tar").write_bytes(b"y" * 4096)

    assert drive_archive.sweep_stale_temp(age_s=3600.0) == 0
    assert fresh.exists(), "an in-progress build must survive the sweep"


def test_unrelated_temp_directories_are_left_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(drive_archive.tempfile, "gettempdir", lambda: str(tmp_path))
    other = tmp_path / "something-else"
    other.mkdir()
    (other / "f").write_bytes(b"z")
    import os
    old = time.time() - 7200
    os.utime(other, (old, old))

    drive_archive.sweep_stale_temp(age_s=3600.0)
    assert other.exists(), "the prefix must scope what this deletes"


# ---------------------------------------------------------------------------
# Producer/consumer balance
# ---------------------------------------------------------------------------

def _mk_db(tmp_path, captured, extracted):
    import sqlite3
    from tenders.db import init_db
    from tenders.util import now_iso
    db = tmp_path / "b.db"
    init_db(db)
    c = sqlite3.connect(db)
    c.execute("INSERT INTO tenders (tender_id,title,source,status,first_seen_at,"
              "last_updated_at) VALUES ('T','t','scraped','detailed',?,?)",
              (now_iso(), now_iso()))
    for i in range(captured):
        c.execute("INSERT INTO documents (id,tender_id,filename,section,source,"
                  "status,stored_path,byte_size) VALUES (?,'T',?,'Stage summary',"
                  "'scraped','captured',?,10)", (i + 1, f"f{i}.pdf", f"data/docs/T/f{i}.pdf"))
        if i < extracted:
            c.execute("INSERT INTO doc_text (document_id,text,method,char_count,"
                      "extracted_at) VALUES (?,'x','pdf_layer',1,?)", (i + 1, now_iso()))
    c.commit()
    c.close()
    return db


def test_collection_stops_when_extraction_falls_behind(tmp_path):
    """The imbalance that caused the 2026-09-05 disk emergency.

    The stage sweep captures at ~37 documents/second against extraction's
    ~3.6. Durable documents no longer go to R2, so extraction is the only
    thing that can release them — every second the sweep ran unchecked added
    work that could not be freed, until the local tree hit 98.9 GB and the
    disk 5.1 GB free. A producer must stop when its consumer is behind.
    """
    from tenders.site_guard import extraction_keeping_up
    db = _mk_db(tmp_path, captured=60, extracted=0)
    assert extraction_keeping_up(db, max_backlog=50) is False


def test_collection_resumes_once_the_backlog_drains(tmp_path):
    from tenders.site_guard import extraction_keeping_up
    db = _mk_db(tmp_path, captured=60, extracted=55)
    assert extraction_keeping_up(db, max_backlog=50) is True


def test_documents_awaiting_a_retry_still_count_as_backlog(tmp_path):
    """'missing' and 'deferred' rows are unfinished work holding local disk,
    not completed extractions — counting them as done would let the producer
    run while the queue it is filling never drains."""
    import sqlite3
    from tenders.site_guard import extraction_backlog
    db = _mk_db(tmp_path, captured=10, extracted=10)
    c = sqlite3.connect(db)
    c.execute("UPDATE doc_text SET method='deferred', char_count=0 WHERE document_id<=6")
    c.commit(); c.close()
    assert extraction_backlog(db) == 6


def test_an_unreadable_database_does_not_block_collection(tmp_path):
    """Failing to measure the backlog must never be the reason the archive
    stops collecting — same principle as the disk check."""
    from tenders.site_guard import extraction_keeping_up
    assert extraction_keeping_up(tmp_path / "nope.db") is True


def test_a_count_mismatch_does_not_rebuild_the_index_on_every_pass(tmp_path, monkeypatch):
    """The 2026-09-06 starvation, as a test.

    tenders_fts full-rebuilds when its row count disagrees with the tenders
    table — a real safety net against a writer that bypasses the watermark.
    But a backfill inserting tenders makes that disagreement permanent, so
    every rebuild_fts call rebuilt all 722,000 rows under a write lock, more
    tenders landed during the rebuild, and the next call rebuilt again.
    Extraction sat inside that step for 42 minutes at a time, and the lock it
    held produced the contention, stale snapshots and WAL growth chased for
    days. The net has to stay; it must not fire on every pass.
    """
    import sqlite3
    import time as _time
    from tenders import index_fts

    db = tmp_path / "f.db"
    from tenders.db import init_db
    from tenders.util import now_iso
    init_db(db)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    for i in range(5):
        conn.execute("INSERT INTO tenders (tender_id,title,source,status,"
                     "first_seen_at,last_updated_at) VALUES (?,?,'scraped',"
                     "'detailed',?,?)", (f"T{i}", f"t{i}", now_iso(), now_iso()))
    conn.commit()
    index_fts._ensure_state_table(conn)
    # A watermark exists and a full rebuild just ran: the counts disagree
    # (nothing is indexed yet) but the net must not fire again immediately.
    index_fts._state_set(conn, index_fts._TENDERS_WATERMARK_KEY, "2000-01-01 00:00:00")
    index_fts._state_set(conn, index_fts._LAST_FULL_KEY, str(_time.time()))

    calls = []
    monkeypatch.setattr(index_fts, "_rebuild_tenders_full",
                        lambda c: calls.append(1) or 0)
    index_fts._sync_tenders_incremental(conn)
    assert calls == [], "a recent full rebuild must suppress the next one"

    # That first pass indexed the rows incrementally, which is the point: new
    # tenders do not need a full rebuild. Create drift the watermark cannot
    # explain — rows missing from the index with no recent last_updated_at —
    # and let the cooldown lapse. The net must still fire.
    conn.execute("DELETE FROM tenders_fts")
    conn.execute("UPDATE tenders SET last_updated_at = '2000-01-01T00:00:00+00:00'")
    conn.commit()
    index_fts._state_set(conn, index_fts._TENDERS_WATERMARK_KEY,
                         "2030-01-01 00:00:00")
    index_fts._state_set(conn, index_fts._LAST_FULL_KEY,
                         str(_time.time() - index_fts.FULL_REBUILD_COOLDOWN_S - 60))
    index_fts._sync_tenders_incremental(conn)
    assert calls == [1], "drift must still be corrected once the cooldown lapses"
    conn.close()


def test_a_backup_is_refused_when_it_would_fill_the_disk(tmp_path, monkeypatch):
    """The 2026-09-06 outage, as a test.

    Three pre-migration copies of a 10.2 GB database were taken within three
    minutes — one per init_db() call that found a pending migration — for
    27.5 GB. The filesystem went from 28 GB free to 2.5 MB, the live scraper
    could no longer write the documents that vanish from the portal within
    days, and the third copy was itself truncated by the ENOSPC it caused. A
    backup that fills the disk protects nothing.
    """
    from tenders import db as dbmod
    import shutil as _shutil

    src = tmp_path / "t.db"
    dbmod.init_db(src, backup=False)
    src.write_bytes(b"x" * 4096)

    class _Usage:
        free = 2048          # less than twice the database size

    monkeypatch.setattr(_shutil, "disk_usage", lambda p: _Usage())
    assert dbmod.backup_db(src, "schema") is None
    assert not list((tmp_path / "backups").glob("*.db")) if (tmp_path / "backups").exists() else True


def test_old_pre_migration_backups_are_pruned(tmp_path):
    """Nothing pruned these before, so copies from every schema change since
    August accumulated to 50 GB beside a 10 GB database."""
    from tenders import db as dbmod

    src = tmp_path / "t.db"
    dbmod.init_db(src, backup=False)
    dest = tmp_path / "backups"
    dest.mkdir(exist_ok=True)
    for stamp in ("20260101T000000", "20260102T000000", "20260103T000000"):
        (dest / f"t-{stamp}-pre-schema.db").write_bytes(b"old")

    dbmod.backup_db(src, "schema")
    kept = sorted(p.name for p in dest.glob("t-*-pre-*.db"))
    assert len(kept) <= dbmod.KEEP_PRE_MIGRATION_BACKUPS + 1, kept
    assert "t-20260101T000000-pre-schema.db" not in kept, "oldest must be pruned"


def test_the_fts_sync_commits_in_chunks_rather_than_one_long_lock(tmp_path, monkeypatch):
    """The contention behind a week of "database is locked" failures.

    _sync_tenders_incremental reindexed every changed tender in a single
    transaction. That was fine when the only writer was the live scraper and
    the set was seconds old, and badly wrong once the detail backfill started
    changing tens of thousands: one pass on 2026-09-07 had 45,086 tenders to
    reindex and held the exclusive write lock for minutes while every other
    writer blocked. It also compounded — a pass killed before its single
    commit advanced nothing, so the next had more to do and held the lock
    longer, and the watermark had not moved in over a day.
    """
    import sqlite3
    from tenders import index_fts
    from tenders.db import init_db
    from tenders.util import now_iso

    db = tmp_path / "f.db"
    init_db(db)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    for i in range(250):
        conn.execute("INSERT INTO tenders (tender_id,title,source,status,"
                     "first_seen_at,last_updated_at) VALUES (?,?,'scraped',"
                     "'detailed',?,?)",
                     (f"T{i:04d}", f"t{i}", now_iso(), f"2026-01-01T00:{i//60:02d}:{i%60:02d}+00:00"))
    conn.commit()
    index_fts._ensure_state_table(conn)
    index_fts._ensure_tenders_tokenizer(conn)
    index_fts._state_set(conn, index_fts._TENDERS_WATERMARK_KEY, "2000-01-01 00:00:00")
    # Counts must agree or the full-rebuild branch takes over.
    conn.execute("INSERT INTO tenders_fts (tender_id) SELECT tender_id FROM tenders")
    conn.commit()

    monkeypatch.setattr(index_fts, "FTS_SYNC_CHUNK", 50)
    commits = []
    real_commit = index_fts.commit
    monkeypatch.setattr(index_fts, "commit",
                        lambda c: (commits.append(1), real_commit(c))[1])

    index_fts._sync_tenders_incremental(conn)
    assert len(commits) >= 5, f"250 rows at chunk 50 must commit repeatedly, got {len(commits)}"

    # And progress is durable: the watermark advanced, so an interrupted pass
    # resumes rather than redoing everything.
    wm = index_fts._state_get(conn, index_fts._TENDERS_WATERMARK_KEY)
    assert wm and wm > "2000-01-01 00:00:00", "each chunk must advance the watermark"
    conn.close()


def test_pruning_old_backups_is_not_gated_behind_having_room_for_a_new_one(tmp_path, monkeypatch):
    """Two guards added the same day deadlocked each other.

    backup_db refuses to copy when free space is under 2x the database, and it
    prunes old snapshots to KEEP_PRE_MIGRATION_BACKUPS — but the refusal
    returned *before* the prune, and the prune ran nowhere else. So once the
    disk got tight the only mechanism that could reclaim space stopped running,
    and the backups it would have removed were the reason space was tight:
    34 GB of snapshots beside 18 GB free, holding the detail backfill under its
    own 20 GB floor with no way out.
    """
    from tenders import db as dbmod

    backups = tmp_path / "data" / "backups"
    backups.mkdir(parents=True)
    live = tmp_path / "data" / "tenders.db"
    live.write_bytes(b"x" * 4096)
    for stamp in ("20260809T053342", "20260821T060804", "20260903T043340",
                  "20260906T143127"):
        p = backups / f"tenders-{stamp}-pre-schema.db"
        p.write_bytes(b"y" * 1024)
        p.with_name(p.name + "-wal").write_bytes(b"")

    # No room for a new copy: exactly the state that used to skip the prune.
    monkeypatch.setattr(dbmod._shutil if hasattr(dbmod, "_shutil") else dbmod,
                        "__name__", "db", raising=False)
    import shutil
    monkeypatch.setattr(shutil, "disk_usage",
                        lambda p: type("U", (), {"free": 1, "total": 2, "used": 1})())

    assert dbmod.backup_db(live, tag="schema") is None, "still refuses the copy"

    left = sorted(p.name for p in backups.glob("tenders-*-pre-*.db"))
    assert len(left) == dbmod.KEEP_PRE_MIGRATION_BACKUPS, \
        f"the prune must run even when the backup is skipped, left {left}"
    assert left == ["tenders-20260903T043340-pre-schema.db",
                    "tenders-20260906T143127-pre-schema.db"], \
        "and it must keep the NEWEST, not whichever the glob happened to yield"
    # A snapshot's -wal is meaningless once the snapshot is gone.
    assert not (backups / "tenders-20260809T053342-pre-schema.db-wal").exists()


def test_the_document_fts_sync_also_commits_in_chunks(tmp_path, monkeypatch):
    """The other half of the same lock problem.

    Chunking only the tenders side left the document side as one
    INSERT..SELECT covering everything newly extracted, inside one
    begin_immediate — and during a backfill that is not small: extraction adds
    3,000 documents every 15 minutes and had 490,537 still queued. The write
    lock stayed held for the whole statement, and the detail backfill was still
    logging "database is locked" against it.
    """
    import sqlite3
    from tenders import index_fts
    from tenders.db import init_db
    from tenders.util import now_iso

    db = tmp_path / "d.db"
    init_db(db)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    conn.execute("INSERT INTO tenders (tender_id,title,source,status,"
                 "first_seen_at,last_updated_at) VALUES ('T','t','scraped',"
                 "'detailed',?,?)", (now_iso(), now_iso()))
    for i in range(1, 181):
        conn.execute("INSERT INTO documents (id,tender_id,filename,section,"
                     "status,source,stored_path,byte_size,downloaded_at,"
                     "first_seen_at) VALUES (?,'T',?,'N','captured','scraped',"
                     "?,10,?,?)", (i, f"f{i}.pdf", f"data/docs/T/f{i}.pdf",
                                   now_iso(), now_iso()))
        conn.execute("INSERT INTO doc_text (document_id,text,method,char_count,"
                     "extracted_at) VALUES (?,?,'pdf_layer',6,?)",
                     (i, f"body{i}", now_iso()))
    conn.commit()
    index_fts._ensure_state_table(conn)
    index_fts._ensure_external_content(conn)
    # Setting the index up can populate it; start from empty so this exercises
    # the incremental path with real work to do.
    conn.execute("DELETE FROM docs_fts")
    conn.commit()

    monkeypatch.setattr(index_fts, "FTS_SYNC_CHUNK", 40)
    commits = []
    real_commit = index_fts.commit
    monkeypatch.setattr(index_fts, "commit",
                        lambda c: (commits.append(1), real_commit(c))[1])

    n = index_fts._sync_docs_incremental(conn)
    assert n == 180, f"every extracted document must be indexed, got {n}"
    assert len(commits) >= 4, \
        f"180 documents at chunk 40 must commit repeatedly, got {len(commits)}"

    # Running it again is a no-op rather than a duplicate: the per-chunk
    # re-check against docs_fts is what makes an interrupted pass resumable.
    commits.clear()
    assert index_fts._sync_docs_incremental(conn) == 180
    assert conn.execute("SELECT count(*) FROM docs_fts").fetchone()[0] == 180
    conn.close()


def test_reindexing_a_tender_does_not_scan_the_whole_index_per_row(tmp_path, monkeypatch):
    """The quadratic statement that made the FTS pass unable to finish at all.

    tenders_fts declares tender_id UNINDEXED, so
    "DELETE FROM tenders_fts WHERE tender_id = ?" cannot use the index and
    SQLite scans every row to find one. At 45,086 changed tenders against a
    721,929-row index that is 45,086 full scans in a single pass: it pinned a
    core at 100% and held the write lock for the entire time, and chunking the
    transaction did not help because the work itself was quadratic.

    Resolving rowids in one scan up front makes each delete an ordinary rowid
    lookup. The property under test is behavioural, not merely performance:
    the index must still end up correct, with no duplicate left behind.
    """
    import sqlite3
    from tenders import index_fts
    from tenders.db import init_db
    from tenders.util import now_iso

    db = tmp_path / "q.db"
    init_db(db)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    index_fts._ensure_state_table(conn)
    index_fts._ensure_tenders_tokenizer(conn)
    for i in range(40):
        conn.execute("INSERT INTO tenders (tender_id,title,source,status,"
                     "first_seen_at,last_updated_at) VALUES (?,?,'scraped',"
                     "'detailed',?,?)",
                     (f"T{i:03d}", f"drainage work {i}", now_iso(),
                      f"2026-02-01T00:00:{i % 60:02d}+00:00"))
    conn.commit()
    conn.execute(f"INSERT INTO tenders_fts ({index_fts._TENDER_FTS_COLUMNS})"
                 f" SELECT {index_fts._TENDER_FTS_COLUMNS} FROM tenders")
    conn.commit()

    ids = [f"T{i:03d}" for i in range(40)]
    rowids = index_fts._tender_fts_rowids(conn, ids)
    assert len(rowids) == 40, "every indexed tender must resolve to a rowid"

    # Re-syncing must replace, not duplicate.
    index_fts._state_set(conn, index_fts._TENDERS_WATERMARK_KEY,
                         "2026-01-01 00:00:00")
    index_fts._sync_tenders_incremental(conn)
    assert conn.execute("SELECT count(*) FROM tenders_fts").fetchone()[0] == 40
    hits = conn.execute("SELECT count(*) FROM tenders_fts"
                        " WHERE tenders_fts MATCH 'drainage'").fetchone()[0]
    assert hits == 40, f"all rows must still be searchable, got {hits}"

    # With no usable shadow table the deletes must still be correct, just slow.
    index_fts._state_set(conn, index_fts._TENDERS_WATERMARK_KEY,
                         "2026-01-01 00:00:00")
    monkeypatch.setattr(index_fts, "_tender_fts_rowids", lambda c, t: {})
    index_fts._sync_tenders_incremental(conn)
    assert conn.execute("SELECT count(*) FROM tenders_fts").fetchone()[0] == 40, \
        "the fallback path must not duplicate rows either"
    conn.close()


def test_refetching_a_released_document_actually_restores_it(tmp_path, monkeypatch):
    """The bug that made every recovery path silently ineffective.

    store_document short-circuits on "unchanged" when the fetched bytes hash to
    what the row already records. That is right while the archive still holds
    the file, and wrong once retention has released it: the local file and the
    R2 object are both gone and the row serves a 410, but a re-fetch returns
    byte-identical content, so the function declared it unchanged, wrote
    nothing, and threw away the bytes it had just downloaded.

    On 2026-09-07 a re-probe of 1,399 tenders whose award documents exist in
    neither R2, Drive nor local disk reported every one of them recovered and
    restored none — the count of unrecoverable documents did not move by one.
    """
    import sqlite3
    from tenders import download_docs
    from tenders.config import Config
    from tenders.db import init_db
    from tenders.util import now_iso

    root = tmp_path
    (root / "data" / "docs").mkdir(parents=True)
    db = root / "data" / "t.db"
    init_db(db)
    cfg = Config(raw={"site": {}, "scrape": {}, "forward": {}, "ocr": {}, "web": {},
                      "paths": {"db": str(db), "docs": str(root / "data" / "docs"),
                                "html": str(root / "html"), "captcha": str(root / "cap")}})
    content = b"%PDF-1.4 award"
    import hashlib
    sha = hashlib.sha256(content).hexdigest()

    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    conn.execute("INSERT INTO tenders (tender_id,title,source,status,first_seen_at,"
                 "last_updated_at) VALUES ('T','t','scraped','detailed',?,?)",
                 (now_iso(), now_iso()))
    # A released document: retention deleted both copies and set discarded_at,
    # but sha256 still records what the bytes were.
    conn.execute("INSERT INTO documents (id,tender_id,filename,section,status,"
                 "source,stored_path,sha256,byte_size,downloaded_at,first_seen_at,"
                 "discarded_at) VALUES (1,'T','AOC.pdf','Award of Contract',"
                 "'captured','scraped','data/docs/T/aoc/AOC.pdf',?,?,?,?,?)",
                 (sha, len(content), now_iso(), now_iso(), now_iso()))
    conn.commit()

    target = root / "data" / "docs" / "T" / "aoc" / "AOC.pdf"
    assert not target.exists(), "the released document has no local file"

    download_docs.store_document(conn, cfg, 1, target, content, "application/pdf")
    conn.commit()

    assert target.exists(), "the re-fetched bytes must actually be written"
    assert target.read_bytes() == content
    row = conn.execute("SELECT discarded_at, stored_path, byte_size FROM documents"
                       " WHERE id=1").fetchone()
    assert row["discarded_at"] is None, \
        "a document whose bytes we hold again must stop serving a 410"
    assert row["byte_size"] == len(content)

    # And the ordinary case is untouched: a held document whose bytes match is
    # still skipped, or every recheck would rewrite the whole archive.
    target.unlink()
    assert download_docs.store_document(
        conn, cfg, 1, target, content, "application/pdf") == "unchanged"
    assert not target.exists(), "a held document must not be rewritten on recheck"
    conn.close()


def test_one_migration_noticed_by_several_processes_takes_one_backup(tmp_path, monkeypatch):
    """The 2026-09-02 outage's actual shape, which the disk guard misses.

    A schema change is one logical event, but every process that calls
    init_db notices it independently. On 2026-09-07 the detail backfill and
    the archiver each found the same migration pending and each took a full
    10.81 GB copy, 50 seconds apart, byte for byte the same database — 21.6 GB
    for one migration. That took free space from 28 GB to 14 GB and stopped
    the award recovery on its disk floor.

    The existing free-space guard cannot catch this: at 28 GB free with an
    11 GB database there is ample room for the first copy, and for the second.
    What makes the second redundant is not space but time — a snapshot from
    moments ago is a snapshot of the same state.
    """
    import time
    from tenders import db as dbmod

    backups = tmp_path / "data" / "backups"
    backups.mkdir(parents=True)
    live = tmp_path / "data" / "tenders.db"
    import sqlite3
    sqlite3.connect(live).close()

    import shutil
    monkeypatch.setattr(shutil, "disk_usage",
                        lambda p: type("U", (), {"free": 10**12, "total": 10**12,
                                                 "used": 0})())

    first = dbmod.backup_db(live, tag="schema")
    assert first is not None and first.exists(), "the first migration is backed up"

    second = dbmod.backup_db(live, tag="schema")
    assert second is None, "a second process must not duplicate the snapshot"
    assert len(list(backups.glob("*-pre-*.db"))) == 1

    # Once the cooldown has passed a genuinely later migration is backed up
    # again — this suppresses duplicates, it does not disable the mechanism.
    old = time.time() - (dbmod.BACKUP_COOLDOWN_S + 60)
    import os
    os.utime(first, (old, old))
    third = dbmod.backup_db(live, tag="schema")
    assert third is not None, "a later migration must still be protected"


def test_the_award_sweep_stops_at_the_disk_floor(tmp_path, monkeypatch):
    """The one download loop on this box that had no floor.

    The stage sweep honours BACKFILL_MIN_FREE_MB; the award sweep did not, and
    it needs the floor more sharply. An award document is excluded from the R2
    sync by design — durable sections live on Drive, not R2 — so reclaim can
    never free its local copy. Only retention can, and retention is run by
    hand. Every award document this fetches is disk that does not come back on
    its own.

    Overnight on 2026-09-08 data/docs grew 94 -> 99 GB with the detail backfill
    correctly paused at its floor, because this loop had no floor to pause at.
    Free space went 20 GB -> 14 GB.
    """
    from tenders import enrich_awards

    probed = []
    monkeypatch.setattr(enrich_awards, "probe_tender",
                        lambda *a, **k: probed.append(a[3]) or {"award": True})
    monkeypatch.setattr(enrich_awards, "candidates",
                        lambda conn, limit: [{"tender_id": f"T{i}",
                                              "sp_token": "tok"} for i in range(5)])
    monkeypatch.setattr(enrich_awards, "HttpClient",
                        lambda cfg, **kw: type("C", (), {"request_count": 0,
                                                         "close": lambda self: None})())

    from tenders.config import Config
    db = tmp_path / "a.db"
    cfg = Config(raw={"site": {}, "scrape": {}, "forward": {}, "ocr": {}, "web": {},
                      "paths": {"db": str(db), "docs": str(tmp_path / "docs"),
                                "html": str(tmp_path / "html"),
                                "captcha": str(tmp_path / "cap")}})
    monkeypatch.setattr(enrich_awards, "load_config", lambda *a, **k: cfg)
    import tenders.site_guard as sg
    monkeypatch.setattr(sg, "disk_ok", lambda **k: False)

    stats = enrich_awards.run_enrich(db, limit=5, progress=lambda m: None)
    assert probed == [], f"nothing may be fetched below the floor, got {probed}"
    assert stats["probed"] == 0 and stats["awards"] == 0


def test_orphaned_ocr_temp_files_are_swept(tmp_path, monkeypatch):
    """2.5 GB of leaked PPMs on a disk that was down to 13 GB.

    pytesseract stages each page as its own temp PPM before shelling out, and
    takes that path from tempfile's default — the system temp dir, not the
    TemporaryDirectory the caller set up. A worker killed mid-call, or the OCR
    budget firing, orphans it. At 200 dpi an A0 tender drawing is a 178 MB
    PPM; 19 had accumulated by 2026-09-08, about one an hour.

    The source is fixed by pointing tempfile at the caller's own directory, but
    a SIGKILLed worker can still leave one behind, so the loop that creates
    them also sweeps them.
    """
    import importlib.util
    import os
    import time

    spec = importlib.util.spec_from_file_location(
        "extract_loop", "scripts/extract_loop.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))

    old = tmp_path / "tess_abcd_input.PPM"
    old.write_bytes(b"x" * 4096)
    stale = time.time() - 7200
    os.utime(old, (stale, stale))
    olddir = tmp_path / "tender-ocr-xyz"
    olddir.mkdir()
    (olddir / "page.ppm").write_bytes(b"y" * 2048)
    os.utime(olddir, (stale, stale))

    # In-flight work must survive: a slice running right now owns these.
    fresh = tmp_path / "tess_efgh_input.PPM"
    fresh.write_bytes(b"z" * 1024)
    unrelated = tmp_path / "something-else.txt"
    unrelated.write_bytes(b"keep")

    freed = mod.sweep_ocr_temp()
    assert freed >= 4096 + 2048
    assert not old.exists() and not olddir.exists()
    assert fresh.exists(), "a file younger than the age cutoff is still in use"
    assert unrelated.exists(), "only OCR leftovers may be removed"


def test_an_oversized_page_is_downscaled_rather_than_left_to_kill_the_worker():
    """The poison document that took the disk from 19 GB to 1.7 GB.

    A tender drawing at 200 dpi is routinely A0/A1. On 2026-09-08 one page
    rendered to 92,607,408 pixels — about 278 MB decoded as RGB — and two
    workers reached it at once, firing the unit's 3 GB MemoryMax.

    The kill itself was survivable; the box had absorbed roughly one an hour
    for a day. What made it an outage is that the killed process leaves its
    page renders behind and the restart picks the same document: twelve kills
    in an hour, ~530 MB orphaned each time.

    Downscaled rather than skipped, because the pages that trip this are site
    plans and schedules — the drawings a reader most wants searched.
    """
    from PIL import Image
    from tenders.extract_text import OCR_MAX_PIXELS, _fit_for_ocr

    huge = Image.new("RGB", (10760, 8608))  # the page actually observed
    assert huge.size[0] * huge.size[1] > OCR_MAX_PIXELS
    out = _fit_for_ocr(huge, "drawing.pdf")
    assert out.size[0] * out.size[1] <= OCR_MAX_PIXELS
    assert out.size[0] > 0 and out.size[1] > 0
    # Aspect ratio preserved, or the OCR reads distorted glyphs.
    assert abs((out.size[0] / out.size[1]) - (10760 / 8608)) < 0.01

    ordinary = Image.new("RGB", (1700, 2200))
    assert _fit_for_ocr(ordinary, "notice.pdf") is ordinary, \
        "an ordinary page must not be touched, let alone resampled"


def test_the_extraction_loop_sweeps_leftovers_at_startup(tmp_path, monkeypatch):
    """A crash loop must not be able to fill the disk, whatever causes it.

    The per-slice sweep cannot help here: its one-hour grace is longer than
    the whole OOM-restart cycle, and a process killed before it finishes a
    slice never reaches the sweep at all. At startup nothing under these
    prefixes can belong to this process, so age zero is the correct grace.
    """
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "extract_loop", "scripts/extract_loop.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))

    orphan = tmp_path / "tender-ocr-fromdeadrun"
    orphan.mkdir()
    (orphan / "page.ppm").write_bytes(b"x" * 8192)

    freed = mod.sweep_ocr_temp(age_s=0.0)
    assert freed >= 8192 and not orphan.exists(), \
        "a fresh orphan must go: at startup there is no in-flight work to spare"


def test_the_integrity_pass_never_audits_a_released_document(tmp_path, monkeypatch):
    """It was deleting the extracted text that retention exists to preserve.

    A released document's local file is gone on purpose: retention removed it
    once the text was extracted and a verified Drive copy existed. The
    integrity pass reads that as a missing file, and its repair path clears the
    hash, flips the row to lost/pending, and deletes doc_text — destroying the
    only thing the release kept.

    987 documents released on 2026-09-03 had already lost their text this way
    (781 'lost', 206 'pending'), and the ones recovered from Drive on
    2026-09-07 lost theirs again within hours. The repair and the corruption
    were racing, which is why the standing CRITICAL count went back up after
    being driven to zero.
    """
    import sqlite3
    from tenders import integrity
    from tenders.config import Config
    from tenders.db import init_db
    from tenders.util import now_iso

    db = tmp_path / "i.db"
    init_db(db)
    cfg = Config(raw={"site": {}, "scrape": {}, "forward": {}, "ocr": {}, "web": {},
                      "paths": {"db": str(db), "docs": str(tmp_path / "docs"),
                                "html": str(tmp_path / "html"),
                                "captcha": str(tmp_path / "cap")}})
    monkeypatch.setattr(integrity, "load_config", lambda *a, **k: cfg)

    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO tenders (tender_id,title,source,status,"
                 "first_seen_at,last_updated_at) VALUES ('T','t','scraped',"
                 "'detailed',?,?)", (now_iso(), now_iso()))
    # Released: text extracted, Drive copy verified, local bytes let go.
    conn.execute("INSERT INTO documents (id,tender_id,filename,section,status,"
                 "source,stored_path,sha256,byte_size,downloaded_at,"
                 "first_seen_at,discarded_at,drive_archive) VALUES "
                 "(1,'T','AOC.pdf','Award of Contract','captured','scraped',"
                 "'data/docs/T/aoc/AOC.pdf','abc',10,?,?,?,'t-00001.tar')",
                 (now_iso(), now_iso(), now_iso()))
    conn.execute("INSERT INTO doc_text (document_id,text,method,char_count,"
                 "extracted_at) VALUES (1,'the award text','pdf_layer',14,?)",
                 (now_iso(),))
    conn.commit()
    conn.close()

    integrity.run_verify(db, repair=True, progress=lambda m: None)

    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    doc = conn.execute("SELECT status, sha256, discarded_at FROM documents"
                       " WHERE id=1").fetchone()
    txt = conn.execute("SELECT char_count FROM doc_text"
                       " WHERE document_id=1").fetchone()
    assert txt is not None and txt["char_count"] == 14, \
        "the extracted text is the whole point of the release; it must survive"
    assert doc["status"] == "captured", "a released document is not a failed capture"
    assert doc["sha256"] == "abc", "its recorded hash must not be cleared"
    conn.close()


def test_a_failed_capture_attempt_still_records_its_backoff(tmp_path, monkeypatch):
    """A livelock: the backoff needs the lock that the backoff exists to relieve.

    next_capture_at is what stops a tender being picked again immediately. When
    the write recording it failed with "database is locked", the tender stayed
    due, the next tick retried it, and that write failed too — so the backoff
    could never be applied, under exactly the contention it was meant to ease.

    On 2026-09-08, 36 of 99 lock failures in half an hour were two tenders in
    this loop, one at capture_attempts=15 with no download_url on any of its
    documents: a tender that can never complete, retried as fast as the loop
    came round and spending a portal request each time.
    """
    import sqlite3
    from tenders import capture_retry
    from tenders.db import init_db
    from tenders.util import now_iso

    db = tmp_path / "c.db"
    init_db(db)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    conn.execute("INSERT INTO tenders (tender_id,title,source,status,"
                 "first_seen_at,last_updated_at,capture_attempts) VALUES "
                 "('T','t','scraped','detailed',?,?,3)", (now_iso(), now_iso()))
    conn.execute("INSERT INTO documents (id,tender_id,filename,section,status,"
                 "source,first_seen_at) VALUES (1,'T','n.pdf','N','lost',"
                 "'scraped',?)", (now_iso(),))
    conn.commit()

    calls = {"n": 0}

    class Flaky:
        """Fails the first two UPDATEs, as a competing writer would."""

        def __init__(self, inner):
            self._inner = inner

        def execute(self, sql, *args):
            if sql.startswith("UPDATE tenders SET capture_attempts"):
                calls["n"] += 1
                if calls["n"] <= 2:
                    raise sqlite3.OperationalError("database is locked")
            return self._inner.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self._inner, name)

    monkeypatch.setattr(capture_retry, "_is_complete", lambda c, t: False)
    import time as _t
    monkeypatch.setattr(_t, "sleep", lambda s: None)

    row = conn.execute("SELECT capture_attempts FROM tenders"
                       " WHERE tender_id='T'").fetchone()
    assert capture_retry._record_attempt(Flaky(conn), row, "T") is True
    assert calls["n"] == 3, "it must retry rather than drop the backoff"

    got = conn.execute("SELECT capture_attempts, next_capture_at FROM tenders"
                       " WHERE tender_id='T'").fetchone()
    assert got["capture_attempts"] == 4, "the attempt must be counted"
    assert got["next_capture_at"] is not None, \
        "without this the tender is due again immediately and the loop re-forms"
    conn.close()


def test_a_reclaimed_document_is_not_treated_as_a_corrupt_one(tmp_path, monkeypatch):
    """The integrity pass was stripping healthy documents at scale.

    This audit answers "is the file we hold intact". A document reclaimed to
    R2 is one we deliberately no longer hold: objstore.reclaim removes the
    local copy only after verifying the bucket has the same bytes, and the web
    layer serves it from there. Reading that absence as corruption made the
    pass destructive — it clears sha256, flips the row to lost/pending and
    deletes doc_text, so the document is stripped of its text and requeued for
    capture, re-fetched, re-extracted, reclaimed, and stripped again.

    One bounded run of 4,000 on 2026-09-08 returned 4,000 invalid and 4,000
    requeued, every one a healthy reclaimed document. 7,463 were found in that
    state and restored.

    A document whose bytes are genuinely gone everywhere is a real problem,
    but it belongs to archive_health, which can see R2 and Drive — not to this
    pass, which would "repair" it by deleting the evidence.
    """
    import sqlite3
    from tenders import integrity
    from tenders.config import Config
    from tenders.db import init_db
    from tenders.util import now_iso

    db = tmp_path / "r.db"
    init_db(db)
    cfg = Config(raw={"site": {}, "scrape": {}, "forward": {}, "ocr": {}, "web": {},
                      "paths": {"db": str(db), "docs": str(tmp_path / "docs"),
                                "html": str(tmp_path / "html"),
                                "captcha": str(tmp_path / "cap")}})
    monkeypatch.setattr(integrity, "load_config", lambda *a, **k: cfg)

    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO tenders (tender_id,title,source,status,"
                 "first_seen_at,last_updated_at) VALUES ('T','t','scraped',"
                 "'detailed',?,?)", (now_iso(), now_iso()))
    # Reclaimed to R2: still held by the archive, just not on this disk.
    # discarded_at is NULL — this is tiering, not release.
    conn.execute("INSERT INTO documents (id,tender_id,filename,section,status,"
                 "source,stored_path,sha256,byte_size,downloaded_at,"
                 "first_seen_at) VALUES (1,'T','Tendernotice_1.pdf','NIT',"
                 "'captured','scraped','data/docs/T/n.pdf','abc',10,?,?)",
                 (now_iso(), now_iso()))
    conn.execute("INSERT INTO doc_text (document_id,text,method,char_count,"
                 "extracted_at) VALUES (1,'notice text','pdf_layer',11,?)",
                 (now_iso(),))
    conn.commit()
    conn.close()

    res = integrity.run_verify(db, repair=True, progress=lambda m: None)
    assert res["invalid"] == 0 and res["requeued"] == 0, \
        "an absent local file is tiered storage, not corruption"
    assert res["skipped_remote"] == 1

    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    doc = conn.execute("SELECT status, sha256 FROM documents WHERE id=1").fetchone()
    txt = conn.execute("SELECT char_count FROM doc_text WHERE document_id=1").fetchone()
    assert doc["status"] == "captured" and doc["sha256"] == "abc"
    assert txt is not None and txt["char_count"] == 11
    conn.close()


def test_the_drive_archiver_stops_at_the_disk_floor(tmp_path, monkeypatch):
    """The third module found without a floor, and the most expensive.

    Each archive stages up to 2 GiB of documents fetched back from R2 and then
    writes a tar beside them — roughly 4 GiB transient — and the unit runs with
    --max-archives 12. On 2026-09-08 it took free space from 13.2 GB to 7.7 GB
    in about two minutes, with 5.7 GB sitting in one staging directory, while
    every other backfill on the box was correctly paused at its own floor.

    A cold-copy job is never worth denying the live scraper room: what the
    scraper captures vanishes from the portal within days and cannot be
    re-fetched, while these documents are already held and merely being
    copied.
    """
    from tenders import drive_archive
    from tenders.config import Config
    from tenders.db import init_db

    db = tmp_path / "d.db"
    init_db(db)
    cfg = Config(raw={"site": {}, "scrape": {}, "forward": {}, "ocr": {}, "web": {},
                      "paths": {"db": str(db), "docs": str(tmp_path / "docs"),
                                "html": str(tmp_path / "html"),
                                "captcha": str(tmp_path / "cap")}})
    monkeypatch.setattr(drive_archive, "load_config", lambda *a, **k: cfg)
    monkeypatch.setattr(drive_archive, "sweep_stale_temp", lambda **k: 0)
    monkeypatch.setattr(drive_archive, "_pending",
                        lambda conn, limit=0: [{"id": 1, "byte_size": 10,
                                                "stored_path": "data/docs/a.pdf"}])
    uploaded = []
    monkeypatch.setattr(drive_archive, "_upload",
                        lambda *a, **k: uploaded.append(1) or True)
    monkeypatch.setattr(drive_archive, "disk_ok", lambda **k: False)

    stats = drive_archive.run(db, dry_run=False, progress=lambda m: None)
    assert stats["archives"] == 0 and not uploaded, \
        "nothing may be staged or shipped below the floor"


def test_a_kill_rate_alone_is_not_a_crash_loop(tmp_path, monkeypatch):
    """The alarm has to distinguish "stuck" from "having a hard time".

    What made 2026-09-08 an outage was the same document being picked after
    every restart: nothing advanced between kills, and each restart leaked its
    page renders until the disk was full. By 2026-09-10 the extraction queue
    had worked down to its tail — the documents left being the ones that had
    repeatedly deferred, huge scanned drawings — and eight kills in an hour
    came alongside 4,158 documents successfully extracted in that same hour.

    Paging on the kill rate alone would have raised a CRITICAL on a pipeline
    that was 86% done and working fine, which is how an alarm stops being
    believed.
    """
    import sqlite3
    from tenders.db import init_db
    from tenders.util import now_iso
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "archive_health", "scripts/archive_health.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    db = tmp_path / "h.db"
    init_db(db)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    conn.execute("INSERT INTO tenders (tender_id,title,source,status,"
                 "first_seen_at,last_updated_at) VALUES ('T','t','scraped',"
                 "'detailed',?,?)", (now_iso(), now_iso()))
    conn.execute("INSERT INTO documents (id,tender_id,filename,section,status,"
                 "source,first_seen_at) VALUES (1,'T','a.pdf','N','captured',"
                 "'scraped',?)", (now_iso(),))
    conn.commit()

    # Nothing extracted in the last hour: genuinely stuck.
    assert mod._progress_in_last_hour(conn, "tenders-extract") is False

    conn.execute("INSERT INTO doc_text (document_id,text,method,char_count,"
                 "extracted_at) VALUES (1,'x','pdf_layer',1,?)", (now_iso(),))
    conn.commit()
    assert mod._progress_in_last_hour(conn, "tenders-extract") is True, \
        "rows landing in doc_text mean the queue tail is heavy, not stuck"

    # A unit with no progress signal must not be assumed stuck — a false
    # CRITICAL costs more than a missed one for an alarm meant to be believed.
    assert mod._progress_in_last_hour(conn, "tenders-scraper") is True
    conn.close()


def test_the_retry_pass_is_bounded_so_it_can_finish(monkeypatch):
    """Four days of retrying 218,000 documents and recording almost none.

    The retry backlog is documents recorded 'missing' from the 2026-09-03
    races. Queueing all of them put the process past its 3G MemoryMax about
    70 seconds in, before the loop had committed more than a handful; systemd
    restarted it, the cycle counter reset to zero, four quick small cycles
    followed, and the fifth queued all 218,000 again.

    The backlog read 218,799 / 218,781 / 218,793 / 218,790 across successive
    attempts — motion without progress. The work was never impossible: a
    20-document sample found all 20 present in both R2 and a Drive tar. The
    pass simply never got far enough to record anything.
    """
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "extract_loop", "scripts/extract_loop.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    assert 0 < mod.RETRY_LIMIT <= 20_000, \
        "a retry pass must be small enough that one slice finishes it"

    # The call site must actually pass the bound: a retry cycle is limited, an
    # ordinary cycle is not, because its queue is only what the scraper has
    # just brought in.
    src = open("scripts/extract_loop.py").read()
    assert "limit=RETRY_LIMIT if retry else 0" in src, \
        "the retry bound must reach run_extract, or the pass is unbounded again"

    # And run_extract must honour a limit at all.
    import inspect
    from tenders.extract_text import run_extract
    assert "limit" in inspect.signature(run_extract).parameters


def test_the_backlog_guard_does_not_recount_while_headroom_lasts(monkeypatch):
    """The count costs ~90 s cold and the stage sweep asks after every tender.
    Far below the ceiling one reading is reused; near it, every call counts."""
    from tenders import site_guard
    calls = []
    monkeypatch.setattr(site_guard, "_backlog_seen", {})
    monkeypatch.setattr(site_guard, "extraction_backlog", lambda p: calls.append(p) or 58)
    for _ in range(100):
        assert site_guard.extraction_keeping_up("far.db", max_backlog=50_000)
    assert len(calls) == 1
    monkeypatch.setattr(site_guard, "extraction_backlog", lambda p: calls.append(p) or 50_000)
    site_guard._backlog_seen.clear()
    for _ in range(3):
        site_guard.extraction_keeping_up("near.db", max_backlog=50_000)
    assert len(calls) == 4


def test_one_stale_document_entry_does_not_rebuild_the_whole_index(tmp_path, monkeypatch):
    """2026-11-13: one stale docs_fts entry set off a full rebuild at 08:22,
    which held the write lock while every other writer failed and the WAL
    passed 4 GB. A handful are tolerated; a real share still rebuilds."""
    import sqlite3
    from tenders import index_fts
    from tenders.db import init_db

    db = tmp_path / "d.db"
    init_db(db)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO tenders (tender_id,title,source,status,first_seen_at,last_updated_at)"
                 " VALUES ('T','t','scraped','detailed','x','x')")
    for i in (1, 2):
        conn.execute("INSERT INTO documents (id,tender_id,filename,status) VALUES (?, 'T', ?, 'captured')",
                     (i, f"d{i}.pdf"))
        conn.execute("INSERT INTO doc_text (document_id,text,method,char_count) VALUES (?,?, 'pdf_layer', 5)",
                     (i, "hello"))
    conn.commit()
    index_fts.ensure_fts(conn) if hasattr(index_fts, "ensure_fts") else None
    conn.execute(index_fts._SOURCE_VIEW_SQL) if not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name=?", (index_fts._SOURCE_VIEW,)).fetchone() else None
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='docs_fts'").fetchone():
        conn.execute(index_fts._DOCS_FTS_SQL)
    conn.execute("INSERT INTO docs_fts(docs_fts) VALUES('rebuild')")
    # An index entry with no source row: the kind the rebuild was meant to clear.
    conn.execute("INSERT INTO docs_fts(rowid, document_id, tender_id, filename, text)"
                 " VALUES (99, 99, 'T', 'gone.pdf', 'ghost')")
    conn.commit()
    calls = []
    monkeypatch.setattr(index_fts, "_rebuild_docs_full", lambda c: calls.append(1) or 0)
    index_fts._sync_docs_incremental(conn)
    assert calls == []
    monkeypatch.setattr(index_fts, "STALE_REBUILD_MIN", 1)
    index_fts._sync_docs_incremental(conn)
    assert calls == [1]
    conn.close()
