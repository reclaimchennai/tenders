"""The tender's full lifecycle record — bids, evaluation committees, award.

This is the surface two viral claims in August 2026 were argued from and that
this archive could not check, because it did not hold it. The fixture is a real
Tender Summary Reports page for 2026_WRD_686373_1, captured 21-Aug-2026.

The risk here is not a parse failure — that is loud. It is a parse that
succeeds and quietly reports the wrong bidder, the wrong rank, or an award that
does not exist, on a page whose whole purpose is to say who got public money.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from tenders.db import init_db
from tenders.stage_summary import (
    SECTIONS,
    merge_bids,
    parse_summary,
    split_document,
    status_url,
    store_summary,
    summary_link,
)

FIXTURE = Path(__file__).parent / "fixtures" / "tender_status_summary.html"


@pytest.fixture(scope="module")
def summary() -> dict:
    return parse_summary(FIXTURE.read_text())


def test_the_tender_is_identified(summary):
    assert summary["tender_id"] == "2026_WRD_686373_1"
    assert summary["reference_number"] == "01/2026-2027/GWSD - IV"
    assert summary["title"] == "Maintenance of SRG ARG Chennai"


def test_every_bidder_is_recorded_with_its_verdict(summary):
    """Who bid, and what the department said about each — the whole point."""
    bids = {b["bid_number"]: b for b in summary["bids"]}
    assert set(bids) == {"1692891", "1693177"}
    won = bids["1692891"]
    assert won["bidder"] == "Palani"
    assert won["status"] == "Accepted-AOC"
    assert won["remarks"] == "Lowest bidder"
    assert won["submitted_at"] == "31-Jul-2026 09:55 AM"
    lost = bids["1693177"]
    assert lost["status"] == "Rejected-AOC"
    assert lost["remarks"] == "Excess bidder"


def test_the_status_timestamp_is_kept_separate_from_the_submission(summary):
    """They answer different questions and are routinely months apart.

    "Status Updated On" is when a verdict was *entered*, not when the decision
    was taken — a distinction two public arguments turned on. Collapsing them
    into one date would destroy the ability to say so.
    """
    b = summary["bids"][0]
    assert b["submitted_at"] == "31-Jul-2026 09:55 AM"
    assert b["status_updated_at"] == "12-Aug-2026 04:31 PM"
    assert b["submitted_at"] != b["status_updated_at"]


def test_financial_ranks_and_values(summary):
    fin = {f["bid_number"]: f for f in summary["financial_evaluation"]}
    assert fin["1692891"]["rank"] == "L1"
    assert fin["1692891"]["value"] == "45572.99"
    assert fin["1693177"]["rank"] == "L2"


def test_the_award_names_a_winner_and_an_amount(summary):
    assert summary["awarded"] == [{
        "bid_number": "1692891", "bidder": "Palani",
        "currency": "INR", "awarded_value": "45,458.49"}]


def test_evaluation_committees_are_captured_by_name(summary):
    """Who judged is as much of the record as who won, and it exists nowhere
    else in this archive."""
    tech = summary["stages"]["technical_evaluation"]
    assert tech["Committee Chairperson/Co-ordinator Name"] == \
        "Assistant Executive Engineer GWSDN 4"
    assert "Anupriya" in tech["Committee Members"]
    assert tech["Updated By"] == "Selvan S"


def test_the_aoc_block_is_captured(summary):
    aoc = summary["stages"]["aoc"]
    assert aoc["Contract Date"] == "12-Aug-2026"
    assert aoc["Total Contract Value"] == "INR 45,458.49"
    assert aoc["Work Completion Period in days"] == "201"


def test_stage_documents_are_found_and_bid_numbers_are_not(summary):
    """Each bid row also links to itself under link text that is just the bid
    number. Treating those as documents queued two dead downloads per tender."""
    names = {d["name"] for d in summary["documents"]}
    assert names == {"finance_825092.pdf", "techsummary_825092.pdf",
                     "finsummary_825092.pdf", "aocchennaisrg.pdf",
                     "BOQ Comparative Chart"}
    assert not any(n.isdigit() for n in names)


def test_document_sizes_are_split_off_the_name():
    assert split_document("aoc.pdf ( 457.00 KB )") == ("aoc.pdf", 457.0)
    assert split_document("plain.pdf") == ("plain.pdf", None)
    assert split_document("") == (None, None)


# ---------------------------------------------------------------------------
# Merging the three bid lists
# ---------------------------------------------------------------------------

def test_the_three_lists_merge_onto_one_row_per_bid(summary):
    rows = {r["bid_number"]: r for r in merge_bids(summary)}
    assert len(rows) == 2
    won = rows["1692891"]
    assert won["status"] == "Accepted-AOC"        # from Bids List
    assert won["rank"] == "L1"                    # from Financial Evaluation
    assert won["value_num"] == pytest.approx(45572.99)
    assert won["awarded_value_num"] == pytest.approx(45458.49)   # from Awarded
    assert won["currency"] == "INR"


def test_a_bid_missing_from_the_later_lists_still_gets_a_row():
    """Rejected at the technical stage, a bid appears in the Bids List alone.
    Dropping it would understate how many firms competed."""
    rows = merge_bids({"bids": [{"bid_number": "9", "bidder": "Excluded Co",
                                "status": "Rejected-Technical"}],
                       "financial_evaluation": [], "awarded": []})
    assert rows == [{"bid_number": "9", "bidder": "Excluded Co",
                     "status": "Rejected-Technical", "submitted_at": None,
                     "remarks": None, "status_updated_at": None}]


def test_an_unparseable_amount_is_null_not_zero():
    """A contract recorded as zero rupees is a claim; a blank is not."""
    rows = merge_bids({"bids": [], "awarded": [],
                       "financial_evaluation": [
                           {"bid_number": "1", "value": "NA", "rank": "L1"}]})
    assert rows[0]["value_num"] is None


# ---------------------------------------------------------------------------
# Absent sections
# ---------------------------------------------------------------------------

def test_a_tender_with_no_stages_yields_no_invented_ones():
    """A tender still in evaluation has no AOC. Manufacturing an empty one
    would let a template imply a contract that does not exist."""
    empty = parse_summary("<html><body><table><tr><td>nothing</td></tr></table></body></html>")
    assert empty["stages"] == {}
    assert empty["bids"] == [] and empty["awarded"] == []


def test_summary_link_is_absent_when_the_tender_has_no_summary():
    assert summary_link("<html><a href='/x?page=Home'>home</a></html>") is None
    assert summary_link(
        "<a href='/nicgep/app?component=%24DirectLink_0&page=WebTenderStatus'>x</a>"
    ) is not None


def test_status_url_is_built_from_the_token_we_already_store():
    """The whole approach depends on this: the sp token in the status-list row
    link is the same opaque tender key already in tenders.sp_token, so no
    captcha-gated search is needed to reach the summary."""
    url = status_url("https://host", "Sx1QYc+GEj/DT4==")
    assert "page=WebTenderStatusLists" in url
    assert "sp=Sx1QYc%2BGEj%2FDT4%3D%3D" in url, "the token must be URL-encoded"


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------

@pytest.fixture()
def conn(tmp_path):
    db = tmp_path / "t.db"
    init_db(db)
    c = sqlite3.connect(db)
    c.row_factory = sqlite3.Row
    c.execute("INSERT INTO tenders (tender_id, title, status, source,"
              " first_seen_at, last_updated_at) VALUES ('2026_WRD_686373_1','T',"
              " 'detailed','scraped','2026-01-01T00:00:00+00:00','2026-01-01T00:00:00+00:00')")
    c.commit()
    yield c
    c.close()


def test_bids_are_stored_and_queryable_by_bidder(conn, summary):
    n = store_summary(conn, "2026_WRD_686373_1", summary, now="2026-08-21T00:00:00+00:00")
    assert n == 2
    row = conn.execute(
        "SELECT * FROM tender_bids WHERE bidder='Palani'").fetchone()
    assert row["rank"] == "L1"
    assert row["awarded_value_num"] == pytest.approx(45458.49)


def test_re_reading_updates_in_place_and_keeps_first_seen(conn, summary):
    """A status that moves — Rejected-Technical becoming Accepted-AOC — is the
    movement worth watching, and first_seen_at is when this archive first saw
    the bid, which a delete-and-reinsert would lose."""
    store_summary(conn, "2026_WRD_686373_1", summary, now="2026-08-01T00:00:00+00:00")
    changed = dict(summary)
    changed["bids"] = [dict(b) for b in summary["bids"]]
    changed["bids"][1]["status"] = "Accepted-AOC"
    store_summary(conn, "2026_WRD_686373_1", changed, now="2026-09-01T00:00:00+00:00")
    row = conn.execute("SELECT * FROM tender_bids WHERE bid_number='1693177'").fetchone()
    assert row["status"] == "Accepted-AOC"
    assert row["first_seen_at"] == "2026-08-01T00:00:00+00:00"
    assert row["last_updated_at"] == "2026-09-01T00:00:00+00:00"
    assert conn.execute("SELECT count(*) FROM tender_bids").fetchone()[0] == 2


def test_the_summary_is_kept_verbatim_alongside_the_rows(conn, summary):
    """The evaluation sections are free text with no fixed shape; normalising
    them into columns would lose whatever the next department writes."""
    import json
    store_summary(conn, "2026_WRD_686373_1", summary, now="2026-08-21T00:00:00+00:00")
    stored = conn.execute(
        "SELECT stage_summary_json, stage_summary_at FROM tenders").fetchone()
    assert json.loads(stored["stage_summary_json"])["stages"]["aoc"]["Contract Date"]
    assert stored["stage_summary_at"] == "2026-08-21T00:00:00+00:00"


def test_every_section_the_portal_emits_has_a_home():
    """A caption with no key is a section silently thrown away."""
    assert set(SECTIONS.values()) == {
        "bids", "bid_opening", "technical_evaluation", "financial_evaluation",
        "finance_evaluation", "aoc", "awarded"}


# ---------------------------------------------------------------------------
# The BOQ comparative chart
#
# The chart is published when financial bids are opened; the page's own
# Financial Evaluation section appears later. For a tender mid-evaluation the
# workbook is the only place the ranking exists — measured on the THAIMAMAN
# gold-ring tender, where eleven jewellers all sat at "Admitted-Finance" with
# no rank on the page while the chart already gave L1..L11.
# ---------------------------------------------------------------------------

def _chart_workbook(rows):
    """A workbook shaped like the portal's, written by openpyxl."""
    import io

    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "BOQ Summary"
    ws.append(["BOQ Summary Details\nTender ID: X"])
    ws.append(["Sheet Name", "Sl.No", "Bidder Name", "Amount", "Bid Rank"])
    for i, (name, amount, rank) in enumerate(rows, start=1):
        ws.append(["BoQ1", float(i), name, amount, rank])
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def test_the_chart_yields_bidder_rank_and_amount():
    from tenders.stage_summary import parse_comparative_chart

    rows = parse_comparative_chart(_chart_workbook([
        ("JOYALUKKAS INDIA LIMITED (BID ID -1717562)", 0.01, "L1"),
        ("GRT JEWELLERS INDIA PVT LTD (BID ID -1713773)", 410.97, "L2"),
    ]))
    assert rows == [
        {"bid_number": "1717562", "bidder": "JOYALUKKAS INDIA LIMITED",
         "value_num": 0.01, "rank": "L1"},
        {"bid_number": "1713773", "bidder": "GRT JEWELLERS INDIA PVT LTD",
         "value_num": 410.97, "rank": "L2"},
    ]


