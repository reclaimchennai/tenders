"""retention.discard — releasing bytes the portal will still have tomorrow.

This is the second operation in the project that destroys data, and unlike
objstore.reclaim it destroys the *only* copy this archive holds — the bucket
object goes too. What makes that acceptable is a claim about the source, not
about us: award and stage documents are served by the portal for over a
decade, so a released copy is re-fetchable. That claim does not hold for the
NIT and work-item documents, which are gone within days of bidding closing.

So the tests here are almost entirely about what it must refuse to do.
"""

from __future__ import annotations

import sqlite3

import pytest

from tenders import retention
from tenders.db import init_db
from tenders.util import now_iso


def _seed(db, *, section="Award of Contract", with_text=True, probed=True,
          published="2025-01-01T00:00:00", status="captured",
          drive_archive="tender-docs-00001.tar", archive_verified=True):
    init_db(db)
    conn = sqlite3.connect(db)
    if drive_archive:
        # The cold copy must be *confirmed present on Drive*, not merely named.
        # retention deletes the local file and the R2 object, so this row is
        # the only thing standing behind the document afterwards.
        conn.execute(
            "INSERT OR REPLACE INTO drive_archives (name, created_at, byte_size,"
            " doc_count, sha256, verified_at) VALUES (?,?,?,?,?,?)",
            (drive_archive, now_iso(), 1000, 1, "x",
             now_iso() if archive_verified else None))
    conn.execute(
        "INSERT INTO tenders (tender_id, title, source, status, published_date,"
        " first_seen_at, last_updated_at, award_probed_at, stage_summary_at)"
        " VALUES (?,?,'scraped',?,?,?,?,?,?)",
        ("T1", "t", "detailed", published, now_iso(), now_iso(),
         now_iso() if probed else None, now_iso() if probed else None))
    conn.execute(
        "INSERT INTO documents (id, tender_id, filename, section, source,"
        " stored_path, byte_size, status, drive_archive)"
        " VALUES (1,'T1','a.pdf',?,'scraped',?,1000,?,?)",
        (section, "data/docs/T1/a.pdf", status, drive_archive))
    if with_text:
        conn.execute(
            "INSERT INTO doc_text (document_id, text, method, char_count,"
            " extracted_at) VALUES (1,'some text','pdf_layer',9,?)", (now_iso(),))
    conn.commit()
    conn.close()


@pytest.fixture
def store(monkeypatch, tmp_path):
    """A bucket that records deletions instead of making them."""
    deleted: list[str] = []
    monkeypatch.setattr(retention.objstore, "configured", lambda: True)
    monkeypatch.setattr(retention.objstore, "delete",
                        lambda p, **k: (deleted.append(p), True)[1])

    class Cfg:
        db_path = tmp_path / "data" / "tenders.db"
    monkeypatch.setattr(retention, "load_config", lambda: Cfg())
    (tmp_path / "data" / "docs" / "T1").mkdir(parents=True)
    (tmp_path / "data" / "docs" / "T1" / "a.pdf").write_bytes(b"x" * 1000)
    return deleted


def _db(tmp_path):
    return tmp_path / "data" / "tenders.db"


# ---------------------------------------------------------------------------
# What it must refuse
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("section", retention.IRREPLACEABLE)
def test_an_irreplaceable_document_is_never_released(tmp_path, store, section):
    """The whole point of the split. These vanish from the portal in days and
    this archive is the only remaining copy."""
    _seed(_db(tmp_path), section=section)
    assert retention.discard(_db(tmp_path), dry_run=False)["released"] == 0
    assert store == []
    assert (tmp_path / "data" / "docs" / "T1" / "a.pdf").exists()


def test_a_document_whose_text_is_not_extracted_is_kept(tmp_path, store):
    """Releasing before extraction turns a storage saving into data loss.
    42,058 documents were still awaiting extraction when this was written."""
    _seed(_db(tmp_path), with_text=False)
    assert retention.discard(_db(tmp_path), dry_run=False)["released"] == 0
    assert store == []


def test_an_award_document_is_kept_until_the_pdf_itself_has_been_mined(tmp_path, store):
    """award_probed_at, not just doc_text: the award date and signing officer
    come from the PDF's signature dictionary, which the text does not carry."""
    _seed(_db(tmp_path), probed=False)
    assert retention.discard(_db(tmp_path), dry_run=False)["released"] == 0
    assert store == []


def test_a_document_that_was_never_captured_is_not_touched(tmp_path, store):
    _seed(_db(tmp_path), status="lost")
    assert retention.discard(_db(tmp_path), dry_run=False)["released"] == 0


def test_nothing_happens_without_an_object_store(tmp_path, monkeypatch):
    """Deleting the local copy while there is nowhere to fetch it back from
    would destroy the document outright."""
    _seed(_db(tmp_path))
    monkeypatch.setattr(retention.objstore, "configured", lambda: False)
    assert retention.discard(_db(tmp_path), dry_run=False)["released"] == 0


