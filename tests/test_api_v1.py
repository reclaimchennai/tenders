"""The public API (/api/v1) and the bulk export's file writer."""
import sqlite3

import pyarrow.parquet as pq
import pytest
from fastapi.testclient import TestClient

from tenders import bulk_export
from tenders.db import ThreadLocalReader, init_db

ORG = "Corporation of Chennai||Head Quarters,CoC"


@pytest.fixture()
def db(tmp_path):
    p = tmp_path / "t.db"
    init_db(p)
    c = sqlite3.connect(p)
    rows = [
        ("2026_CoC_729410_1", "S.P.D.C.No.B1/02064-1/2026 -Package -1", "Smart street Sardar Patel Road", 54713500.0),
        ("2026_CoC_729418_1", "SPDCNoB1/02064-2/2026/Pack/2", "Smart street Gandhi Nagar", 53364900.0),
        ("2026_CoC_730400_1", "W.D.C.No.D2/3311/2026", "Storm water drain desilting", None),
    ]
    for tid, ref, title, v in rows:
        c.execute("INSERT INTO tenders (tender_id, reference_number, title, organisation_chain,"
                  " tender_value_num, published_date, closing_date, status, raw_json, first_seen_at, last_updated_at)"
                  " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                  (tid, ref, title, ORG, v, "2026-11-24T11:00:00", "2099-12-09T15:00:00",
                   "detailed", '{"Tender Fee": "0.00"}', "2026-11-24", "2026-11-24"))
    c.execute("INSERT INTO documents (id, tender_id, filename, section, status, stored_path, byte_size)"
              " VALUES (1, '2026_CoC_729410_1', 'NIT.pdf', 'NIT Document', 'captured',"
              " 'data/docs/2026_CoC_729410_1/NIT.pdf', 2065)")
    c.execute("INSERT INTO documents (id, tender_id, filename, section, status)"
              " VALUES (2, '2026_CoC_729410_1', 'BOQ.xls', 'Work Item', 'lost')")
    c.execute("INSERT INTO doc_text (document_id, text, method, char_count) VALUES (1, 'bitumen 60/70', 'pdf_layer', 13)")
    c.commit()
    c.close()
    return p


@pytest.fixture()
def client(db, monkeypatch):
    import tenders.web.app as web_app
    monkeypatch.setattr(web_app, "_reader", ThreadLocalReader(db))
    return TestClient(web_app.app)


def test_a_tender_in_full_with_its_notice_and_documents(client):
    d = client.get("/api/v1/tenders/2026_CoC_729410_1").json()
    assert d["value_inr"] == 54713500.0 and d["status"] == "live"
    assert d["organisation"] == "Corporation of Chennai"
    assert d["published_together"]["count"] == 2
    held, lost = sorted(d["documents"], key=lambda x: x["document_id"])
    assert held["download_url"].endswith("/doc/1") and lost["download_url"] is None
    assert d["portal_fields"] == {"Tender Fee": "0.00"}
    # The page's own address with .json is the same object.
    assert client.get("/tender/2026_CoC_729410_1.json").json() == d


def test_list_pages_with_a_next_link_and_status_is_a_filter_value(client):
    r = client.get("/api/v1/tenders?limit=2&sort=published_desc")
    d = r.json()
    assert r.headers["access-control-allow-origin"] == "*"
    assert d["count"] == 3 and len(d["results"]) == 2 and "offset=2" in d["next"]
    # Every field of the row, not just the ones the search cards use.
    one = client.get("/api/v1/tenders?sort=value_desc&limit=1").json()["results"][0]
    assert one["value_inr"] == 54713500.0 and one["reference_number"].startswith("S.P.D.C")
    assert d["results"][0]["status"] in ("live", "upcoming", "closed", "awarded", "cancelled", "undated")
    assert d["next"].startswith("https://api.reclaim.city/tenders/v1/tenders?")
    last = client.get("/api/v1" + d["next"].split("/tenders/v1", 1)[1]).json()
    assert len(last["results"]) == 1 and last["next"] is None
    assert client.get("/api/v1/tenders?status=open").status_code == 422


def test_unknown_things_are_404_and_document_text_is_plain(client):
    assert client.get("/api/v1/tenders/nope").status_code == 404
    assert client.get("/api/v1/documents/1/text").text == "bitumen 60/70"
    assert client.get("/api/v1/documents/2/text").status_code == 404
    assert client.get("/bulk/v1/2026_CoC_729410_1/NIT.pdf").status_code == 404
    assert "api.reclaim.city/tenders/v1" in client.get("/llms.txt").text


def test_bulk_writer_types_and_document_links(db, tmp_path):
    c = sqlite3.connect(db)
    # A text column holding an integer, as SQLite allows.
    c.execute("UPDATE tenders SET pincode = 600003 WHERE tender_id='2026_CoC_729410_1'")
    c.commit()
    spec = next(t for t in bulk_export.TABLES if t["name"] == "documents")
    out, csv_out = tmp_path / "d.parquet", tmp_path / "d.csv.gz"
    sql = spec["sql"].format(cols=bulk_export._select(spec["cols"])) + " ORDER BY id"
    assert bulk_export._write(c, spec, sql, (), out, csv_out=csv_out) == 2
    t = pq.read_table(out).to_pylist()
    assert t[0]["url"].endswith("/doc/1") and t[0]["r2_key"] == "docs/2026_CoC_729410_1/NIT.pdf"
    assert t[1]["url"] is None and t[1]["r2_key"] is None
    assert "stored_path" not in t[0]
    spec = bulk_export.TABLES[0]
    sql = spec["sql"].format(cols=bulk_export._select(spec["cols"])) + " ORDER BY tender_id"
    assert bulk_export._write(c, spec, sql, (), tmp_path / "t.parquet", csv_out=None) == 3
    assert pq.read_table(tmp_path / "t.parquet").to_pylist()[0]["pincode"] == "600003"