def test_a_one_paise_quote_survives_as_itself():
    """0.01 is a real quote and the most newsworthy number on that tender.
    Anything that rounds it, or treats a falsy amount as missing, erases it."""
    from tenders.stage_summary import parse_comparative_chart

    rows = parse_comparative_chart(_chart_workbook([("X (BID ID -1)", 0.01, "L1")]))
    assert rows[0]["value_num"] == 0.01


def test_the_serial_number_is_not_mistaken_for_the_amount():
    """The Sl.No column is numeric too, and sits left of the amount."""
    from tenders.stage_summary import parse_comparative_chart

    rows = parse_comparative_chart(_chart_workbook([
        ("A (BID ID -11)", 5.0, "L1"), ("B (BID ID -12)", 6.0, "L2")]))
    assert [r["value_num"] for r in rows] == [5.0, 6.0]


def test_the_chart_fills_ranks_without_overwriting_the_page(conn, summary):
    """The page is the portal's final word; the chart is the earliest sighting
    of the same fact. Where both exist they agree, so the page wins."""
    from tenders.stage_summary import apply_chart

    store_summary(conn, "2026_WRD_686373_1", summary, now="2026-08-21T00:00:00+00:00")
    apply_chart(conn, "2026_WRD_686373_1",
                [{"bid_number": "1692891", "bidder": "Palani",
                  "value_num": 999.0, "rank": "L9"}],
                now="2026-08-22T00:00:00+00:00")
    row = conn.execute("SELECT rank, value_num FROM tender_bids"
                       " WHERE bid_number='1692891'").fetchone()
    assert row["rank"] == "L1", "the page's rank must not be overwritten"
    assert row["value_num"] == pytest.approx(45572.99)


