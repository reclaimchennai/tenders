"""checkpoint_if_large — the WAL ceiling a backfill enforces on itself.

On 2026-08-29 a full-throttle backfill wrote faster than the nightly
tenders-dbmaint checkpoint could drain, growing the WAL to 13.6 GB against a
2.9 GB database and taking the disk from comfortable to 799 MB free inside an
hour. A backfill that can run for hours unattended cannot rely on a timer that
fires once a day; it has to watch its own WAL.
"""

from __future__ import annotations

import sqlite3

from tenders.db import init_db
from tenders.site_guard import checkpoint_if_large


def _grow_wal(db_path, rows=2000):
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE IF NOT EXISTS pad (id INTEGER PRIMARY KEY, blob TEXT)")
    conn.executemany("INSERT INTO pad (blob) VALUES (?)",
                     [("x" * 4096,) for _ in range(rows)])
    conn.commit()
    return conn


def test_a_small_wal_is_left_alone(tmp_path):
    db = tmp_path / "t.db"
    init_db(db)
    conn = _grow_wal(db, rows=5)
    try:
        assert checkpoint_if_large(db, ceiling_mb=500.0) is False
    finally:
        conn.close()


def test_a_wal_past_the_ceiling_is_truncated(tmp_path):
    db = tmp_path / "t.db"
    init_db(db)
    conn = _grow_wal(db, rows=3000)
    wal = tmp_path / "t.db-wal"
    size_before = wal.stat().st_size
    try:
        assert size_before > 0, "the fixture must actually grow a WAL to test this"
        did = checkpoint_if_large(db, ceiling_mb=size_before / 2**20 / 2)
        assert did is True
    finally:
        conn.close()
    # TRUNCATE can remove the -wal file entirely once the last connection
    # closes, not merely shrink it — both are success.
    after = wal.stat().st_size if wal.exists() else 0
    assert after < size_before


def test_a_missing_wal_is_not_an_error(tmp_path):
    """A database that has never been written has no -wal file yet."""
    db = tmp_path / "fresh.db"
    init_db(db)
    assert checkpoint_if_large(db, ceiling_mb=0.001) in (False, True)


def test_reports_what_it_did(tmp_path):
    db = tmp_path / "t.db"
    init_db(db)
    conn = _grow_wal(db, rows=3000)
    msgs = []
    try:
        checkpoint_if_large(db, ceiling_mb=0.01, progress=msgs.append)
    finally:
        conn.close()
    assert any("checkpoint" in m.lower() for m in msgs), msgs
