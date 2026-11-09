"""_extract_for_row's object-store fallback.

Found on 2026-09-04: 218,192 documents were permanently stuck with
method='missing' — the largest single outcome in doc_text after the two real
success methods — because this function only ever read local disk.
tenders-reclaim frees a local copy the moment R2 has verified bytes with no
regard for whether extraction has run yet, and the 2026-09-02 migration
deleted 515,427 local files in one step; either alone leaves a genuinely
preserved document with nothing on disk to extract from. A random sample of
ten 'missing' rows was ten-for-ten present in R2.

These tests use plain .txt content (via _extract_plain) rather than a real
PDF, since the property under test is which *source* the bytes came from, not
which format parser ran.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tenders import extract_text as ext


def test_a_present_local_file_never_touches_the_object_store(tmp_path, monkeypatch):
    root = tmp_path
    (root / "data" / "docs" / "T").mkdir(parents=True)
    (root / "data" / "docs" / "T" / "a.txt").write_bytes(b"hello local")
    monkeypatch.setattr(ext.objstore, "fetch_bytes",
                        lambda *a, **k: pytest.fail("must not call R2 when local exists"))
    text, method = ext._extract_for_row("data/docs/T/a.txt", root, cfg=None, doc_timeout=5.0)
    assert (text, method) == ("hello local", "text")


def test_a_missing_local_file_falls_back_to_the_object_store(tmp_path, monkeypatch):
    monkeypatch.setattr(ext.objstore, "configured", lambda: True)
    monkeypatch.setattr(ext.objstore, "fetch_bytes",
                        lambda rel, **k: (b"hello from r2", "ok"))
    text, method = ext._extract_for_row("data/docs/T/gone.txt", tmp_path,
                                        cfg=None, doc_timeout=5.0)
    assert (text, method) == ("hello from r2", "text")


def test_the_staged_temp_file_is_cleaned_up_after_a_successful_fallback(
        tmp_path, monkeypatch):
    staged: list[Path] = []
    real_extract_one = ext.extract_one

    def spying_extract_one(path, cfg):
        staged.append(path)
        assert path.exists(), "must extract from the staged file while it exists"
        return real_extract_one(path, cfg)

    monkeypatch.setattr(ext, "extract_one", spying_extract_one)
    monkeypatch.setattr(ext.objstore, "configured", lambda: True)
    monkeypatch.setattr(ext.objstore, "fetch_bytes",
                        lambda rel, **k: (b"content", "ok"))
    ext._extract_for_row("data/docs/T/gone.txt", tmp_path, cfg=None, doc_timeout=5.0)
    assert len(staged) == 1
    assert not staged[0].exists(), "the temp file must not outlive the call"
    assert not staged[0].parent.exists(), "its temp directory must be removed too"


def test_gone_from_disk_and_absent_from_the_object_store_is_still_missing(
        tmp_path, monkeypatch):
    """The honest outcome when a document really is unrecoverable — this must
    not be silently upgraded to a false success."""
    monkeypatch.setattr(ext.objstore, "configured", lambda: True)
    monkeypatch.setattr(ext.objstore, "fetch_bytes", lambda rel, **k: (None, "absent"))
    text, method = ext._extract_for_row("data/docs/T/gone.txt", tmp_path,
                                        cfg=None, doc_timeout=5.0)
    assert (text, method) == ("", "missing")


def test_a_non_200_from_the_object_store_is_not_a_crash(tmp_path, monkeypatch):
    """A 5xx is a transport-class failure, not evidence the document is gone,
    so it defers rather than asserting absence."""
    monkeypatch.setattr(ext.objstore, "configured", lambda: True)
    monkeypatch.setattr(ext.objstore, "fetch_bytes", lambda rel, **k: (None, "error"))
    text, method = ext._extract_for_row("data/docs/T/gone.txt", tmp_path,
                                        cfg=None, doc_timeout=5.0)
    assert (text, method) == ("", "deferred")


def test_no_object_store_configured_does_not_even_try(tmp_path, monkeypatch):
    """Every document local is a valid state elsewhere in this project
    (objstore.configured() is False on a box with no R2 credentials); the
    fallback must not raise when there is nowhere to fall back to."""
    monkeypatch.setattr(ext.objstore, "configured", lambda: False)
    monkeypatch.setattr(ext.objstore, "fetch_bytes",
                        lambda *a, **k: pytest.fail("must not call R2 when unconfigured"))
    text, method = ext._extract_for_row("data/docs/T/gone.txt", tmp_path,
                                        cfg=None, doc_timeout=5.0)
    assert (text, method) == ("", "missing")


def test_a_parse_failure_on_fetched_bytes_is_an_error_not_a_deferral(
        tmp_path, monkeypatch):
    """The bytes arrived fine; the document itself is unreadable. That is a
    property of the file, not of the network, so it must not be retried
    forever as though the fetch were at fault."""
    monkeypatch.setattr(ext.objstore, "configured", lambda: True)
    monkeypatch.setattr(ext.objstore, "fetch_bytes", lambda rel, **k: (b"content", "ok"))
    monkeypatch.setattr(ext, "extract_one",
                        lambda path, cfg: (_ for _ in ()).throw(RuntimeError("boom")))
    text, method = ext._extract_for_row("data/docs/T/gone.txt", tmp_path,
                                        cfg=None, doc_timeout=5.0)
    assert (text, method) == ("", "error")


def test_a_network_failure_is_deferred_not_recorded_as_missing(tmp_path, monkeypatch):
    """The 2026-09-05 incident, as a test.

    A transient network failure marked 257,458 documents as method='missing'
    in a single hour — a durable assertion that they have no recoverable text
    — when every sampled one was in R2 the whole time and read back fine
    hours later. 'missing' is a claim about the archive; a failed socket is a
    claim about the last thirty seconds, and the two must not be written the
    same way.
    """
    monkeypatch.setattr(ext.objstore, "configured", lambda: True)
    monkeypatch.setattr(ext.objstore, "fetch_bytes", lambda rel, **k: (None, "error"))
    text, method = ext._extract_for_row("data/docs/T/gone.txt", tmp_path,
                                        cfg=None, doc_timeout=5.0)
    assert (text, method) == ("", "deferred")
    assert "deferred" in ext.RETRYABLE_METHODS, "it must be re-attempted"


def test_a_genuine_404_is_still_recorded_as_missing(tmp_path, monkeypatch):
    """The honest opposite: the bucket really does not have it, and that is
    worth recording rather than retrying forever."""
    monkeypatch.setattr(ext.objstore, "configured", lambda: True)
    monkeypatch.setattr(ext.objstore, "fetch_bytes", lambda rel, **k: (None, "absent"))
    text, method = ext._extract_for_row("data/docs/T/gone.txt", tmp_path,
                                        cfg=None, doc_timeout=5.0)
    assert (text, method) == ("", "missing")


def test_a_successful_object_store_fetch_still_extracts(tmp_path, monkeypatch):
    monkeypatch.setattr(ext.objstore, "configured", lambda: True)
    monkeypatch.setattr(ext.objstore, "fetch_bytes",
                        lambda rel, **k: (b"recovered text", "ok"))
    text, method = ext._extract_for_row("data/docs/T/gone.txt", tmp_path,
                                        cfg=None, doc_timeout=5.0)
    assert (text, method) == ("recovered text", "text")


def test_a_failed_document_is_not_refetched_every_retry_pass():
    """Retry passes took every failed document every time.

    On 2026-10-03 all 261 'error' rows had been re-attempted that day: corrupt
    PDFs that fail identically each time, each re-downloaded from R2 for the
    purpose — a billed GET per document per pass, forever. Deterministic
    failures wait a week; transport failures come back within hours.
    """
    import datetime as dt
    import sqlite3

    now = dt.datetime(2026, 10, 3, 12, 0, tzinfo=dt.timezone.utc)

    def ago(hours):
        return (now - dt.timedelta(hours=hours)).isoformat(timespec="seconds")

    c = sqlite3.connect(":memory:")
    c.execute("CREATE TABLE t (id, method, extracted_at)")
    c.executemany("INSERT INTO t VALUES (?, ?, ?)", [
        (1, "error", ago(2)),        # corrupt PDF tried this morning: wait
        (2, "error", ago(24 * 8)),   # a week on: try once more
        (3, "deferred", ago(2)),     # transport blip two hours ago: wait
        (4, "deferred", ago(7)),     # past six hours: retry
        (5, "missing", ago(7)),
        (6, "pdf_layer", ago(24 * 30)),  # succeeded: never
    ])
    sql, params = ext._retry_clause(now)
    got = [r[0] for r in c.execute(f"SELECT id FROM t WHERE 0 {sql} ORDER BY id", params)]
    assert got == [2, 4, 5]


def test_a_failed_read_never_erases_text_already_on_record(tmp_path, monkeypatch):
    """Found 2026-11-09: 24,427 released documents whose text had been
    replaced by an empty 'missing' row. A released document downloaded again
    was re-queued, released again, and re-extraction then found no file. A
    failed read now records the attempt and keeps the text."""
    import copy
    import sqlite3
    from tenders.config import Config, load_config
    from tenders.db import init_db
    raw = copy.deepcopy(load_config().raw)
    raw["paths"]["db"] = str(tmp_path / "data" / "tenders.db")
    cfg = Config(raw=raw)
    monkeypatch.setattr(ext, "load_config", lambda: cfg)
    monkeypatch.setattr(ext.objstore, "configured", lambda: False)
    db = cfg.db_path
    init_db(db, backup=False)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO tenders (tender_id, source, status, first_seen_at, last_updated_at)"
                 " VALUES ('T1','scraped','detailed','x','x')")
    conn.execute("INSERT INTO documents (id, tender_id, filename, section, source, stored_path,"
                 " status, downloaded_at) VALUES (1,'T1','c.xlsx','Stage summary','scraped',"
                 " 'data/docs/T1/c.xlsx','captured','2026-11-08T07:21:30+00:00')")
    conn.execute("INSERT INTO doc_text (document_id, text, method, char_count, extracted_at)"
                 " VALUES (1,'L1 Rs 4,900','xlsx',11,'2026-11-01T00:00:00+00:00')")
    conn.commit()
    conn.close()
    ext.run_extract(db)
    conn = sqlite3.connect(db)
    text, method, n, when = conn.execute(
        "SELECT text, method, char_count, extracted_at FROM doc_text").fetchone()
    assert (text, method, n) == ("L1 Rs 4,900", "missing", 11)
    assert when > "2026-11-08T07:21:30"
