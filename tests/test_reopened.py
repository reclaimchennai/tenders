"""Closed tenders get reopened; the page we hold must not keep saying closed.

2026_MTC_671364_1 closed on 13 Oct 2026, was cancelled, had the cancellation
revoked and its deadline moved to 3 Nov. The corrigendum listing gave us the
new deadline but the tender page was never re-read, because it already had
corrigenda on record.
"""

from __future__ import annotations

import json

from tenders.db import connect, init_db
from tenders.latest_active import stale_pages


def _tender(conn, tid, closing, page_close, updated="2026-10-01T00:00:00+00:00"):
    conn.execute(
        "INSERT INTO tenders (tender_id, status, detail_url, closing_date, raw_json,"
        " first_seen_at, last_updated_at, detail_read_at)"
        " VALUES (?, 'detailed', 'u', ?, ?, ?, ?, ?)",
        (tid, closing, json.dumps({"Bid Submission End Date": page_close}), updated, updated,
         updated))


def test_a_moved_deadline_queues_a_reread(tmp_path):
    db = tmp_path / "t.db"
    init_db(db)
    conn = connect(db)
    _tender(conn, "reopened", "2099-11-03T17:00:00", "13-Oct-2026 05:00 PM")
    _tender(conn, "same", "2099-11-03T17:00:00", "03-Nov-2099 05:00 PM")
    # Re-read an hour ago and still different: a standing mismatch, not news.
    _tender(conn, "just_read", "2099-11-03T17:00:00", "13-Oct-2026 05:00 PM",
            updated="2999-01-01T00:00:00+00:00")
    conn.commit()
    assert [t for t, _ in stale_pages(conn)] == ["reopened"]
