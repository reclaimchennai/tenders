"""Getting the raw detail pages off this machine.

data/html holds the page every parsed tender field was read from — 445,029
files, 8.8 GiB — and had no off-site copy at all. It was excluded from the
file-level Drive backup because Drive rate-limits per API call, not per byte,
and syncing a tree of that shape ran past the backup's 4h timeout, which meant
nothing at all reached off-site backup. Tar-batching is the fix.

The property these tests defend is the one that matters for a backup: a file
is recorded as archived only when its bytes are known to be on Drive.
"""

from __future__ import annotations

import sqlite3
import tarfile

import pytest

from tenders import html_archive
from tenders.db import connect, init_db


@pytest.fixture()
def tree(tmp_path, monkeypatch):
    from tenders.config import Config

    root = tmp_path
    html = root / "data" / "html"
    for tid in ("2016_CoC_1_1", "2024_MAWS_2_1"):
        (html / tid).mkdir(parents=True)
        # A tender accumulates a capture per re-fetch; each is its own evidence.
        for stamp in ("20260101T000000+0000", "20260202T000000+0000"):
            (html / tid / f"{stamp}.html.gz").write_bytes(b"\x1f\x8b" + tid.encode())
    db = root / "data" / "t.db"
    init_db(db)
    cfg = Config(raw={"site": {}, "scrape": {}, "forward": {}, "ocr": {}, "web": {},
                      "paths": {"db": str(db), "docs": str(root / "data" / "docs"),
                                "html": str(html), "captcha": str(root / "cap")}})
    monkeypatch.setattr("tenders.config.load_config", lambda *a, **k: cfg)
    monkeypatch.setattr(html_archive, "load_config", lambda *a, **k: cfg)
    # Pinned, not inherited from whatever this machine happens to have free:
    # the archiver stops at the backfill floor, so on a tight disk every test
    # here would silently exercise the early return instead of the path it
    # names. The floor itself is covered by its own test below.
    monkeypatch.setattr(html_archive, "disk_ok", lambda **k: True)
    return {"root": root, "db": db}


def test_every_capture_on_disk_is_pending_until_archived(tree):
    conn = connect(tree["db"])
    rows = html_archive.pending_files(conn, tree["root"])
    assert len(rows) == 4, "two tenders x two captures each"
    assert all(p.startswith("data/html/") for p, _ in rows)
    conn.close()


def test_dry_run_is_the_default_and_uploads_nothing(tree, monkeypatch):
    called = []
    monkeypatch.setattr(html_archive, "_upload",
                        lambda *a, **k: called.append(1) or True)
    stats = html_archive.run(tree["db"])
    assert stats["dry_run"] is True and stats["pending"] == 4
    assert stats["archives"] == 0 and not called


def test_a_failed_upload_records_nothing_as_archived(tree, monkeypatch):
    """The property that makes this a backup rather than a claim of one."""
    monkeypatch.setattr(html_archive, "_upload", lambda *a, **k: False)
    stats = html_archive.run(tree["db"], dry_run=False)
    assert stats["archived"] == 0 and stats["failed"] == 1
    conn = connect(tree["db"], read_only=True)
    assert conn.execute("SELECT count(*) FROM html_archived").fetchone()[0] == 0
    assert conn.execute("SELECT count(*) FROM html_archives").fetchone()[0] == 0
    conn.close()


def test_a_successful_run_records_each_file_and_is_resumable(tree, monkeypatch):
    uploaded = {}

    def fake_upload(tar_path, progress):
        # Keep the tar so the test can assert on what was actually shipped.
        uploaded["members"] = sorted(
            m.name for m in tarfile.open(tar_path).getmembers() if m.isfile())
        return True

    monkeypatch.setattr(html_archive, "_upload", fake_upload)
    stats = html_archive.run(tree["db"], dry_run=False)
    assert stats["archived"] == 4 and stats["archives"] == 1
    assert len(uploaded["members"]) == 4
    assert all(m.startswith("data/html/") for m in uploaded["members"]), \
        "members must carry their project-relative path so a restore lands right"

    # Resumable: a second run has nothing left to do and ships no second tar.
    again = html_archive.run(tree["db"], dry_run=False)
    assert again["pending"] == 0 and again["archives"] == 0

    # A newly captured page is picked up without re-shipping the old ones.
    (tree["root"] / "data" / "html" / "2016_CoC_1_1" /
     "20260303T000000+0000.html.gz").write_bytes(b"\x1f\x8bnew")
    third = html_archive.run(tree["db"], dry_run=False)
    assert third["pending"] == 1 and third["archived"] == 1


