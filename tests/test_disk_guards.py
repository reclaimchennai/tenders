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
