"""Nothing the portal publishes is lost to a busy database, an error, or a
schedule that never comes round (2026-11-13).

- A write transaction is never left open across a portal request.
- A lock error retries the unit of work instead of ending a pass.
- Every non-final tender's bid status is re-read on a schedule by age; a
  failed read is not counted as a read.
- Every open tender is re-read at least every six hours.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone

import pytest

from tenders.db import connect, init_db


def _iso(dt: datetime) -> str:
    return dt.replace(microsecond=0).isoformat()


NOW = datetime.now(timezone.utc)


@pytest.fixture()
def dbpath(tmp_path):
    p = tmp_path / "t.db"
    init_db(p)
    return p


@pytest.fixture()
def conn(dbpath):
    c = connect(dbpath)
    yield c
    c.close()


def _tender(conn, tid, **cols):
    base = {"tender_id": tid, "title": "T", "status": "detailed", "source": "scraped",
            "first_seen_at": _iso(NOW), "last_updated_at": _iso(NOW)}
    base.update(cols)
    keys = ",".join(base)
    conn.execute(f"INSERT INTO tenders ({keys}) VALUES ({','.join('?' * len(base))})",
                 list(base.values()))
    conn.commit()


# --------------------------------------------------------------------------
# db helpers


def test_retry_locked_retries_the_whole_unit_then_commits(conn):
    calls = []

    def unit():
        calls.append(1)
        conn.execute("INSERT INTO fetch_log (url, http_status, kind, fetched_at)"
                     " VALUES ('u', 200, 'listing', 'now')")
        if len(calls) < 3:
            raise sqlite3.OperationalError("database is locked")
        return "done"

    from tenders.db import retry_locked

    assert retry_locked(conn, unit, sleep=lambda s: None) == "done"
    assert len(calls) == 3
    # Rolled back between tries, so exactly one row, and it is committed.
    assert not conn.in_transaction
    assert conn.execute("SELECT count(*) FROM fetch_log").fetchone()[0] == 1


def test_retry_locked_does_not_retry_other_errors(conn):
    from tenders.db import retry_locked

    calls = []

    def unit():
        calls.append(1)
        raise sqlite3.OperationalError("no such table: x")

    with pytest.raises(sqlite3.OperationalError):
        retry_locked(conn, unit, sleep=lambda s: None)
    assert len(calls) == 1


def test_open_write_is_reported_before_a_request(conn, caplog):
    from tenders import db

    db._WARNED_SITES.clear()
    assert db.warn_open_writes() == 0
    conn.execute("INSERT INTO fetch_log (url, http_status, kind, fetched_at)"
                 " VALUES ('u', 200, 'listing', 'now')")
    with caplog.at_level("WARNING", logger="db"):
        assert db.warn_open_writes() == 1
    assert "write transaction open across" in caplog.text
    conn.commit()
    assert db.warn_open_writes() == 0


def test_another_threads_open_write_is_not_reported(dbpath):
    from tenders import db

    c = connect(dbpath)
    c.execute("INSERT INTO fetch_log (url, http_status, kind, fetched_at)"
              " VALUES ('u', 200, 'listing', 'now')")
    seen = []
    t = threading.Thread(target=lambda: seen.append(db.warn_open_writes()))
    t.start()
    t.join()
    assert seen == [0]
    c.rollback()
    c.close()


# --------------------------------------------------------------------------
# org-tree walk


class _Resp:
    def __init__(self, text, status=200):
        self.text = text
        self.status_code = status


def test_walk_commits_each_page_before_the_next_request(conn, monkeypatch):
    """An org-only page's log row used to wait for a page with tenders, so
    the write lock was held through the next request."""
    from tenders import enumerate_listings as el

    open_at_request = []

    class Client:
        request_count = 0

        def get(self, url):
            open_at_request.append(conn.in_transaction)
            return _Resp("<html></html>")

    pages = {"root": [{"drill_url": "a"}, {"drill_url": "b"}], "a": [], "b": []}
    monkeypatch.setattr(el, "parse_org_tree", lambda html, host: [])
    monkeypatch.setattr(el, "parse_tender_list", lambda html, host: [])
    seq = iter(["root", "a", "b"])

    def tree(html, host):
        return pages[next(seq)]

    monkeypatch.setattr(el, "parse_org_tree", tree)

    class Cfg:
        host = "https://x"

    el._walk(conn, Client(), Cfg(), "root")
    assert len(open_at_request) == 3
    assert not any(open_at_request)
    assert conn.execute("SELECT count(*) FROM fetch_log").fetchone()[0] == 3


def test_walk_survives_a_lock_error_and_a_failing_tick(conn, monkeypatch):
    from tenders import enumerate_listings as el

    monkeypatch.setattr(el, "parse_org_tree", lambda html, host: [])
    monkeypatch.setattr(el, "parse_tender_list", lambda html, host: [])

    def locked(*a, **k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(el, "retry_locked", locked)

    class Client:
        request_count = 0

        def get(self, url):
            return _Resp("<html></html>")

    class Cfg:
        host = "https://x"

    def tick(c, cl, **kw):
        raise sqlite3.OperationalError("database is locked")

    res = el._walk(conn, Client(), Cfg(), "root", tick=tick)
    assert res["orgs_visited"] == 0      # finished, did not raise


# --------------------------------------------------------------------------
# forward pass


def test_forward_rereads_tenders_that_met_a_lock(monkeypatch):
    from tenders.forward_capture import _Requeue, _with_lock_retries

    locked = _Requeue()
    seen = []
    for r in _with_lock_retries([1, 2, 3], locked):
        seen.append(r)
        if r == 2 and seen.count(2) == 1:
            locked.append(r)
    assert seen == [1, 2, 3, 2]
    assert locked.retried == 1


def test_just_read_skips_only_a_fresh_tender_with_nothing_due(conn):
    from tenders.forward_capture import _just_read

    _tender(conn, "fresh", detail_read_at=_iso(NOW - timedelta(minutes=5)))
    _tender(conn, "stale", detail_read_at=_iso(NOW - timedelta(hours=3)))
    _tender(conn, "fresh_due", detail_read_at=_iso(NOW - timedelta(minutes=5)))
    conn.execute("INSERT INTO documents (tender_id, filename, status) VALUES"
                 " ('fresh_due', 'a.pdf', 'pending')")
    conn.commit()
    assert _just_read(conn, "fresh")
    assert not _just_read(conn, "stale")
    assert not _just_read(conn, "fresh_due")


# --------------------------------------------------------------------------
# documents


def test_failure_after_capture_does_not_mark_the_document_failed(conn):
    from tenders.doc_lifecycle import note_download_failed

    _tender(conn, "t1")
    conn.execute("INSERT INTO documents (tender_id, filename, status) VALUES"
                 " ('t1', 'a.zip', 'captured')")
    did = conn.execute("SELECT id FROM documents").fetchone()[0]
    note_download_failed(conn, did, "t1", 0, "bundle unreadable")
    assert conn.execute("SELECT status FROM documents").fetchone()[0] == "captured"


# --------------------------------------------------------------------------
# search index transactions


def test_timed_chunks_shrink_when_slow_and_grow_when_fast():
    from tenders.index_fts import _timed_chunks

    t = [0.0]
    sizes = []
    items = list(range(5000))
    for chunk in _timed_chunks(items, first=100, most=2000, target_s=1.0,
                               clock=lambda: t[0]):
        sizes.append(len(chunk))
        t[0] += len(chunk) / 20.0       # 20 rows a second: slow
        if len(sizes) > 6:
            break
    assert sizes[0] == 100 and sizes[-1] < 100

    t[0], sizes = 0.0, []
    covered = 0
    for chunk in _timed_chunks(items, first=10, most=2000, target_s=1.0,
                               clock=lambda: t[0]):
        sizes.append(len(chunk))
        covered += len(chunk)
        t[0] += len(chunk) / 1e6        # fast
    assert covered == len(items)
    assert max(sizes) == 2000


# --------------------------------------------------------------------------
# bid status schedule


def _opened(days_ago: float) -> str:
    return (NOW - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%S")


def test_stage_schedule_reads_every_tier_and_takes_the_most_overdue_first(conn):
    from tenders.stage_summary import _INFLIGHT_SQL, ensure_tables

    ensure_tables(conn)
    common = dict(sp_token="sp", closing_date=_opened(400))
    # opened 10 days ago (12 h tier), read 2 days ago: 4x overdue
    _tender(conn, "recent", opening_date=_opened(10),
            stage_probed_at=_iso(NOW - timedelta(days=2)), **common)
    # opened 100 days ago (2 d tier), read 1 day ago: not due
    _tender(conn, "mid_fresh", opening_date=_opened(100),
            stage_probed_at=_iso(NOW - timedelta(days=1)), **common)
    # opened 3 years ago (30 d tier), read 40 days ago: 1.3x overdue
    _tender(conn, "old", opening_date=_opened(1100),
            stage_probed_at=_iso(NOW - timedelta(days=40)), **common)
    # awarded: final, never in this queue
    _tender(conn, "done", opening_date=_opened(10), awarded_at=_opened(1),
            stage_probed_at=_iso(NOW - timedelta(days=5)), **common)
    got = [r["tender_id"] for r in conn.execute(_INFLIGHT_SQL, (10,))]
    assert got == ["recent", "old"]


def test_a_failed_read_is_not_a_read_and_backs_off(conn, tmp_path):
    from tenders.stage_summary import _INFLIGHT_SQL, _store_result, ensure_tables

    ensure_tables(conn)
    probed = _iso(NOW - timedelta(days=2))
    _tender(conn, "t", sp_token="sp", closing_date=_opened(20),
            opening_date=_opened(10), stage_probed_at=probed)

    class Cfg:
        docs_dir = tmp_path

    _store_result(conn, Cfg(), {"tender_id": "t", "error": "timeout"},
                  now=_iso(NOW), progress=print)
    assert conn.execute("SELECT stage_probed_at FROM tenders").fetchone()[0] == probed
    assert conn.execute("SELECT attempts FROM stage_errors").fetchone()[0] == 1
    # Held back for ERROR_BACKOFF_H, then due again.
    assert conn.execute(_INFLIGHT_SQL, (10,)).fetchall() == []
    conn.execute("UPDATE stage_errors SET failed_at=?", (_iso(NOW - timedelta(hours=7)),))
    assert [r[0] for r in conn.execute(_INFLIGHT_SQL, (10,))] == ["t"]
    # A good read clears the error.
    _store_result(conn, Cfg(), {"tender_id": "t", "summary": None},
                  now=_iso(NOW), progress=print)
    assert conn.execute("SELECT count(*) FROM stage_errors").fetchone()[0] == 0


def test_final_tender_gets_one_confirming_read(conn):
    from tenders.stage_summary import _CONFIRM_SQL, ensure_tables

    ensure_tables(conn)
    _tender(conn, "a", sp_token="sp", awarded_at=_opened(3),
            stage_probed_at=_iso(NOW - timedelta(days=5)))
    _tender(conn, "b", sp_token="sp", awarded_at=_opened(3),
            stage_probed_at=_iso(NOW - timedelta(days=1)))
    assert [r[0] for r in conn.execute(_CONFIRM_SQL, (10,))] == ["a"]


def test_unchanged_stage_documents_are_not_fetched_again():
    from tenders.stage_summary import doc_unchanged

    recent = _iso(NOW - timedelta(days=1))
    old = _iso(NOW - timedelta(days=30))
    held = {"aoc.pdf": (468_000, old), "BOQ Comparative Chart.xlsx": (9000, recent)}
    assert doc_unchanged({"name": "aoc.pdf", "label": "aoc.pdf ( 457.03 KB )"}, held)
    assert not doc_unchanged({"name": "aoc.pdf", "label": "aoc.pdf ( 512.00 KB )"}, held)
    assert not doc_unchanged({"name": "new.pdf", "label": "new.pdf ( 1.00 KB )"}, held)
    # No size on the page: re-fetched only when our copy is old.
    assert doc_unchanged({"name": "BOQ Comparative Chart", "label": "BOQ Comparative Chart"},
                         held)
    held["BOQ Comparative Chart.xlsx"] = (9000, old)
    assert not doc_unchanged({"name": "BOQ Comparative Chart",
                              "label": "BOQ Comparative Chart"}, held)
    assert not doc_unchanged({"name": "aoc.pdf", "label": "aoc.pdf"}, None)


def test_status_page_error_is_a_failure_not_an_empty_summary():
    from tenders.stage_summary import fetch_summary

    class Client:
        def get(self, url):
            return _Resp("<html>Service unavailable</html>", status=500)

    class Cfg:
        host = "https://x"
        app_path = "/nicgep/app"

    with pytest.raises(RuntimeError):
        fetch_summary(Client(), Cfg(), "sp")


# --------------------------------------------------------------------------
# open tenders


def _open_tender(conn, tid, *, read_h_ago, closes_in_days, status="detailed", **kw):
    closing = (NOW + timedelta(days=closes_in_days, hours=5, minutes=30)).strftime(
        "%Y-%m-%dT%H:%M:%S")
    _tender(conn, tid, detail_url=f"https://x/{tid}", status=status,
            closing_date=closing,
            detail_read_at=_iso(NOW - timedelta(hours=read_h_ago)), **kw)


def test_open_refresh_queue(conn):
    from tenders.open_refresh import QUEUE_SQL, backlog

    _open_tender(conn, "stale_far", read_h_ago=10, closes_in_days=20)
    _open_tender(conn, "stale_soon", read_h_ago=7, closes_in_days=1)
    _open_tender(conn, "fresh", read_h_ago=1, closes_in_days=5)
    _open_tender(conn, "closed", read_h_ago=50, closes_in_days=-2)
    _open_tender(conn, "failed", read_h_ago=2, closes_in_days=5, status="failed")
    _open_tender(conn, "new", read_h_ago=50, closes_in_days=5, status="discovered")
    got = [r[0] for r in conn.execute(QUEUE_SQL, (50,))]
    # Closing within two days first, then the stalest.
    assert got == ["stale_soon", "stale_far", "failed"]
    b = backlog(conn)
    assert b["open"] == 4 and b["due"] == 2


def test_a_write_by_another_job_does_not_make_a_tender_look_read(conn):
    from tenders.open_refresh import QUEUE_SQL

    # Read 10 hours ago; the stage sweep touched it a minute ago.
    _open_tender(conn, "touched", read_h_ago=10, closes_in_days=5)
    conn.execute("UPDATE tenders SET last_updated_at=? WHERE tender_id='touched'",
                 (_iso(NOW - timedelta(minutes=1)),))
    assert [r[0] for r in conn.execute(QUEUE_SQL, (50,))] == ["touched"]


def _ist(dt):
    return (dt + timedelta(hours=5, minutes=30)).strftime("%Y-%m-%dT%H:%M:%S")


def test_a_tender_is_read_first_once_its_download_window_opens(conn):
    from tenders.open_refresh import QUEUE_SQL, backlog

    # Read 30 minutes ago, before the 20-minutes-ago download start: due now,
    # ahead of an older tender closing tomorrow.
    _open_tender(conn, "opened", read_h_ago=0.5, closes_in_days=20,
                 doc_start_at=_ist(NOW - timedelta(minutes=20)))
    _open_tender(conn, "soon", read_h_ago=7, closes_in_days=1)
    # Window not open yet: not due on that account.
    _open_tender(conn, "later", read_h_ago=0.5, closes_in_days=20,
                 doc_start_at=_ist(NOW + timedelta(hours=2)))
    # Read after the window opened: nothing to do.
    _open_tender(conn, "read_after", read_h_ago=0.1, closes_in_days=20,
                 doc_start_at=_ist(NOW - timedelta(minutes=20)))
    assert [r[0] for r in conn.execute(QUEUE_SQL, (50,))] == ["opened", "soon"]
    assert backlog(conn)["window_opened"] == 1


def test_unlinked_files_are_re_read_every_two_hours(conn):
    from tenders.open_refresh import QUEUE_SQL

    _open_tender(conn, "unlinked", read_h_ago=3, closes_in_days=20)
    _open_tender(conn, "unlinked_recent", read_h_ago=1, closes_in_days=20)
    _open_tender(conn, "linked", read_h_ago=3, closes_in_days=20)
    for tid, link in (("unlinked", None), ("unlinked_recent", None), ("linked", "2026-11-01")):
        conn.execute("INSERT INTO documents (tender_id, filename, status, link_first_seen_at)"
                     " VALUES (?, 'a.pdf', 'lost', ?)", (tid, link))
    assert [r[0] for r in conn.execute(QUEUE_SQL, (50,))] == ["unlinked"]


def test_open_refresher_reads_each_due_tender_once_and_survives_errors(dbpath):
    from tenders.open_refresh import OpenRefresher

    c = connect(dbpath)
    for i in range(6):
        _open_tender(c, f"t{i}", read_h_ago=8, closes_in_days=3)
    c.close()
    seen, lock = [], threading.Lock()

    def fetch(conn, client, tid, url):
        with lock:
            seen.append(tid)
        if tid == "t3":
            raise sqlite3.OperationalError("database is locked")
        conn.execute("UPDATE tenders SET detail_read_at=? WHERE tender_id=?",
                     (_iso(datetime.now(timezone.utc)), tid))
        conn.commit()
        return {"ok": True, "downloaded": {"captured": 1}}

    r = OpenRefresher(None, dbpath, workers=2, idle_s=0.05, fetch=fetch,
                      client_factory=lambda: object(),
                      connect_fn=lambda: connect(dbpath)).start()
    deadline = time.time() + 10
    while time.time() < deadline and r.totals["read"] < 6:
        time.sleep(0.05)
    time.sleep(0.3)          # long enough for a busy-loop to show itself
    r.stop(timeout=5)
    assert sorted(set(seen)) == [f"t{i}" for i in range(6)]
    assert r.totals["ok"] == 5 and r.totals["captured"] == 5
    # t3 failed once and cooled down instead of being retried back to back.
    assert seen.count("t3") == 1 and r.totals["failed"] == 1


def test_a_new_tender_alert_waits_for_its_files(conn):
    from tenders.watches import _files_not_open_yet

    pub = _ist(NOW - timedelta(hours=1))
    # Published an hour ago, downloads from 30 minutes ago, last read before that.
    _tender(conn, "waiting", published_date=pub, doc_start_at=_ist(NOW - timedelta(minutes=30)),
            detail_read_at=_iso(NOW - timedelta(minutes=50)))
    # Read since the window opened: announce.
    _tender(conn, "ready", published_date=pub, doc_start_at=_ist(NOW - timedelta(minutes=30)),
            detail_read_at=_iso(NOW - timedelta(minutes=5)))
    # Downloads only from three days after publication: not held for that.
    _tender(conn, "far", published_date=pub, doc_start_at=_ist(NOW + timedelta(days=3)),
            detail_read_at=_iso(NOW - timedelta(minutes=50)))
    # Held, but never past HOLD_FOR_FILES_H after publication.
    _tender(conn, "old", published_date=_ist(NOW - timedelta(hours=30)),
            doc_start_at=_ist(NOW - timedelta(hours=29)),
            detail_read_at=_iso(NOW - timedelta(hours=29, minutes=30)))
    assert _files_not_open_yet(conn, "waiting")
    assert not _files_not_open_yet(conn, "ready")
    assert not _files_not_open_yet(conn, "far")
    assert not _files_not_open_yet(conn, "old")
