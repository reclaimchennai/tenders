"""The full corrigendum history (corrigenda.py).

Both fixtures are real portal pages for 2026_MTC_668581_1, whose detail page
listed none of its thirteen deadline extensions: the "Published Corrigendum
Details" popup is the only place they appear. One page carries the date
corrigenda as one block each; the other carries the document corrigenda as one
table of rows. Missing either was a real bug while this was being written.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from tenders.corrigenda import ensure, history, history_links, parse_history, store

FIX = Path(__file__).parent / "fixtures"
DATES = (FIX / "corrigendum_history_dates.html").read_text()
DOCS = (FIX / "corrigendum_history_docs.html").read_text()


def test_every_date_corrigendum_and_the_original_dates_are_read():
    recs = parse_history(DATES)
    assert sorted(r["num"] for r in recs) == list(range(14))
    first = next(r for r in recs if r["num"] == 1)
    assert first["title"] == "Date Extension"
    assert first["description"] == "Pre-Bid meeting has been rescheduled"
    assert first["published_raw"] == "07-Mar-2026 03:13 PM"
    assert first["document"] == "FLMCDtExtn.pdf" and first["doc_size_kb"] == 360.49
    original = next(r for r in recs if r["num"] == 0)
    assert original["dates"]["Bid Submission End Date"] == "07-Apr-2026 04:00 PM"
    last = next(r for r in recs if r["num"] == 13)
    assert last["dates"]["Bid Opening Date"] == "07-Oct-2026 04:30 PM"


def test_document_corrigenda_are_read_from_their_table():
    recs = parse_history(DOCS)
    assert [r["num"] for r in recs] == [1, 2, 3, 4, 5, 6]
    assert recs[0]["title"] == "Addendum"
    assert recs[0]["document"] == "RevisedDepotLayout.pdf"
    assert recs[0]["published_raw"] == "09-Sep-2026 04:46 PM"
    assert all(r["dates"] == {} for r in recs)


def test_history_says_what_each_corrigendum_moved():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    ensure(conn)
    store(conn, "T", 0, parse_history(DATES), now="2026-10-08T00:00:00")
    store(conn, "T", 1, parse_history(DOCS), now="2026-10-08T00:00:00")
    rows = history(conn, "T")
    assert len([r for r in rows if r["num"] > 0]) == 19
    two = next(r for r in rows if r["kind"] == 0 and r["num"] == 2)
    assert two["changes"]["Bid Submission End Date"] == ("17-Apr-2026 04:00 PM",
                                                         "28-Apr-2026 04:00 PM")


def test_history_links_are_found_and_made_absolute():
    html = ('<a id="DirectLink_10" title="View Corrigendum History" '
            'href="/nicgep/app?component=%24DirectLink_10&amp;page=FrontEndTenderDetails&amp;sp=X">')
    assert history_links(html) == [
        "https://tntenders.gov.in/nicgep/app?component=%24DirectLink_10&page=FrontEndTenderDetails&sp=X"]


def test_cancellation_pages_are_read_by_header_not_position():
    """Cancellation and revocation pages add a "Corrigendum Reason" column;
    read by position, the reason landed in the published date."""
    recs = parse_history((FIX / "corrigendum_history_revocation.html").read_text())
    assert len(recs) == 1
    r = recs[0]
    assert r["title"] == "Revocation Corrigendum"
    assert r["reason"] == "Due to admistrative reasons/issues"
    assert r["published_raw"] == "15-Oct-2026 10:35 AM"
    assert r["document"] == "Letter.pdf" and r["doc_size_kb"] == 154.73


def test_a_revocation_is_not_a_cancellation():
    from tenders.parse_detail import cancellation, cancellation_revoked
    cancel = {"title": "Cancellation of Tender", "type": "Cancellation of Tender"}
    revoke = {"title": "Revocation Corrigendum", "type": "Admin Cancel Revocation Corrigendum"}
    date = {"title": "Date Extension_1", "type": "Date"}
    assert cancellation([cancel, date]) == cancel
    assert not cancellation_revoked([cancel, date])
    # The portal's own order for 2026_MTC_671364_1: revocation listed first.
    assert cancellation([revoke, cancel, date]) is None
    assert cancellation_revoked([revoke, cancel, date])
    assert cancellation([revoke]) is None
