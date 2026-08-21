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
