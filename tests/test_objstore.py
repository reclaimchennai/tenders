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


# ---------------------------------------------------------------------------
# What R2 operations cost
# ---------------------------------------------------------------------------

def test_reclaim_never_asks_the_bucket_about_a_document_it_does_not_hold(archive, monkeypatch):
    """Durable documents under stages/ and aoc/ are excluded from R2 by design.

    reclaim HEADed every one of them every hour anyway: ~4,900 guaranteed 404s
    an hour, and a 404 HEAD is still a billed Class B request. Part of the
    24.7M Class B operations on the Aug 29 - Sep 28 2026 bill.
    """
    root = archive["root"]
    (root / "data" / "docs" / "T" / "stages").mkdir()
    award = root / "data" / "docs" / "T" / "stages" / "aoc.pdf"
    award.write_bytes(b"%PDF award")
    c = sqlite3.connect(archive["db"])
    c.execute("INSERT INTO documents (id, tender_id, filename, section, status,"
              " source, stored_path, byte_size, downloaded_at, first_seen_at)"
              " VALUES (2,'T','aoc.pdf','Award of Contract','captured','scraped',"
              " 'data/docs/T/stages/aoc.pdf', ?, '2026-01-01T00:00:00+00:00',"
              " '2026-01-01T00:00:00+00:00')", (award.stat().st_size,))
    c.execute("INSERT INTO doc_text VALUES (2, 'award', 'pdf_layer', 5,"
              " '2026-01-01T00:00:00+00:00')")
    c.commit(); c.close()
    asked = []
    monkeypatch.setattr(objstore, "head", lambda p, **k: asked.append(p) or None)
    objstore.reclaim(archive["db"], dry_run=False)
    assert asked == ["data/docs/T/a.pdf"], "only the non-durable document is asked about"
    assert award.exists()


def test_a_non_durable_document_in_an_excluded_path_is_still_checked(archive, monkeypatch):
    """r2_strays uploads the rare non-durable document that lands under stages/,
    so reclaim must still be able to free it once R2 holds it."""
    root = archive["root"]
    (root / "data" / "docs" / "T" / "stages").mkdir()
    stray = root / "data" / "docs" / "T" / "stages" / "nit.pdf"
    stray.write_bytes(b"%PDF nit")
    c = sqlite3.connect(archive["db"])
    c.execute("INSERT INTO documents (id, tender_id, filename, section, status,"
              " source, stored_path, byte_size, downloaded_at, first_seen_at)"
              " VALUES (2,'T','nit.pdf','NIT Document','captured','scraped',"
              " 'data/docs/T/stages/nit.pdf', ?, '2026-01-01T00:00:00+00:00',"
              " '2026-01-01T00:00:00+00:00')", (stray.stat().st_size,))
    c.execute("INSERT INTO doc_text VALUES (2, 'nit', 'pdf_layer', 3,"
              " '2026-01-01T00:00:00+00:00')")
    c.commit(); c.close()
    asked = []
    monkeypatch.setattr(objstore, "head", lambda p, **k: asked.append(p) or None)
    objstore.reclaim(archive["db"], dry_run=False)
    assert "data/docs/T/stages/nit.pdf" in asked


def test_every_signed_request_is_metered_by_class():
    """Nothing counted operations, so a $67 operations bill was invisible until
    the invoice. GET/HEAD are Class B, PUT is Class A, DELETE is free."""
    cfg = {"endpoint": "https://acct.r2.cloudflarestorage.com", "key": "AK",
           "secret": "SK", "region": "auto"}
    for m in ("GET", "HEAD", "HEAD", "PUT", "DELETE"):
        objstore._sign(cfg, m, "docs/T/a.pdf")
    objstore.record_ops("r2-sync", a=5, b=50)
    use = objstore.meter_usage(days=7)
    assert use["by_class"] == {"A": 6, "B": 53}
    assert use["by_source"][("r2-sync", "B")] == 50


def test_the_meter_projects_past_the_free_allowance():
    objstore.record_ops("walker", a=400_000)
    use = objstore.meter_usage(days=7)
    assert use["projected_month"]["A"] > objstore.FREE_PER_MONTH["A"]
    assert use["projected_cost"] > 0
    assert use["max_day"]["A"] == 400_000


def test_the_sync_never_walks_the_tree():
    """rclone walking data/docs issues one ListObjects (Class A) per directory,
    and there are ~355k mostly-empty ones. That was most of 12.55M Class A
    operations. The sync must hand rclone an explicit file list instead."""
    import pathlib
    script = (pathlib.Path(__file__).resolve().parents[1] / "deploy" / "r2-sync.sh").read_text()
    code = "\n".join(l for l in script.splitlines() if not l.lstrip().startswith("#"))
    assert "--files-from-raw" in code and "--no-traverse" in code
    assert "--fast-list" not in code
    assert "record_ops" in code, "the sync must meter its own operations"
