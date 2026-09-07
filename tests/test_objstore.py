"""Reading documents back from the object store, and reclaiming local disk.

The archive outgrew its filesystem: 279,311 captured documents are 142.5 GiB,
the lifecycle backfill projects ~203 GB more, and the host hit 100% with 799 MB
free while the scrapers were still writing. Documents move to R2, and these are
the two paths that make that safe — serving a document whose local copy is
gone, and deleting a local copy only once its bytes are provably elsewhere.
"""

from __future__ import annotations

import sqlite3

import pytest

from tenders import objstore
from tenders.db import init_db


def test_the_object_key_drops_the_local_data_prefix():
    """The uploader and the reader must agree exactly; a mismatch is invisible
    until a document 404s."""
    assert objstore.object_key("data/docs/2026_X_1/a.pdf") == "docs/2026_X_1/a.pdf"
    assert objstore.object_key("/data/docs/2026_X_1/a.pdf") == "docs/2026_X_1/a.pdf"
    # Already a key: left alone rather than mangled.
    assert objstore.object_key("docs/2026_X_1/a.pdf") == "docs/2026_X_1/a.pdf"
    assert objstore.object_key("") == ""


def test_signing_encodes_each_path_segment_but_not_the_separators():
    """A key with a space in it — "BOQ Comparative Chart.xlsx", of which this
    archive holds thousands — signs wrong and 403s if the whole path is quoted
    as one string."""
    cfg = {"endpoint": "https://acct.r2.cloudflarestorage.com", "key": "AK",
           "secret": "SK", "region": "auto"}
    url, headers = objstore._sign(cfg, "GET", "docs/T/BOQ Comparative Chart.xlsx")
    assert url.endswith("/tenders/docs/T/BOQ%20Comparative%20Chart.xlsx")
    assert "/docs/T/" in url, "separators must stay separators"
    assert headers["Authorization"].startswith("AWS4-HMAC-SHA256 Credential=AK/")
    assert "SignedHeaders=host;x-amz-content-sha256;x-amz-date" in headers["Authorization"]


def test_an_unconfigured_box_is_not_an_error(monkeypatch):
    """Every document local is a valid state. Object storage being absent must
    never break a path that can still answer from disk."""
    monkeypatch.setattr(objstore, "_conf", {})
    assert objstore.configured() is False
    assert objstore.open_stream("data/docs/x/y.pdf") is None
    assert objstore.head("data/docs/x/y.pdf") is None


# ---------------------------------------------------------------------------
# Reclaiming
# ---------------------------------------------------------------------------

@pytest.fixture()
def archive(tmp_path, monkeypatch):
    """A tiny archive: one document, on disk, recorded in the database."""
    from tenders.config import Config

    root = tmp_path
    (root / "data" / "docs" / "T").mkdir(parents=True)
    doc = root / "data" / "docs" / "T" / "a.pdf"
    doc.write_bytes(b"%PDF-1.4 hello")
    db = root / "data" / "t.db"
    init_db(db)
    c = sqlite3.connect(db)
    c.execute("INSERT INTO documents (id, tender_id, filename, section, status,"
              " source, stored_path, byte_size, downloaded_at, first_seen_at)"
              " VALUES (1,'T','a.pdf','N','captured','scraped',"
              " 'data/docs/T/a.pdf', ?, '2026-01-01T00:00:00+00:00',"
              " '2026-01-01T00:00:00+00:00')", (doc.stat().st_size,))
    # Extraction has already succeeded — reclaim requires this before it will
    # ever free the local copy, so an "already extracted" document is the
    # baseline every other test in this file assumes.
    c.execute("INSERT INTO doc_text (document_id, text, method, char_count,"
              " extracted_at) VALUES (1, 'hello', 'pdf_layer', 5,"
              " '2026-01-01T00:00:00+00:00')")
    c.commit(); c.close()
    cfg = Config(raw={"site": {}, "scrape": {}, "forward": {}, "ocr": {}, "web": {},
                      "paths": {"db": str(db), "docs": str(root / "data" / "docs"),
                                "html": str(root / "html"),
                                "captcha": str(root / "cap")}})
    monkeypatch.setattr("tenders.config.load_config", lambda *a, **k: cfg)
    monkeypatch.setattr(objstore, "configured", lambda: True)
    return {"root": root, "db": db, "doc": doc}


def test_a_document_the_bucket_does_not_have_is_never_deleted(archive, monkeypatch):
    """The property that matters most. A document this archive cannot re-fetch
    is one the portal has usually already deleted."""
    monkeypatch.setattr(objstore, "head", lambda p, **k: None)
    stats = objstore.reclaim(archive["db"], dry_run=False)
    assert stats["removed"] == 0
    assert stats["missing_remote"] == 1
    assert archive["doc"].exists(), "the only copy must survive"


def test_a_size_disagreement_is_never_deleted(archive, monkeypatch):
    """A truncated upload is exactly what a size check is for."""
    monkeypatch.setattr(objstore, "head", lambda p, **k: {"size": 3, "etag": "x"})
    stats = objstore.reclaim(archive["db"], dry_run=False)
    assert stats["removed"] == 0 and stats["size_mismatch"] == 1
    assert archive["doc"].exists()


