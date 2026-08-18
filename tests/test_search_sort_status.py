"""Status filter and sort order on /browse.

The status filter's danger is not that it fails, it is that it disagrees with
the pill on the card it selected. dashboard.tender_state decides what a tender
*is*; search.STATUS_FILTERS decides what a search *returns*. If those two drift
the archive filters to "Cancelled" and shows a row labelled "Awarded", and a
reader has no way to tell which one the site believes.
"""

from __future__ import annotations

import sqlite3

import pytest

from tenders.db import init_db
from tenders.web.dashboard import tender_state
from tenders.web.search import (
    DEFAULT_SORT,
    SORTS,
    SORT_LABELS,
    STATUS_FILTERS,
    STATUS_LABELS,
    search_tenders_advanced,
)

# Comfortably outside the 5.5-hour IST/UTC window so the fixtures cannot be
# mislabelled by the timezone correction itself.
PAST = "2020-01-01T10:00:00"
FUTURE = "2099-01-01T10:00:00"


@pytest.fixture()
def conn(tmp_path):
    db = tmp_path / "t.db"
    init_db(db)
    c = sqlite3.connect(db)
    c.row_factory = sqlite3.Row
    yield c
    c.close()


def add(c, tid, *, title="T", closing=None, published=PAST,
        cancelled=None, awarded=None, value=None):
    c.execute(
        "INSERT INTO tenders (tender_id, title, status, source, closing_date,"
        " published_date, cancelled_at, awarded_at, tender_value_num,"
        " first_seen_at, last_updated_at) VALUES (?,?,'detailed','scraped',"
        " ?,?,?,?,?,'2026-01-01T00:00:00+00:00','2026-01-01T00:00:00+00:00')",
        (tid, title, closing, published, cancelled, awarded, value))
    c.commit()


def ids(c, **kw):
    rows, _ = search_tenders_advanced(c, None, limit=50, **kw)
    return [r["tender_id"] for r in rows]


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------

def test_each_status_selects_only_its_own(conn):
    add(conn, "LIVE", closing=FUTURE)
    add(conn, "UPCOMING", closing=FUTURE, published=FUTURE)
    add(conn, "CLOSED", closing=PAST)
    add(conn, "AWARDED", closing=PAST, awarded="2026-02-02T00:00:00+00:00")
    add(conn, "CANCELLED", closing=FUTURE, cancelled="2026-02-02T00:00:00+00:00")
    add(conn, "UNDATED", closing=None)

    assert ids(conn, status=["live"]) == ["LIVE"]
    assert ids(conn, status=["upcoming"]) == ["UPCOMING"]
    assert ids(conn, status=["closed"]) == ["CLOSED"]
    assert ids(conn, status=["awarded"]) == ["AWARDED"]
    assert ids(conn, status=["cancelled"]) == ["CANCELLED"]
    assert ids(conn, status=["undated"]) == ["UNDATED"]


def test_the_filter_agrees_with_the_pill_the_card_will_show(conn):
    """The regression that matters: SQL and tender_state must not drift.

    Both are asked about the same six tenders and must reach the same verdict,
    including the two precedence rules — cancelled outranks an award, and an
    award outranks a closing date still in the future.
    """
    cases = [
        ("LIVE", dict(closing=FUTURE), "live", "Live"),
        ("UPCOMING", dict(closing=FUTURE, published=FUTURE), "upcoming", "Not yet open"),
        ("CLOSED", dict(closing=PAST), "closed", "Closed"),
        ("AWARDED_FUTURE", dict(closing=FUTURE, awarded="2026-02-02T00:00:00+00:00"),
         "awarded", "Awarded"),
        ("CANCELLED_AWARDED", dict(closing=FUTURE, cancelled="2026-02-02T00:00:00+00:00",
                                   awarded="2026-02-02T00:00:00+00:00"),
         "cancelled", "Cancelled"),
        ("UNDATED", dict(closing=None), "undated", "No dates"),
    ]
    for tid, kw, status, _label in cases:
        add(conn, tid, **kw)

    css_for = {v: css for v, _lbl, css in STATUS_LABELS}
    for tid, kw, status, label in cases:
        assert ids(conn, status=[status]) == [tid], f"{tid} not selected by {status}"
        pill = tender_state(kw.get("closing"), kw.get("published", PAST),
                            kw.get("cancelled"), kw.get("awarded"))
        assert pill["label"] == label, f"{tid} pill says {pill['label']}"
        assert pill["css"] == css_for[status], (
            f"{tid}: filter chip paints {css_for[status]}, card paints {pill['css']}")