def test_dry_run_is_the_default(tmp_path, store):
    _seed(_db(tmp_path))
    assert retention.discard(_db(tmp_path))["dry_run"] is True
    assert store == []
    assert (tmp_path / "data" / "docs" / "T1" / "a.pdf").exists()


# ---------------------------------------------------------------------------
# What it does
# ---------------------------------------------------------------------------

def test_an_eligible_document_is_released_from_disk_and_bucket(tmp_path, store):
    _seed(_db(tmp_path))
    out = retention.discard(_db(tmp_path), dry_run=False)
    assert out["released"] == 1
    assert out["freed_bytes"] == 1000
    assert store == ["data/docs/T1/a.pdf"]
    assert not (tmp_path / "data" / "docs" / "T1" / "a.pdf").exists()


def test_the_row_records_the_release_without_pretending_it_was_lost(tmp_path, store):
    """status stays 'captured' and the text stays: we did capture it, we did
    read it, we simply no longer hold the bytes. Marking it 'lost' would make
    a deliberate release look like the portal having deleted something."""
    _seed(_db(tmp_path))
    retention.discard(_db(tmp_path), dry_run=False)
    conn = sqlite3.connect(_db(tmp_path))
    status, discarded = conn.execute(
        "SELECT status, discarded_at FROM documents WHERE id=1").fetchone()
    text = conn.execute("SELECT text FROM doc_text WHERE document_id=1").fetchone()[0]
    conn.close()
    assert status == "captured"
    assert discarded
    assert text == "some text"


def test_a_released_document_is_not_released_twice(tmp_path, store):
    _seed(_db(tmp_path))
    retention.discard(_db(tmp_path), dry_run=False)
    assert retention.discard(_db(tmp_path), dry_run=False)["released"] == 0
    assert len(store) == 1


def test_a_failed_bucket_delete_leaves_the_row_claiming_we_still_hold_it(
        tmp_path, store, monkeypatch):
    """Better a retry than a row asserting bytes are gone when they are not —
    the reverse would show a reader a dead link where evidence was promised."""
    _seed(_db(tmp_path))
    monkeypatch.setattr(retention.objstore, "delete", lambda p, **k: False)
    out = retention.discard(_db(tmp_path), dry_run=False)
    assert out["released"] == 0 and out["failed"] == 1
    conn = sqlite3.connect(_db(tmp_path))
    assert conn.execute(
        "SELECT discarded_at FROM documents WHERE id=1").fetchone()[0] is None
    conn.close()


def test_before_limits_a_bulk_pass_to_older_tenders(tmp_path, store):
    _seed(_db(tmp_path), published="2026-06-01T00:00:00")
    assert retention.discard(_db(tmp_path), before="2026-01-01",
                             dry_run=False)["released"] == 0
    assert retention.discard(_db(tmp_path), before="2027-01-01",
                             dry_run=False)["released"] == 1


def test_the_two_section_lists_do_not_overlap():
    """A section in both would be released by one rule and protected by the
    other, and which won would depend on query order."""
    assert not set(retention.PORTAL_DURABLE) & set(retention.IRREPLACEABLE)


def test_a_document_with_no_drive_copy_is_never_released(tmp_path, store):
    """The user's "just in case" copy, as a precondition rather than a hope.

    R2 is one Cloudflare account. Releasing on the strength of the portal alone
    would leave this archive holding no copy of its own of 86% of the corpus,
    trusting a government site not to change a retention policy it has never
    published.
    """
    _seed(_db(tmp_path), drive_archive=None)
    assert retention.discard(_db(tmp_path), dry_run=False)["released"] == 0
    assert store == []
    assert (tmp_path / "data" / "docs" / "T1" / "a.pdf").exists()


