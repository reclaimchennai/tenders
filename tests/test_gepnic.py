"""tntenders' JSON service (gepnic.py): the adapters, and the rule that only the
portal's own answer may mark a tender as read."""
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from tenders import gepnic
from tenders.db import init_db

FX = Path(__file__).parent / "fixtures"
HOST = "https://tntenders.gov.in"


def _fx(name):
    return json.loads((FX / name).read_text())


def test_detail_json_becomes_the_old_pages_fields_and_documents():
    p = gepnic.parsed_detail(_fx("gepnic_details_open.json"), HOST)
    f = p["fields"]
    # The labels raw_json has always held, which its readers query by name.
    assert f["Tender ID"] == "2026_TNADH_732896_1"
    assert f["Bid Submission End Date"] == "17-Dec-2026 03:00 PM"
    assert f["Tender Value in ₹"] == "9,18,579"
    assert f["EMD Amount in ₹"] == "9,186"
    assert f["Pincode"] == "636803" and f["No. of Covers"] == "2"
    assert f["Organisation Chain"].startswith("Tamil Nadu Adi Dravider")
    docs = {(d["filename"], d["section"]): d for d in p["documents"]}
    nit = docs[("Tendernotice_1.pdf", "NIT Document")]
    assert gepnic.is_doc_url(nit["download_url"]) and nit["declared_size"] == "95.04"
    # Work-item files come only as their section's zip.
    assert docs[("BOQ_879396.xls", "Work Item Documents")]["download_url"] is None
    bundle = docs[("Work_Item_Documents.zip", "Work Item Documents")]
    q = gepnic.parse_doc_url(bundle["download_url"])
    assert q["zip"] == "1" and q["wid"] == "aHe05zpSfDiE42oahRNCJA"


def test_corrigenda_keep_their_type_so_cancellation_is_read_as_before():
    from tenders.parse_detail import cancellation
    p = gepnic.parsed_detail(_fx("gepnic_details_corrigenda.json"), HOST)
    assert [c["type"] for c in p["corrigenda"]] == ["Date", "Technical Bid"]
    assert cancellation(p["corrigenda"]) is None
    assert p["fields"]["Bid Submission End Date"] == "16-Dec-2026 03:00 PM"


def test_summary_json_becomes_parse_summary():
    s = gepnic.parsed_summary(_fx("gepnic_summary_awarded.json"), HOST)
    assert s["tender_id"] == "2024_CoC_515312_1"
    bids = {b["bid_number"]: b for b in s["bids"]}
    assert bids["1226248"]["status"] == "Accepted-AOC" and bids["1226248"]["remarks"] == "L1"
    fin = {b["bid_number"]: b for b in s["financial_evaluation"]}
    assert fin["1226248"]["value"] == "48,99,510.00" and fin["1226248"]["rank"] == "L1"
    assert s["awarded"] == [{"bid_number": "1226248", "bidder": "K DURVASALU",
                             "currency": "INR", "awarded_value": "4,899,510"}]
    # The old page's spelling, which web/blog_scams.py reads.
    assert "Updated on" in s["stages"]["finance_evaluation"]
    names = [d["name"] for d in s["documents"]]
    assert "BOQ Comparative Chart" in names and "1.pdf" in names


def test_an_unopened_tender_has_no_summary():
    assert gepnic.parsed_summary(_fx("gepnic_summary_unopened.json"), HOST) is None


def test_old_tokens_and_new_ids_are_told_apart():
    assert gepnic.is_work_item_id("aHe05zpSfDiE42oahRNCJA")
    assert not gepnic.is_work_item_id("SLibWuNxoM22xGuTlpHUCfA==")
    assert not gepnic.is_work_item_id(None)


def test_a_listing_row_carries_its_work_item_id():
    item = _fx("gepnic_details_open.json")["tenderDetails"]
    row = gepnic.list_row({**item, "publishDate": "07-Dec-2026 10:00 AM",
                           "tenderValue": "9,18,579", "showTenderValue": "true"}, HOST)
    assert row["work_item_id"] == "aHe05zpSfDiE42oahRNCJA"
    assert gepnic.work_item_from_url(row["detail_url"]) == "aHe05zpSfDiE42oahRNCJA"
    from tenders.parse_listing import sp_token
    assert sp_token(row["detail_url"]) is None   # record_row falls back to work_item_id


class _Resp:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body
        self.text = json.dumps(body)
        self.content = self.text.encode()
        self.headers = {}

    def json(self):
        return self._body


