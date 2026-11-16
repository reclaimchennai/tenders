"""Corrigendum documents are captured while the tender is open (corrigenda.py).

The portal links a corrigendum's file (a date-extension notice, an addendum)
only from the history popup, and only while the tender is open: the popup of a
closed tender names the file and links nothing. Until 2026-11-16 the archive
stored the names and sizes of 14,688 such files and held none of them; a
reader asking about 2026_MTC_668487_1's thirteenth extension had to supply the
PDF themselves. ``corrigendum_history_open.html`` is the real popup of
2026_HRCE_713746_1, read while it was open.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from tenders import corrigenda as C
from tenders.db import connect, init_db

FIX = Path(__file__).parent / "fixtures"
OPEN = (FIX / "corrigendum_history_open.html").read_text()
CLOSED = (FIX / "corrigendum_history_dates.html").read_text()
REVOKE = (FIX / "corrigendum_history_revocation.html").read_text()


def test_open_history_links_each_file_and_closed_links_none():
    recs = [r for r in C.parse_history(OPEN) if r["num"]]
    assert {r["num"] for r in recs} == {1, 2, 3}
    assert all(r["doc_href"] and "CorrViewDetailsPrint" in r["doc_href"] for r in recs)
    assert all(r["doc_href"] is None for r in C.parse_history(CLOSED))


def test_document_table_rows_link_the_file_not_the_signature_icon():
    recs = C.parse_history(REVOKE)
    linked = [r for r in recs if r["doc_href"]]
    assert linked, "the revocation page links its letter"
    assert all("ZH4sIAAAAAAAAA" not in r["doc_href"] for r in linked)


class _Resp:
    def __init__(self, content, status=200, ctype="application/pdf", name=None):
        self.content, self.status_code = content, status
        self.headers = {"Content-Type": ctype}
        if name:
            self.headers["Content-Disposition"] = f"attachment; filename={name}"
        self.text = content.decode("latin-1")


class _Client:
    def __init__(self, answers):
        self.answers, self.urls = answers, []

    def get(self, url):
        self.urls.append(url)
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a


@pytest.fixture
def env(tmp_path):
    db = tmp_path / "data" / "tenders.db"
    db.parent.mkdir(parents=True)
    init_db(db, backup=False)
    conn = connect(db)
    C.ensure(conn)
    conn.execute("INSERT INTO tenders (tender_id, closing_date, first_seen_at, last_updated_at) VALUES ('T', datetime('now', '+3 days'), datetime('now'), datetime('now'))")
    conn.commit()
    cfg = SimpleNamespace(host="https://portal.example", db_path=db,
                          docs_dir=tmp_path / "data" / "docs")
    return conn, cfg


def _pages():
    return [("Date", C.parse_history(OPEN))]


def test_each_corrigendum_file_is_stored_as_its_own_document(env):
    conn, cfg = env
    client = _Client([_Resp(b"%PDF-1 a", name="DateCorrigendumNotice20.pdf"),
                      _Resp(b"%PDF-1 b"), _Resp(b"%PDF-1 c")])
    got = C.capture_documents(conn, client, cfg, "T", _pages())
    assert got == {"captured": 3, "failed": 0}
    assert all(u.startswith("https://portal.example/nicgep/") for u in client.urls)
    rows = conn.execute("SELECT section, status, download_url, stored_path FROM documents"
                        " ORDER BY section").fetchall()
    assert [r["section"] for r in rows] == ["Corrigendum: Date 1", "Corrigendum: Date 2",
                                            "Corrigendum: Date 3"]
    assert all(r["status"] == "captured" and r["download_url"] is None for r in rows)
    assert all((cfg.db_path.parent.parent / r["stored_path"]).exists() for r in rows)
    # Held files are not fetched again.
    again = _Client([])
    assert C.capture_documents(conn, again, cfg, "T", _pages()) == {"captured": 0, "failed": 0}
    assert again.urls == []


def test_a_failed_download_leaves_no_row_and_keeps_the_tender_due(env):
    conn, cfg = env
    client = _Client([RuntimeError("timeout"), _Resp(b"<html>session expired</html>",
                                                     ctype="text/html"),
                      _Resp(b"%PDF-1 ok")])
    got = C.capture_documents(conn, client, cfg, "T", _pages())
    assert got == {"captured": 1, "failed": 2}
    assert conn.execute("SELECT count(*) FROM documents").fetchone()[0] == 1
    C.store(conn, "T", "Date", C.parse_history(OPEN), now="2026-11-16T00:00:00")
    conn.execute("INSERT INTO tender_corrigenda_fetch VALUES ('T', datetime('now', '-2 hours'), 4)")
    assert C.missing_docs(conn, "T") == 2
    closing = conn.execute("SELECT closing_date FROM tenders").fetchone()[0]
    assert C.due(conn, "T", closing)
    # Not before the retry floor, though: that is what bounds it.
    conn.execute("UPDATE tender_corrigenda_fetch SET fetched_at=datetime('now', '-10 minutes')")
    assert not C.due(conn, "T", closing)


def test_a_corrigendum_listed_on_the_detail_page_but_not_stored_makes_history_due(env):
    conn, cfg = env
    C.store(conn, "T", "Date", C.parse_history(OPEN), now="2026-11-16T00:00:00")
    conn.execute("INSERT INTO tender_corrigenda_fetch VALUES ('T', datetime('now', '-5 minutes'), 4)")
    # All three documents held, so only the detail page's list can make it due.
    for r in C.parse_history(OPEN):
        if r["num"]:
            conn.execute("INSERT INTO documents (tender_id, filename, section, status)"
                         " VALUES ('T', ?, ?, 'captured')", (r["document"],
                                                            C.doc_section("Date", r["num"])))
    closing = conn.execute("SELECT closing_date FROM tenders").fetchone()[0]
    newest = C.parse_history(OPEN)[1]["title"]
    assert not C.due(conn, "T", closing, listed=[{"title": newest, "type": "Date"}])
    assert C.due(conn, "T", closing, listed=[{"title": "Date Extension IV", "type": "Date"}])


def test_a_closed_tender_is_not_retried_for_files_the_portal_no_longer_links(env):
    conn, cfg = env
    conn.execute("UPDATE tenders SET closing_date=datetime('now', '-2 days')")
    C.store(conn, "T", "Date", C.parse_history(OPEN), now="2026-11-16T00:00:00")
    conn.execute("INSERT INTO tender_corrigenda_fetch VALUES ('T', datetime('now', '-2 hours'), 4)")
    closing = conn.execute("SELECT closing_date FROM tenders").fetchone()[0]
    assert C.missing_docs(conn, "T") == 3
    assert not C.due(conn, "T", closing)