def test_the_chart_can_rank_a_bid_the_page_has_not_ranked(conn):
    """The case that matters: the page lists the bidder but gives no rank."""
    from tenders.stage_summary import apply_chart

    store_summary(conn, "2026_WRD_686373_1",
                  {"bids": [{"bid_number": "7", "bidder": "Waiting Co",
                             "status": "Admitted-Finance"}],
                   "financial_evaluation": [], "awarded": [], "stages": {}},
                  now="2026-08-21T00:00:00+00:00")
    apply_chart(conn, "2026_WRD_686373_1",
                [{"bid_number": "7", "bidder": "Waiting Co",
                  "value_num": 0.01, "rank": "L1"}],
                now="2026-08-21T00:00:00+00:00")
    row = conn.execute("SELECT rank, value_num, status FROM tender_bids"
                       " WHERE bid_number='7'").fetchone()
    assert row["rank"] == "L1" and row["value_num"] == 0.01
    assert row["status"] == "Admitted-Finance", "the page's status is untouched"


def test_the_extension_comes_from_the_bytes_not_a_guess():
    """"BOQ Comparative Chart" is a label with no filename. Assuming .pdf put
    an Excel workbook on disk named .pdf, which the viewer then refused to
    preview because it keys off the extension."""
    from tenders.stage_summary import _extension_for

    assert _extension_for(b"PK\x03\x04zip") == ".xlsx"
    assert _extension_for(b"%PDF-1.7") == ".pdf"
    assert _extension_for(b"\xd0\xcf\x11\xe0ole2") == ".xls"
    assert _extension_for(b"unknown") == ".pdf"