def test_recording_survives_a_busy_database(tree, monkeypatch):
    """The write that must not be lost: the tar is already on Drive.

    Losing it leaves an orphan archive up there and its files still pending,
    so the work and the storage are paid for twice. drive_archive learned this
    on 2026-09-03 by dying here after uploading 2 GiB.
    """
    monkeypatch.setattr(html_archive, "_upload", lambda *a, **k: True)
    conn = connect(tree["db"], busy_timeout_ms=100)
    calls = {"n": 0}

    class Flaky:
        """Fails the first BEGIN IMMEDIATE, as a competing writer would."""

        def __init__(self, inner):
            self._inner = inner

        def execute(self, sql, *args):
            if sql.startswith("BEGIN IMMEDIATE"):
                calls["n"] += 1
                if calls["n"] == 1:
                    raise sqlite3.OperationalError("database is locked")
            return self._inner.execute(sql, *args)

        def __getattr__(self, name):
            return getattr(self._inner, name)

    monkeypatch.setattr(html_archive.time, "sleep", lambda s: None)
    ok = html_archive._record(Flaky(conn), "tender-html-00000.tar", 10, "abc",
                              [("data/html/x/y.html.gz", 3)], lambda m: None)
    assert ok, "a transient lock must be retried, not lost"
    assert calls["n"] == 2, "it must actually have retried"
    assert conn.execute(
        "SELECT count(*) FROM html_archived").fetchone()[0] == 1
    conn.close()


def test_the_drive_recovery_batches_its_writes(tmp_path):
    """It must not be the reason a live capture fails.

    recover_from_drive committed once per document, which is thousands of lock
    acquisitions per archive. On 2026-09-07 that contention reached the live
    scraper and a Tendernotice PDF failed to capture with "database is locked".
    Those documents are non-durable — the portal deletes them within days of
    bidding closing — so a repair job for already-safe bytes must never be what
    costs one. It recovered on retry; batching keeps the pressure off.
    """
    import importlib.util
    import sqlite3
    from tenders.db import init_db
    from tenders.util import now_iso

    spec = importlib.util.spec_from_file_location(
        "recover_from_drive", "scripts/recover_from_drive.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    assert 1 < mod.WRITE_BATCH <= 100, \
        "batched, but not so large the lock is held for a long span"

    db = tmp_path / "b.db"
    init_db(db)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO tenders (tender_id,title,source,status,"
                 "first_seen_at,last_updated_at) VALUES ('T','t','scraped',"
                 "'detailed',?,?)", (now_iso(), now_iso()))
    for i in range(1, 6):
        conn.execute("INSERT INTO documents (id,tender_id,filename,section,"
                     "status,source,first_seen_at) VALUES (?,'T',?,'N',"
                     "'captured','scraped',?)", (i, f"f{i}.pdf", now_iso()))
    conn.commit()

    commits = {"n": 0}
    real = conn.commit

    class Counting:
        def __init__(self, inner):
            self._inner = inner

        def commit(self):
            commits["n"] += 1
            return real()

        def __getattr__(self, name):
            return getattr(self._inner, name)

    rows = [(i, f"text {i}", "pdf_layer") for i in range(1, 6)]
    assert mod._store_batch(Counting(conn), rows) is True
    assert commits["n"] == 1, "one transaction for the whole batch, not five"
    assert conn.execute("SELECT count(*) FROM doc_text").fetchone()[0] == 5
    conn.close()


def test_the_html_archiver_yields_to_the_disk_floor(tree, monkeypatch):
    """A backup of bytes already on this disk is never worth a squeeze on it.

    Each archive is a 2 GiB tar staged on the same filesystem the live scraper
    writes to, and what the scraper captures vanishes from the portal within
    days. Every other batch job on this box stops at BACKFILL_MIN_FREE_MB; this
    one shipped without checking, which on 2026-09-07 would have run straight
    into a disk that had just dropped from 28 GB to 14 GB.
    """
    uploaded = []
    monkeypatch.setattr(html_archive, "_upload",
                        lambda *a, **k: uploaded.append(1) or True)
    monkeypatch.setattr(html_archive, "disk_ok", lambda **k: False)

    stats = html_archive.run(tree["db"], dry_run=False)
    assert stats["archived"] == 0 and not uploaded, \
        "nothing may be built or shipped below the floor"

    conn = connect(tree["db"], read_only=True)
    assert conn.execute("SELECT count(*) FROM html_archives").fetchone()[0] == 0
    conn.close()
