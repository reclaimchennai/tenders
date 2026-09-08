"""drive_archive.run — the WAL-pinning bug this module had until 2026-09-03.

No coverage existed for this module before this incident. This file is
deliberately narrow: it does not exercise the real rclone upload or R2 fetch
(those are integration concerns), it exists to pin the one property that
caused a real outage — that a long run does not hold one connection for its
whole duration.
"""

from __future__ import annotations

import sqlite3

import pytest

from tenders import drive_archive as mod
from tenders.db import init_db
from tenders.util import now_iso


def _seed(db, n=3, size=100):
    init_db(db)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO tenders (tender_id, title, source, status,"
                 " first_seen_at, last_updated_at) VALUES"
                 " ('T','t','scraped','detailed',?,?)", (now_iso(), now_iso()))
    for i in range(n):
        conn.execute(
            "INSERT INTO documents (tender_id, filename, section, source,"
            " status, stored_path, byte_size) VALUES"
            " ('T',?,'Award of Contract','scraped','captured',?,?)",
            (f"a{i}.pdf", f"data/docs/T/a{i}.pdf", size))
    conn.commit()
    conn.close()


class _Cfg:
    def __init__(self, db_path):
        self.db_path = db_path


@pytest.fixture()
def env(tmp_path, monkeypatch):
    db = tmp_path / "t.db"
    _seed(db)
    monkeypatch.setattr(mod, "load_config", lambda: _Cfg(db))
    monkeypatch.setattr(mod, "_fetch", lambda root, path: b"x" * 50)
    monkeypatch.setattr(mod, "_upload", lambda tar_path, progress: True)
    monkeypatch.setattr(mod, "TARGET_BYTES", 1)  # force one document per archive
    return db


def test_the_connection_is_reopened_between_archives(env, monkeypatch):
    """The real incident: one connection held for the whole run pinned the WAL
    for 5+ minutes while a newly launched backfill piled on write pressure, and
    wal_checkpoint(TRUNCATE) reported frames written back but unable to
    truncate — three ticks running, WAL past 1.5 GB. Fixed the same way
    value_estimate.py's identical bug was fixed the same day: reopen between
    units of work rather than holding one connection for the duration.
    """
    opened = []
    real_connect = mod.connect

    def counting_connect(path, **kw):
        conn = real_connect(path, **kw)
        opened.append(conn)
        return conn

    monkeypatch.setattr(mod, "connect", counting_connect)
    monkeypatch.setattr(mod, "checkpoint_if_large", lambda *a, **k: False)
    # Pinned rather than inherited from this machine: the archiver stops at
    # the backfill floor, so on a tight disk every test here would silently
    # exercise the early return instead of the path it names. The floor has
    # its own test in test_disk_guards.
    monkeypatch.setattr(mod, "disk_ok", lambda **k: True)

    out = mod.run(env, dry_run=False)

    assert out["archives"] == 3  # TARGET_BYTES=1 forces one doc per archive
    assert len(opened) >= 3, "each archive must not share the run's first connection"
    for conn in opened:
        try:
            conn.execute("SELECT 1")
        except sqlite3.ProgrammingError:
            continue  # already closed — fine, that is what this test wants
        conn.close()


def test_a_dry_run_never_opens_the_object_store(env):
    out = mod.run(env, dry_run=True)
    assert out["dry_run"] is True
    assert out["pending"] == 3
    assert out["archived"] == 0
