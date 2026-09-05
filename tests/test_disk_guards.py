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
