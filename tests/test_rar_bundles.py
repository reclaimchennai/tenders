"""Unpacking RAR bundles, which the portal uses for the biggest documents.

Only 32 RAR documents exist in the whole archive and 27 were lost before
capture — but the five held on disk contain 20 PDFs: 765 kV substation
drawings, a geotechnical report, and the three bid volumes of a live CMWSSB
sewer contract. Left packed, none of that is viewable in a browser or reachable
by search, so the small count understates what the gap costs.
"""

from __future__ import annotations

import shutil
import sqlite3
import subprocess

import pytest

from tenders.config import Config
from tenders.db import init_db
from tenders.download_docs import RAR_MAGIC, explode_bundle, is_rar

pytestmark = pytest.mark.skipif(shutil.which("bsdtar") is None,
                                reason="bsdtar (libarchive-tools) not installed")


@pytest.fixture()
def cfg(tmp_path):
    db = tmp_path / "t.db"
    init_db(db)
    return Config(raw={
        "site": {}, "scrape": {}, "forward": {}, "ocr": {}, "web": {},
        "paths": {"db": str(db), "docs": str(tmp_path / "docs"),
                  "html": str(tmp_path / "html"), "captcha": str(tmp_path / "cap")},
    })


@pytest.fixture()
def conn(cfg):
    c = sqlite3.connect(cfg.db_path)
    c.row_factory = sqlite3.Row
    c.execute("INSERT INTO tenders (tender_id, title, status, source,"
              " first_seen_at, last_updated_at) VALUES ('T','T','detailed',"
              " 'scraped','2026-01-01T00:00:00+00:00','2026-01-01T00:00:00+00:00')")
    c.commit()
    yield c
    c.close()


def _make_zip(path, files):
    import zipfile
    with zipfile.ZipFile(path, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return path


def test_is_rar_reads_the_signature_not_the_suffix(tmp_path):
    """The portal has served a RAR inside a zip; suffixes cannot be trusted."""
    rar = tmp_path / "misnamed.zip"
    rar.write_bytes(RAR_MAGIC[1] + b"\x00" * 32)
    assert is_rar(rar)

    z = _make_zip(tmp_path / "real.zip", {"a.txt": b"hello"})
    assert not is_rar(z)
    assert not is_rar(tmp_path / "does-not-exist.rar")


def test_both_rar_generations_are_recognised(tmp_path):
    for magic in RAR_MAGIC:
        p = tmp_path / "x.rar"
        p.write_bytes(magic + b"\x00" * 16)
        assert is_rar(p), f"{magic!r} not recognised"


def test_a_zip_bundle_still_explodes(conn, cfg, tmp_path):
    """The refactor that added RAR must not have disturbed the zip path."""
    z = _make_zip(tmp_path / "NIT_Document.zip",
                  {"BOQ.xls": b"col\n1\n", "Tendernotice_1.pdf": b"%PDF-1.4 x"})
    assert explode_bundle(conn, cfg, "T", z, tmp_path) == 2
    rows = {r["filename"]: r["section"] for r in
            conn.execute("SELECT filename, section FROM documents WHERE tender_id='T'")}
    assert rows == {"BOQ.xls": "Extracted from zip",
                    "Tendernotice_1.pdf": "Extracted from zip"}


def test_an_unreadable_bundle_returns_zero_rather_than_raising(conn, cfg, tmp_path):
    """A corrupt bundle must not abort the capture of everything after it."""
    bad = tmp_path / "broken.rar"
    bad.write_bytes(RAR_MAGIC[1] + b"not actually a rar")
    assert explode_bundle(conn, cfg, "T", bad, tmp_path) == 0


def test_members_are_matched_to_the_rows_the_portal_already_listed(conn, cfg, tmp_path):
    """A bundle member usually has a 'lost' row already; it must be filled in,
    not duplicated, or the tender page shows the same file twice."""
    conn.execute("INSERT INTO documents (tender_id, filename, section, status,"
                 " source, first_seen_at) VALUES ('T','Volume_I.pdf','Bid',"
                 " 'lost','scraped','2026-01-01T00:00:00+00:00')")
    conn.commit()
    z = _make_zip(tmp_path / "b.zip", {"Volume_I.pdf": b"%PDF-1.4 x"})
    explode_bundle(conn, cfg, "T", z, tmp_path)
    rows = conn.execute("SELECT status, section FROM documents WHERE tender_id='T'"
                        " AND filename='Volume_I.pdf'").fetchall()
    assert len(rows) == 1, "the existing row must be reused, not duplicated"
    assert rows[0]["status"] == "captured"
    assert rows[0]["section"] == "Bid", "the portal's own section label is kept"