class _Client:
    """Answers every POST with ``answer``; captcha and token requests succeed."""

    def __init__(self, answer):
        self.answer = answer
        self.cfg = SimpleNamespace(host=HOST, raw={"site": {"host": HOST}})

    def get(self, url, **kw):
        if url.endswith("/home/getToken"):
            r = _Resp(200, None)
            r.text = "Server is up"
            return r
        r = _Resp(200, None)
        r.content = b"\x89PNG fake"
        return r

    def post(self, url, json=None, **kw):
        return self.answer(url, json)


def test_a_failed_summary_request_is_an_error_not_no_summary(monkeypatch):
    from tenders import stage_summary
    cfg = SimpleNamespace(host=HOST)
    client = _Client(lambda url, body: _Resp(500, {"error-details": "An unexpected error"}))
    res = stage_summary._fetch_one_api(client, cfg, "2024_CoC_515312_1",
                                       "3rsqgBInQUevUrmnkoseTw", documents=False)
    assert "error" in res and "summary" not in res
    # A summary of another tender is not this one's.
    other = _fx("gepnic_summary_awarded.json")
    client = _Client(lambda url, body: _Resp(200, other))
    res = stage_summary._fetch_one_api(client, cfg, "2024_CoC_999999_1",
                                       "3rsqgBInQUevUrmnkoseTw", documents=False)
    assert "error" in res


def test_a_failed_award_probe_leaves_the_tender_queued(tmp_path):
    from tenders import enrich_awards
    db = tmp_path / "t.db"
    init_db(db)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    conn.execute("INSERT INTO tenders (tender_id, first_seen_at, last_updated_at, sp_token)"
                 " VALUES ('2024_CoC_515312_1', 'x', 'x', '3rsqgBInQUevUrmnkoseTw')")
    conn.commit()
    cfg = SimpleNamespace(host=HOST, docs_dir=tmp_path / "docs")
    client = _Client(lambda url, body: _Resp(403, {"error": "Forbidden"}))
    res = enrich_awards.probe_tender_api(conn, client, cfg, "2024_CoC_515312_1",
                                         "3rsqgBInQUevUrmnkoseTw")
    assert res.get("error")
    assert conn.execute("SELECT award_probed_at FROM tenders").fetchone()[0] is None
    # The portal saying "no award" is an answer, and is stamped.
    empty = {"tenderDetails": {"tenderId": "2024_CoC_515312_1"}, "bidsAocList": None, "bidsList": []}
    client = _Client(lambda url, body: _Resp(200, empty))
    res = enrich_awards.probe_tender_api(conn, client, cfg, "2024_CoC_515312_1",
                                         "3rsqgBInQUevUrmnkoseTw")
    assert res == {"tender_id": "2024_CoC_515312_1", "award": False}
    assert conn.execute("SELECT award_probed_at FROM tenders").fetchone()[0] is not None


def test_find_falls_back_to_the_active_list():
    # The status search does not list every open tender; the active list does.
    def answer(url, body):
        if url.endswith("/rightmenu/tender-status-list"):
            return _Resp(200, {"tenderDetailsDto": [], "tendersCount": 0})
        return _Resp(200, {"tenderDetailListDto": [
            {"id": "o90c1AIrd4CWARPxHIs32w", "tenderId": "2026_TCMPF_730904_1"}]})
    api = gepnic.Api(_Client(answer))
    api._captcha = lambda: ("data:", "abcdef")
    assert api.find("2026_TCMPF_730904_1")["id"] == "o90c1AIrd4CWARPxHIs32w"


def test_a_portal_error_leaves_a_new_tender_queued(tmp_path):
    from tenders import pipeline
    db = tmp_path / "t.db"
    init_db(db)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    conn.execute("INSERT INTO tenders (tender_id, first_seen_at, last_updated_at, status, work_item_id)"
                 " VALUES ('2026_TNADH_732896_1', 'x', 'x', 'discovered', 'aHe05zpSfDiE42oahRNCJA')")
    conn.commit()
    cfg = SimpleNamespace(host=HOST)
    client = _Client(lambda url, body: _Resp(503, {"error": "Service Unavailable"}))
    res = pipeline.fetch_and_store_detail(conn, client, cfg, "2026_TNADH_732896_1", None)
    assert res["ok"] is False
    row = conn.execute("SELECT status, detail_read_at FROM tenders").fetchone()
    assert tuple(row) == ("discovered", None)
