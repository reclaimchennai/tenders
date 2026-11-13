"""capture_retry.py — the frequent sweep that gets a new tender's documents
without waiting for forward_capture's much slower once-a-cycle pass.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

from tenders import capture_retry as CR
from tenders.config import Config
from tenders.db import init_db

# The due-check and the is_open check both live in raw SQL (datetime('now')),
# not behind an injectable clock, so — unlike test_watches.py's `now=` override
# — these have to be relative to the real wall clock.
NOW = datetime.now(timezone.utc)
PAST = (NOW - timedelta(minutes=5)).isoformat()
FUTURE = (NOW + timedelta(hours=6)).isoformat()


@pytest.fixture()
def cfg(tmp_path):
    db = tmp_path / "t.db"
    init_db(db)
    return Config(raw={
        "site": {}, "scrape": {}, "forward": {}, "ocr": {}, "web": {},
        "paths": {"db": str(db), "docs": str(tmp_path / "docs"),
                  "html": str(tmp_path / "html"), "captcha": str(tmp_path / "cap")},
        "capture_retry": {},
    })


@pytest.fixture()
def conn(cfg):
    c = sqlite3.connect(cfg.db_path)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys = ON")
    yield c
    c.close()


def add_tender(conn, tid, *, status="discovered", closing=None,
               next_capture_at=PAST, capture_attempts=0,
               detail_url="https://host/tender"):
    conn.execute(
        "INSERT INTO tenders (tender_id, title, status, source, detail_url,"
        " closing_date, next_capture_at, capture_attempts,"
        " first_seen_at, last_updated_at)"
        " VALUES (?, 'T', ?, 'scraped', ?, ?, ?, ?, ?, ?)",
        (tid, status, detail_url, closing, next_capture_at, capture_attempts,
         NOW.isoformat(), NOW.isoformat()))
    conn.commit()


def add_pending_doc(conn, tid, status="pending"):
    conn.execute(
        "INSERT INTO documents (tender_id, filename, section, status)"
        " VALUES (?, 'f.pdf', 'Notice', ?)", (tid, status))
    conn.commit()


def _fake_fetch(outcomes):
    """A fetch_and_store_detail stand-in whose effect on the DB is scripted."""
    calls = []

    def fake(conn, client, cfg, tender_id, url, download=True):
        calls.append(tender_id)
        outcomes[tender_id](conn)
        return {"tender_id": tender_id, "ok": True}

    return fake, calls


def test_a_never_detailed_open_tender_due_now_is_captured(conn, cfg, monkeypatch):
    add_tender(conn, "T1", closing=FUTURE)

    def mark_detailed(c):
        c.execute("UPDATE tenders SET status='detailed' WHERE tender_id='T1'")

    fake, calls = _fake_fetch({"T1": mark_detailed})
    monkeypatch.setattr("tenders.pipeline.fetch_and_store_detail", fake)

    result = CR.run_due_captures(conn, object(), cfg, limit=10)
    assert calls == ["T1"]
    assert result == {"attempted": 1, "completed": 1}
    row = conn.execute("SELECT status, capture_attempts, next_capture_at"
                       " FROM tenders WHERE tender_id='T1'").fetchone()
    assert row["status"] == "detailed"
    # Done — schedule cleared, never asked again.
    assert row["capture_attempts"] == 0
    assert row["next_capture_at"] is None


def test_still_incomplete_after_a_probe_advances_to_the_next_schedule_step(
        conn, cfg, monkeypatch):
    """First probe fails to find a link yet: reschedule 5 minutes out (attempt 2)."""
    add_tender(conn, "T2", closing=FUTURE, capture_attempts=1)

    fake, calls = _fake_fetch({"T2": lambda c: None})  # detail read, still 'discovered'
    monkeypatch.setattr("tenders.pipeline.fetch_and_store_detail", fake)

    result = CR.run_due_captures(conn, object(), cfg, limit=10)
    assert calls == ["T2"]
    assert result == {"attempted": 1, "completed": 0}
    row = conn.execute("SELECT capture_attempts, next_capture_at"
                       " FROM tenders WHERE tender_id='T2'").fetchone()
    assert row["capture_attempts"] == 2
    due_in = (datetime.fromisoformat(row["next_capture_at"])
             - datetime.now(timezone.utc)).total_seconds()
    assert 250 < due_in < 320  # ~5 minutes, allowing test execution slack


def test_detailed_but_a_document_is_still_pending_stays_in_the_retry_pool(
        conn, cfg, monkeypatch):
    add_tender(conn, "T3", status="detailed", closing=FUTURE)
    add_pending_doc(conn, "T3")

    fake, calls = _fake_fetch({"T3": lambda c: None})  # link still not there
    monkeypatch.setattr("tenders.pipeline.fetch_and_store_detail", fake)

    result = CR.run_due_captures(conn, object(), cfg, limit=10)
    assert calls == ["T3"]
    assert result == {"attempted": 1, "completed": 0}


def test_a_tender_with_no_closing_date_is_never_picked_up(conn, cfg, monkeypatch):
    """NULL must not count as open here — see the module's is_open comment.

    This exact mistake once flooded forward_capture's unbounded live bucket
    with 62,334 undated rows; the fast path must not repeat it.
    """
    add_tender(conn, "UNDATED", closing=None)
    fake, calls = _fake_fetch({})
    monkeypatch.setattr("tenders.pipeline.fetch_and_store_detail", fake)

    result = CR.run_due_captures(conn, object(), cfg, limit=10)
    assert calls == []
    assert result == {"attempted": 0, "completed": 0}


def test_a_closed_tender_is_never_picked_up(conn, cfg, monkeypatch):
    add_tender(conn, "CLOSED", closing=(NOW - timedelta(days=1)).isoformat())
    fake, calls = _fake_fetch({})
    monkeypatch.setattr("tenders.pipeline.fetch_and_store_detail", fake)

    result = CR.run_due_captures(conn, object(), cfg, limit=10)
    assert calls == []
    assert result == {"attempted": 0, "completed": 0}


def test_a_tender_not_yet_due_is_left_alone(conn, cfg, monkeypatch):
    add_tender(conn, "NOTYET", closing=FUTURE, next_capture_at=FUTURE)
    fake, calls = _fake_fetch({})
    monkeypatch.setattr("tenders.pipeline.fetch_and_store_detail", fake)

    result = CR.run_due_captures(conn, object(), cfg, limit=10)
    assert calls == []
    assert result == {"attempted": 0, "completed": 0}


def test_batch_size_bounds_one_sweep_but_nothing_is_lost(conn, cfg, monkeypatch):
    for i in range(5):
        add_tender(conn, f"BATCH{i}", closing=FUTURE)
    fake, calls = _fake_fetch({f"BATCH{i}": (lambda c: None) for i in range(5)})
    monkeypatch.setattr("tenders.pipeline.fetch_and_store_detail", fake)

    first = CR.run_due_captures(conn, object(), cfg, limit=2)
    assert first["attempted"] == 2
    # The other three are still due (next_capture_at unchanged for them) and
    # are first in line on the next sweep.
    second = CR.run_due_captures(conn, object(), cfg, limit=10)
    assert second["attempted"] == 3


# ---------------------------------------------------------------------------
# The arming gap
#
# next_capture_at is written in exactly one place — latest_active's listing-poll
# upsert — so before this, an open tender only ever got a schedule if the
# *latest* listing happened to carry it. Two routes left one permanently
# invisible to the sweep, both ending with downloadable documents sitting
# untried until the portal deleted them at close.
# ---------------------------------------------------------------------------

def test_an_open_tender_that_was_never_armed_is_still_swept(conn, cfg, monkeypatch):
    """Archive/CSV enumeration never sets a schedule; NULL must mean "due now".

    A NULL next_capture_at is "nobody has ever tried this", which is the most
    urgent state there is — not the least.
    """
    add_tender(conn, "UNARMED", closing=FUTURE, next_capture_at=None)
    add_pending_doc(conn, "UNARMED")
    fake, calls = _fake_fetch({"UNARMED": lambda c: None})
    monkeypatch.setattr("tenders.pipeline.fetch_and_store_detail", fake)

    assert CR.run_due_captures(conn, object(), cfg, limit=10)["attempted"] == 1
    assert calls == ["UNARMED"]


def test_a_tender_that_goes_incomplete_again_is_re_swept(conn, cfg, monkeypatch):
    """The regression that motivated the fix.

    run_due_captures clears the schedule to NULL once a tender looks complete.
    When the portal later adds a document — or a re-check marks a stored one
    lost — the tender is incomplete again with no schedule, and the listing
    poll no longer carries it because it is no longer among the newest. Before
    this fix nothing re-armed it and the new document was never fetched.
    """
    add_tender(conn, "REGRESS", status="detailed", closing=FUTURE,
               next_capture_at=None)
    fake, calls = _fake_fetch({"REGRESS": lambda c: None})
    monkeypatch.setattr("tenders.pipeline.fetch_and_store_detail", fake)

    # Complete: nothing outstanding, so the sweep correctly ignores it.
    assert CR.run_due_captures(conn, object(), cfg, limit=10)["attempted"] == 0

    # The portal publishes a corrigendum document. Now it is outstanding again.
    add_pending_doc(conn, "REGRESS", status="lost")
    assert CR.run_due_captures(conn, object(), cfg, limit=10)["attempted"] == 1
    assert calls == ["REGRESS"]


def test_an_unarmed_tender_with_no_closing_date_is_still_never_picked_up(
        conn, cfg, monkeypatch):
    """Treating NULL as due must not reopen the flood the docstring describes.

    That incident came from a NULL *closing_date* counting as open, which let
    62,334 undated backfill rows into an unbounded queue. Those rows also have
    no capture schedule, so this is exactly the combination that has to stay
    excluded.
    """
    add_tender(conn, "UNDATED", closing=None, next_capture_at=None)
    add_pending_doc(conn, "UNDATED")
    fake, calls = _fake_fetch({})
    monkeypatch.setattr("tenders.pipeline.fetch_and_store_detail", fake)

    assert CR.run_due_captures(conn, object(), cfg, limit=10)["attempted"] == 0
    assert calls == []


def test_the_soonest_to_close_is_swept_first(conn, cfg, monkeypatch):
    """When the batch cap bites, urgency is measured by the portal's deadline.

    The documents are deleted at close, so the tender closing tomorrow has to
    be tried before the one closing next month regardless of which was armed
    first.
    """
    # Both must clear _IS_OPEN, which reads closing_date as IST wall clock and
    # so compares against now+5:30 — hence 7 hours, not 2, for the near one.
    soon = (NOW + timedelta(hours=7)).isoformat()
    later = (NOW + timedelta(days=20)).isoformat()
    add_tender(conn, "LATER", closing=later, next_capture_at=PAST)
    add_tender(conn, "SOON", closing=soon, next_capture_at=None)
    for t in ("LATER", "SOON"):
        add_pending_doc(conn, t)
    fake, calls = _fake_fetch({"LATER": lambda c: None, "SOON": lambda c: None})
    monkeypatch.setattr("tenders.pipeline.fetch_and_store_detail", fake)

    CR.run_due_captures(conn, object(), cfg, limit=1)
    assert calls == ["SOON"], "the tender about to vanish must go first"


def test_a_newly_published_tender_is_not_left_behind_every_earlier_closing(conn):
    """2026_CUMTA_725674_1 waited 1,329th of 1,811 due with its documents never
    tried: closing order put every tender closing before 27 November first.
    A few slots per sweep go to never-tried tenders, newest first; the rest
    keep the closing order."""
    soon = (NOW + timedelta(days=3)).isoformat()
    late = (NOW + timedelta(days=14)).isoformat()
    for i in range(12):
        add_tender(conn, f"OLD{i:02d}", status="detailed", closing=soon)
        conn.execute("INSERT INTO documents (tender_id, filename, section, status, download_url,"
                     " last_attempt_at) VALUES (?, 'f.pdf', 'Notice', 'failed', 'u', ?)",
                     (f"OLD{i:02d}", NOW.isoformat()))
    add_tender(conn, "NEW", status="detailed", closing=late)
    conn.execute("INSERT INTO documents (tender_id, filename, section, status, download_url)"
                 " VALUES ('NEW', 'Tendernotice_1.pdf', 'NIT Document', 'pending', 'u')")
    conn.commit()
    ids = [r["tender_id"] for r in CR.due_rows(conn, 10)]
    assert ids[0] == "NEW" and len(ids) == 10
    assert ids[1:] == [f"OLD{i:02d}" for i in range(9)]