def test_the_connection_is_reopened_during_a_long_pass(tmp_path, monkeypatch):
    """The third instance of the same bug found on 2026-09-03.

    value_estimate.py and drive_archive.py both held one connection for their
    whole run and both caused real incidents; this module's own write
    (_mark_discarded) got a retry the same day, but the connection reading the
    eligible-rows list was never reopened. A long-lived connection's aging
    read snapshot can make an *unrelated* connection's ordinary write fail
    with SQLITE_BUSY_SNAPSHOT — observed live: a saved-search notifier crashed
    100% of its runs while this pass was mid-flight, failing in well under a
    second, nowhere near any busy_timeout, because retrying the identical
    statement against the same stale snapshot fails identically every time.
    """
    db = tmp_path / "t.db"
    init_db(db)
    conn = sqlite3.connect(db)
    for i in range(5):
        tid = f"T{i}"
        conn.execute(
            "INSERT INTO tenders (tender_id, title, source, status,"
            " published_date, first_seen_at, last_updated_at, award_probed_at)"
            " VALUES (?,?,'scraped','detailed','2025-01-01T00:00:00',?,?,?)",
            (tid, tid, now_iso(), now_iso(), now_iso()))
        conn.execute(
            "INSERT INTO documents (tender_id, filename, section, source,"
            " stored_path, byte_size, status, drive_archive)"
            " VALUES (?,'a.pdf','Award of Contract','scraped',?,10,'captured',"
            " 'tender-docs-00001.tar')", (tid, f"data/docs/{tid}/a.pdf"))
        did = conn.execute("SELECT id FROM documents WHERE tender_id=?",
                           (tid,)).fetchone()[0]
        conn.execute(
            "INSERT INTO doc_text (document_id, text, method, char_count,"
            " extracted_at) VALUES (?,'x','pdf_layer',1,?)", (did, now_iso()))
    conn.execute(
        "INSERT OR REPLACE INTO drive_archives (name, created_at, byte_size,"
        " doc_count, sha256, verified_at) VALUES (?,?,?,?,?,?)",
        ("tender-docs-00001.tar", now_iso(), 10, 5, "x", now_iso()))
    conn.commit()
    conn.close()

    monkeypatch.setattr(retention.objstore, "configured", lambda: True)
    monkeypatch.setattr(retention.objstore, "delete", lambda p, **k: True)
    monkeypatch.setattr(retention, "REOPEN_EVERY", 2)
    monkeypatch.setattr(retention, "checkpoint_if_large", lambda *a, **k: False)

    class Cfg:
        db_path = db
    monkeypatch.setattr(retention, "load_config", lambda: Cfg())

    opened = []
    real_connect = retention.connect

    def counting_connect(path, **kw):
        c = real_connect(path, **kw)
        opened.append(c)
        return c

    monkeypatch.setattr(retention, "connect", counting_connect)

    out = retention.discard(db, dry_run=False)

    assert out["released"] == 5
    assert len(opened) >= 3, "5 documents at REOPEN_EVERY=2 must reopen at least twice"
    for c in opened:
        try:
            c.execute("SELECT 1")
        except sqlite3.ProgrammingError:
            continue
        c.close()


def test_a_document_whose_drive_archive_is_unverified_is_never_released(tmp_path, store):
    """The gap this closed on 2026-09-07.

    retention deletes both the local file and the R2 object, so afterwards the
    Drive tar is the only copy left. Until now the precondition was
    documents.drive_archive being non-NULL — a tar *name* written at upload
    time, which nothing ever re-checked. A tar deleted, truncated or never
    fully written still satisfied it, and the last two copies went anyway.
    """
    _seed(_db(tmp_path), archive_verified=False)
    assert retention.discard(_db(tmp_path), dry_run=False)["released"] == 0
    assert store == []
    assert (tmp_path / "data" / "docs" / "T1" / "a.pdf").exists()


def test_a_stale_verification_does_not_count_as_evidence(tmp_path, store):
    """"Confirmed on Drive three months ago" is not "on Drive now"."""
    import datetime as _dt
    _seed(_db(tmp_path))
    old = (_dt.datetime.now(_dt.timezone.utc)
           - _dt.timedelta(days=retention.VERIFY_MAX_AGE_DAYS + 5)).isoformat()
    conn = sqlite3.connect(_db(tmp_path))
    conn.execute("UPDATE drive_archives SET verified_at=?", (old,))
    conn.commit(); conn.close()
    assert retention.discard(_db(tmp_path), dry_run=False)["released"] == 0
    assert (tmp_path / "data" / "docs" / "T1" / "a.pdf").exists()


def test_an_archive_row_that_does_not_exist_blocks_release(tmp_path, store):
    """documents.drive_archive naming a tar with no drive_archives row at all
    means nothing ever recorded that upload — it must not release."""
    _seed(_db(tmp_path))
    conn = sqlite3.connect(_db(tmp_path))
    conn.execute("DELETE FROM drive_archives")
    conn.commit(); conn.close()
    assert retention.discard(_db(tmp_path), dry_run=False)["released"] == 0
    assert (tmp_path / "data" / "docs" / "T1" / "a.pdf").exists()


def test_text_older_than_the_bytes_does_not_count_as_extracted(tmp_path, store):
    """Found 2026-11-09: a stage document downloaded again was released on the
    strength of the previous copy's text, before re-extraction ran; that then
    found no file and erased the text. 24,427 documents."""
    _seed(_db(tmp_path))
    conn = sqlite3.connect(_db(tmp_path))
    conn.execute("UPDATE doc_text SET extracted_at='2026-11-01T00:00:00+00:00'")
    conn.execute("UPDATE documents SET downloaded_at='2026-11-08T07:21:30+00:00'")
    conn.commit()
    conn.close()
    assert retention.discard(_db(tmp_path), dry_run=False)["released"] == 0
    assert store == []


@pytest.mark.parametrize("method", ["error", "missing", "timeout", "deferred"])
def test_a_failed_extraction_row_does_not_count_as_extracted(tmp_path, store, method):
    _seed(_db(tmp_path))
    conn = sqlite3.connect(_db(tmp_path))
    conn.execute("UPDATE doc_text SET method=?", (method,))
    conn.commit()
    conn.close()
    assert retention.discard(_db(tmp_path), dry_run=False)["released"] == 0
