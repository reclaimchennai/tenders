"""wal_watch.py — the WAL ceiling that does not depend on which process writes.

checkpoint_if_large itself is already covered thoroughly in
test_site_guard_checkpoint.py. What's specific to this script, and worth its
own test, is the wiring: it must resolve the real configured db path, it must
not blow up when there is no database yet, and it must actually call the
checkpoint with the project's shared ceiling rather than some ad-hoc number.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import wal_watch  # noqa: E402


class _FakeConfig:
    def __init__(self, db_path):
        self.db_path = db_path


def test_main_reports_missing_database_instead_of_crashing(tmp_path, monkeypatch):
    monkeypatch.setattr(wal_watch, "load_config", lambda: _FakeConfig(tmp_path / "nope.db"))
    assert wal_watch.main() == 1


def test_main_checks_the_real_db_path_at_the_shared_ceiling(tmp_path, monkeypatch):
    db = tmp_path / "t.db"
    db.write_bytes(b"")
    monkeypatch.setattr(wal_watch, "load_config", lambda: _FakeConfig(db))

    seen = {}

    def fake_checkpoint(path, *, ceiling_mb, progress=None):
        seen["path"] = path
        seen["ceiling_mb"] = ceiling_mb
        return False

    monkeypatch.setattr(wal_watch, "checkpoint_if_large", fake_checkpoint)
    assert wal_watch.main() == 0
    assert seen["path"] == db
    from tenders.site_guard import WAL_CEILING_MB
    assert seen["ceiling_mb"] == WAL_CEILING_MB


def test_main_is_quiet_and_ok_when_nothing_needed_checkpointing(tmp_path, monkeypatch):
    db = tmp_path / "t.db"
    db.write_bytes(b"")
    monkeypatch.setattr(wal_watch, "load_config", lambda: _FakeConfig(db))
    monkeypatch.setattr(wal_watch, "checkpoint_if_large", lambda *a, **k: False)
    assert wal_watch.main() == 0
