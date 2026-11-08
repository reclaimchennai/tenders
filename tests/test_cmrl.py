"""Chennai Metro Rail: its website (cmrl.py) and the central portal (cppp.py)."""

from __future__ import annotations

from pathlib import Path

from tenders.cmrl import _date_order, _money, parse_awards, parse_nit_listing, ref_no

FIX = Path(__file__).parent / "fixtures"


def test_nit_cards_carry_post_id_dates_and_documents_by_heading():
    cards = {c["post_id"]: c for c in parse_nit_listing((FIX / "cmrl_nit_listing.html").read_text())}
    c = cards[11217]
    assert c["ref_no"] == "CMRL/CP/TDR-66-CON/2026"
    assert c["published_date"] == "2026-03-06" and c["closing_at"] == "2026-04-16T15:00:00"
    assert [d["kind"] for d in c["docs"]] == ["NIT Tender", "Corrigendum", "Corrigendum"]
    assert c["docs"][2]["url"].endswith("/2026/03/Corrigendum02.pdf")


def test_references_in_the_shapes_the_website_prints():
    assert ref_no("Tender No: CMRL/CON-31/MTC-TVR/2025 – “Design and Redevelopment") == "CMRL/CON-31/MTC-TVR/2025"
    assert ref_no("Bid No.GEM/2024/B/5762479-Consultancy assignment to update") == "GEM/2024/B/5762479"
    assert ref_no("CMRL/RS/34/2018.Tender for supply") == "CMRL/RS/34/2018"
    assert ref_no("TENDER NO. CMRL/PHASE II/SYS/ASA07/2021 TENDER ID: 2021_CMRL_654670_1") == "CMRL/PHASE II/SYS/ASA07/2021"
    assert ref_no("CMRL/CON/MHQ/IW-FW/2022 CONSTRUCTION OF CIVIL, INTERIOR") == "CMRL/CON/MHQ/IW-FW/2022"
    assert ref_no("CMRL/O&M/CIVIL MAINTENANCE/Plumbing/FMS -02/2026 “Facility Management, CMRL, including")\
        == "CMRL/O&M/CIVIL MAINTENANCE/Plumbing/FMS -02/2026"
    assert ref_no("ROLLING STOCK MAINTENANCE SERVICES TO CMRL") is None


def test_portal_and_website_references_pair_without_punctuation():
    from tenders.cmrl import ref_key
    assert ref_key("CMRL/PHASE-II/SYS/C3 E_M-07A/2026") == ref_key("CMRL/PHASE-II/SYS/C3-E&M-07A/2026")
    assert ref_key("CMRL / Track / O M / 2026") == ref_key("CMRL / Track / O&M / 2026")
    assert ref_key("ECV-03") is None


def test_amounts_in_crores_are_scaled_and_odd_grouping_kept():
    assert _money("Rs. 152 Crores") == 1_520_000_000
    assert _money("Amount: Rs. 173.31 Cr. Date:25-01-2010") == 1_733_100_000
    assert _money("INR 2293,88,00,000.00/- (Including Provisional Sum & Including GST)") == 22_938_800_000
    assert _money("4,18,6971/- (Exclude GST)") == 4_186_971


def test_date_order_is_read_from_each_table():
    assert _date_order(["1/10/2023", "1/25/2023"]) == "mdy"
    assert _date_order(["13/08/2026", "02/06/2026"]) == "dmy"


def test_awards_current_and_archive_layouts():
    cur = parse_awards((FIX / "cmrl_awarded.html").read_text(), "/awarded-tenders/")
    assert cur[0]["ref_no"] == "CMRL/CP/TDR-77-CMS/2026" and cur[0]["awarded_date"] == "2026-10-27"
    old = parse_awards((FIX / "cmrl_archive_awarded.html").read_text(), "/archive-awarded-tenders/")
    by_ref = {r["ref_no"]: r for r in old}
    # Month first in the 2023 table: 1/25/2023.
    assert by_ref["CMRL/P2-UG06/UI-RT01/2022"]["awarded_date"] == "2023-01-25"
    # The 4-column tables print the portal's tender id inside the cell.
    assert by_ref["CMRL/PHASE II/SYS/ARE03A/2021"]["tender_id"] == "2021_CMRL_662041_1"
    assert not any((r["work"] or "").lower().startswith("total") for r in old)