def test_a_tender_holding_both_chart_names_still_stores_its_bids(conn, summary, tmp_path):
    """2026_DBCW_698548_1 (the school bicycles) held "BOQ Comparative Chart"
    and "BOQ Comparative Chart.xlsx" in the same section. Renaming the first
    onto the second broke the unique key and rolled back the tender's bids on
    every sweep."""
    from types import SimpleNamespace

    from tenders.stage_summary import STAGE_SECTION, _store_result
    tid = "2026_WRD_686373_1"
    for fn in ("BOQ Comparative Chart", "BOQ Comparative Chart.xlsx"):
        conn.execute("INSERT INTO documents (tender_id, filename, section, status, source)"
                     " VALUES (?, ?, ?, 'pending', 'scraped')", (tid, fn, STAGE_SECTION))
    conn.commit()
    import io

    from openpyxl import Workbook
    buf = io.BytesIO()
    Workbook().save(buf)
    cfg = SimpleNamespace(docs_dir=tmp_path / "docs", db_path=tmp_path / "t.db")
    counts = _store_result(conn, cfg, {"tender_id": tid, "summary": summary,
                                       "blobs": [("BOQ Comparative Chart", buf.getvalue(), None)]},
                           now="2026-11-13T00:00:00+00:00", progress=lambda m: None)
    assert counts["bids"] == 2 and counts["documents"] == 1
    assert conn.execute("SELECT count(*) FROM tender_bids WHERE tender_id=?", (tid,)).fetchone()[0] == 2


def test_only_a_genuine_status_page_can_say_no_summary():
    """2026-12-02: the portal answered every status page with a 200 maintenance
    announcement, and 14,507 tenders were stamped as read with no summary."""
    from types import SimpleNamespace

    from tenders.stage_summary import fetch_summary
    fixtures = Path(__file__).parent / "fixtures"
    cfg = SimpleNamespace(host="https://tntenders.gov.in", app_path="/nicgep/app")

    class Client:
        def __init__(self, page):
            self.page = page

        def get(self, url):
            return SimpleNamespace(status_code=200, url=url,
                                   text=(fixtures / self.page).read_text(errors="replace"))

    for page in ("portal_maintenance.html", "portal_session_expired.html", "detail_active.html"):
        with pytest.raises(RuntimeError, match="not a status page"):
            fetch_summary(Client(page), cfg, "tok")
    # A genuine status page with no summary link is still an answer.
    html, status = fetch_summary(Client("status_list_cancelled.html"), cfg, "tok")
    assert html is None and status