def test_a_verified_document_is_removed_and_the_space_counted(archive, monkeypatch):
    size = archive["doc"].stat().st_size
    monkeypatch.setattr(objstore, "head",
                        lambda p, **k: {"size": size, "etag": "x"})
    stats = objstore.reclaim(archive["db"], dry_run=False)
    assert stats["removed"] == 1
    assert stats["freed_bytes"] == size
    assert not archive["doc"].exists()


def test_dry_run_is_the_default_and_deletes_nothing(archive, monkeypatch):
    """Freeing disk is never urgent enough to justify deleting by accident."""
    size = archive["doc"].stat().st_size
    monkeypatch.setattr(objstore, "head",
                        lambda p, **k: {"size": size, "etag": "x"})
    stats = objstore.reclaim(archive["db"])
    assert stats["dry_run"] is True
    assert stats["removed"] == 1, "it still reports what it would free"
    assert archive["doc"].exists(), "but nothing is actually removed"


def test_reclaim_is_a_no_op_without_an_object_store(archive, monkeypatch):
    monkeypatch.setattr(objstore, "configured", lambda: False)
    stats = objstore.reclaim(archive["db"], dry_run=False)
    assert stats["removed"] == 0 and stats["examined"] == 0
    assert archive["doc"].exists()


def test_a_document_not_yet_extracted_is_never_reclaimed(archive, monkeypatch):
    """The real incident this guard was built from.

    Before 2026-09-04 reclaim freed a local copy the moment R2 verified it,
    with no regard for whether extraction had ever read the file — and
    extraction only ever read local disk. 218,192 documents were freed from
    disk before extraction reached them and were permanently marked
    'missing'. Requiring doc_text first enforces the order the archive
    actually needs: extract, then upload, then only free the local copy.
    """
    conn = sqlite3.connect(archive["db"])
    conn.execute("DELETE FROM doc_text WHERE document_id=1")
    conn.commit()
    conn.close()
    size = archive["doc"].stat().st_size
    monkeypatch.setattr(objstore, "head", lambda p, **k: {"size": size, "etag": "x"})
    stats = objstore.reclaim(archive["db"], dry_run=False)
    assert stats["removed"] == 0
    assert archive["doc"].exists()


def test_a_document_recorded_as_missing_is_not_treated_as_extracted(archive, monkeypatch):
    """doc_text.method='missing' means extraction never actually read this
    document — it must count the same as no row at all, not as done."""
    conn = sqlite3.connect(archive["db"])
    conn.execute("UPDATE doc_text SET method='missing', text='' WHERE document_id=1")
    conn.commit()
    conn.close()
    size = archive["doc"].stat().st_size
    monkeypatch.setattr(objstore, "head", lambda p, **k: {"size": size, "etag": "x"})
    stats = objstore.reclaim(archive["db"], dry_run=False)
    assert stats["removed"] == 0
    assert archive["doc"].exists()


@pytest.mark.parametrize("method", ["error", "timeout", "deferred", "missing"])
def test_a_document_still_awaiting_retry_is_never_reclaimed(archive, monkeypatch, method):
    """Extraction must have *finished* with a document, whatever the outcome.

    The check was `method <> 'missing'`, which let through 'error', 'timeout'
    and 'deferred' — all of which mean extraction has not succeeded and will be
    tried again. Deleting the local copy under any of them races the retry.
    'deferred' was added on 2026-09-05 for transport failures and this guard
    was not updated alongside it.
    """
    conn = sqlite3.connect(archive["db"])
    conn.execute("UPDATE doc_text SET method=?, text='', char_count=0"
                 " WHERE document_id=1", (method,))
    conn.commit()
    conn.close()
    size = archive["doc"].stat().st_size
    monkeypatch.setattr(objstore, "head", lambda p, **k: {"size": size, "etag": "x"})
    stats = objstore.reclaim(archive["db"], dry_run=False)
    assert stats["removed"] == 0, f"{method} means extraction is not finished"
    assert archive["doc"].exists()


@pytest.mark.parametrize("method", ["zip-bundle", "rar-bundle"])
def test_a_bundle_with_no_text_of_its_own_is_still_reclaimable(archive, monkeypatch, method):
    """The opposite error. explode_zip indexes a bundle's members as their own
    documents, so the bundle legitimately has no text — requiring char_count>0
    would strand 14,794 of them on local disk forever."""
    conn = sqlite3.connect(archive["db"])
    conn.execute("UPDATE doc_text SET method=?, text='', char_count=0"
                 " WHERE document_id=1", (method,))
    conn.commit()
    conn.close()
    size = archive["doc"].stat().st_size
    monkeypatch.setattr(objstore, "head", lambda p, **k: {"size": size, "etag": "x"})
    assert objstore.reclaim(archive["db"], dry_run=False)["removed"] == 1