def _tenders_db(tmp_path):
    from tenders.db import connect, init_db
    path = tmp_path / "t.db"
    init_db(path)
    return connect(path)


def test_central_portal_rows_are_fenced_from_tntenders_queues(tmp_path):
    """Every tntenders work queue selects on detail_url or sp_token. A CPPP
    row keeps both NULL, so none of them can fetch it from the wrong host."""
    from tenders import cppp
    conn = _tenders_db(tmp_path)
    url = ("https://eprocure.gov.in/eprocure/app?component=%24DirectLink&page=FrontEndViewTender"
           "&service=direct&sp=SEjmzCKrOCf%2FTDPXBhGvSeg%3D%3D")
    new = cppp.record(conn, [{"tender_id": "2026_CMRL_933388_1", "title": "Balance works",
                              "reference_number": "CMRL/CP/TDR-78-CON/2026",
                              "organisation_chain": "Chennai Metro Rail Limited||CMD",
                              "published_raw": "06-Nov-2026 06:00 PM", "closing_raw": None,
                              "opening_raw": None, "detail_url": url}], now="2026-11-08T10:00:00")
    assert new == ["2026_CMRL_933388_1"]
    t = conn.execute("SELECT source, detail_url, sp_token FROM tenders").fetchone()
    assert tuple(t) == ("cppp", None, None)
    c = conn.execute("SELECT detail_url, sp_token FROM cppp_tenders").fetchone()
    assert c["detail_url"] == url and c["sp_token"]


def test_detail_capture_keeps_the_portal_it_came_from(tmp_path):
    from tenders.pipeline import _apply_fields
    conn = _tenders_db(tmp_path)
    conn.execute("INSERT INTO tenders (tender_id, source, first_seen_at, last_updated_at)"
                 " VALUES ('2026_CMRL_1_1', 'cppp', 'x', 'x'), ('2026_TN_1_1', 'csv', 'x', 'x')")
    for tid in ("2026_CMRL_1_1", "2026_TN_1_1"):
        _apply_fields(conn, tid, {"fields": {"Tender ID": tid}, "documents": [], "corrigenda": []}, "p")
    got = dict(conn.execute("SELECT tender_id, source FROM tenders").fetchall())
    assert got == {"2026_CMRL_1_1": "cppp", "2026_TN_1_1": "scraped"}


def test_status_and_award_urls_follow_the_portal():
    from tenders import cppp
    from tenders.config import load_config
    from tenders.enrich_awards import aoc_url
    from tenders.stage_summary import status_url
    cfg = cppp.config(load_config())
    assert cfg.app_path == "/eprocure/app" and load_config().app_path == "/nicgep/app"
    assert status_url(cfg.host, "S1", cfg.app_path).startswith("https://eprocure.gov.in/eprocure/app?")
    assert aoc_url("https://tntenders.gov.in", "S1").startswith("https://tntenders.gov.in/nicgep/app?")


def test_status_search_rows_are_recorded_fenced_and_not_as_listed(tmp_path):
    """History rows (closed tenders) go through the same fenced record, but
    do not count as currently listed, so they get one detail read, not one
    every 20 hours."""
    from tenders import cppp
    conn = _tenders_db(tmp_path)
    url = ("https://eprocure.gov.in/eprocure/app?component=%24DirectLink&page=FrontEndViewTender"
           "&service=direct&sp=SAbc%3D%3D")
    cppp.record(conn, [{"tender_id": "2021_CMRL_654670_1", "title": "Radio system",
                        "reference_number": "CMRL/PHASE II/SYS/ASA07/2021",
                        "organisation_chain": "Chennai Metro Rail Limited", "stage": "AOC",
                        "detail_url": url}], now="2026-11-08T10:00:00", listed=False)
    t = conn.execute("SELECT source, detail_url, sp_token FROM tenders").fetchone()
    assert tuple(t) == ("cppp", None, None)
    c = conn.execute("SELECT listed_at, sp_token FROM cppp_tenders").fetchone()
    assert c["listed_at"] is None and c["sp_token"]
    assert cppp.history_due(conn, cppp.ORGANISATION)