def test_closing_today_is_still_live(conn):
    """tender_state gives a tender closing within 24h an amber "Closing today"
    pill. That is a sub-case of live, not a seventh status — a bidder can still
    bid — so the filter must return it."""
    from datetime import datetime, timedelta, timezone

    soon = (datetime.now(timezone.utc) + timedelta(hours=8)).strftime("%Y-%m-%dT%H:%M:%S")
    add(conn, "SOON", closing=soon)
    assert tender_state(soon, PAST, None, None)["label"] == "Closing today"
    assert ids(conn, status=["live"]) == ["SOON"]


def test_statuses_or_within_the_field(conn):
    add(conn, "LIVE", closing=FUTURE)
    add(conn, "CANCELLED", closing=FUTURE, cancelled="2026-02-02T00:00:00+00:00")
    add(conn, "CLOSED", closing=PAST)
    assert sorted(ids(conn, status=["live", "cancelled"])) == ["CANCELLED", "LIVE"]


def test_no_status_means_every_status(conn):
    add(conn, "A", closing=FUTURE)
    add(conn, "B", closing=PAST)
    assert sorted(ids(conn, status=[])) == ["A", "B"]


def test_an_unknown_status_is_ignored_not_an_error(conn):
    """These arrive from shared links; a stale value must degrade, not 500."""
    add(conn, "A", closing=FUTURE)
    assert ids(conn, status=["nonsense"]) == ["A"]


def test_every_bucket_is_reachable_from_the_ui(conn):
    """A filter with no chip cannot be used; a chip with no filter 500s."""
    assert {v for v, _l, _c in STATUS_LABELS} == set(STATUS_FILTERS)


# ---------------------------------------------------------------------------
# Sort
# ---------------------------------------------------------------------------

def test_value_sorts_both_ways_with_nulls_last(conn):
    add(conn, "MID", value=500)
    add(conn, "HIGH", value=900)
    add(conn, "NONE", value=None)
    add(conn, "LOW", value=100)
    assert ids(conn, sort="value_desc") == ["HIGH", "MID", "LOW", "NONE"]
    assert ids(conn, sort="value_asc") == ["LOW", "MID", "HIGH", "NONE"]


def test_name_sorts_case_insensitively(conn):
    add(conn, "B", title="banana")
    add(conn, "A", title="Apple")
    add(conn, "C", title="Cherry")
    assert ids(conn, sort="name_asc") == ["A", "B", "C"]
    assert ids(conn, sort="name_desc") == ["C", "B", "A"]


def test_closing_date_sorts_both_ways(conn):
    add(conn, "OLD", closing="2021-01-01T10:00:00")
    add(conn, "NEW", closing="2031-01-01T10:00:00")
    assert ids(conn, sort="closing_asc") == ["OLD", "NEW"]
    assert ids(conn, sort="closing_desc") == ["NEW", "OLD"]


def test_a_sort_is_total_so_paging_cannot_lose_a_row(conn):
    """Ties are the reason paging goes lossy: with an incomplete order the
    sequence within a tie is whatever the plan emits, so an insert shifts rows
    under the offset and a page is skipped. Every sort ends in tender_id."""
    for i in range(6):
        add(conn, f"T{i}", value=None, closing=None, title="same")
    for key in SORTS:
        first, _ = search_tenders_advanced(conn, None, sort=key, limit=3, offset=0)
        second, _ = search_tenders_advanced(conn, None, sort=key, limit=3, offset=3)
        seen = [r["tender_id"] for r in first] + [r["tender_id"] for r in second]
        assert sorted(seen) == [f"T{i}" for i in range(6)], f"{key} lost or repeated a row"


def test_an_unknown_sort_falls_back_to_the_default(conn):
    add(conn, "A", closing="2021-01-01T10:00:00")
    add(conn, "B", closing="2031-01-01T10:00:00")
    assert ids(conn, sort="; DROP TABLE tenders") == ids(conn, sort=DEFAULT_SORT)


def test_every_offered_sort_can_be_executed(conn):
    """A menu entry with no SORTS key would silently do nothing."""
    add(conn, "A", value=1, closing=PAST)
    for value, _label in SORT_LABELS:
        if value == "relevance":
            continue
        assert value in SORTS, f"{value} is offered but not implemented"
        assert ids(conn, sort=value) == ["A"]
