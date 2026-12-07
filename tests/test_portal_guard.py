"""portal_guard: shared backfill slots, strain pauses, prompt stopping; and the
rule that a tender the portal's search cannot find is neither read nor lost."""
import sqlite3
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest
import requests

from tenders import portal_guard
from tenders.db import init_db

HOST = "https://tntenders.gov.in"


@pytest.fixture(autouse=True)
def _clear_stop():
    portal_guard._stop.clear()
    portal_guard._last_noted.clear()
    yield
    portal_guard._stop.clear()


def _cfg(tmp_path, **portal):
    (tmp_path / "data").mkdir(exist_ok=True)
    return SimpleNamespace(
        db_path=tmp_path / "data" / "t.db", host=HOST,
        raw={"portal": {"backfill_sessions": 2, "strain_pause_s": 600, "slow_s": 10, **portal},
             "site": {"host": HOST}},
        scrape={"timeout_s": 5, "max_retries": 1, "min_interval_s": 0, "jitter_s": 0,
                "user_agent": "test"})


def test_backfill_slots_are_shared_across_processes(tmp_path):
    cfg = _cfg(tmp_path)
    # Another process holds one slot (as a running stage sweep would).
    holder = subprocess.Popen(
        [sys.executable, "-c",
         "import sys, time; from types import SimpleNamespace; from pathlib import Path;"
         "from tenders import portal_guard as g;"
         f"cfg = SimpleNamespace(db_path=Path({str(cfg.db_path)!r}), raw={{'portal': {{'backfill_sessions': 2}}}});"
         f"s = g.Slot(cfg, {HOST!r}); s.acquire(); print('held', flush=True); time.sleep(30)"],
        stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        assert portal_guard.slots_in_use(cfg, HOST) == 1
        mine = portal_guard.Slot(cfg, HOST)
        mine.acquire()
        assert portal_guard.slots_in_use(cfg, HOST) == 2
        # Every slot taken: a third waits, and a stop request ends the wait.
        third = portal_guard.Slot(cfg, HOST)
        portal_guard.request_stop()
        with pytest.raises(portal_guard.Stopping):
            third.acquire()
        mine.release()
    finally:
        holder.kill()
        holder.wait()
    # The OS gave the dead holder's slot back.
    assert portal_guard.slots_in_use(cfg, HOST) == 0


class _Session:
    def __init__(self, behaviour):
        self.behaviour = behaviour
        self.headers = {}
        self.calls = 0

    def request(self, method, url, timeout=None, **kw):
        self.calls += 1
        return self.behaviour()


def _ok(seconds=0.1, status=200):
    r = requests.Response()
    r.status_code = status
    r._content = b"{}"
    import datetime
    r.elapsed = datetime.timedelta(seconds=seconds)
    return r


def test_strain_pauses_backfill_but_not_live_capture(tmp_path, monkeypatch):
    from tenders.http_client import HttpClient
    cfg = _cfg(tmp_path)
    live = HttpClient(cfg)
    live._bootstrapped = True

    def reset():
        raise requests.ConnectionError("Connection reset by peer")
    live.session = _Session(reset)
    with pytest.raises(requests.ConnectionError):
        live.get(HOST + "/x")
    assert portal_guard.strained_for(cfg, HOST) > 500

    # Live capture still asks.
    live.session = _Session(_ok)
    assert live.get(HOST + "/x").status_code == 200

    # A backfill waits out the strain; here the wait ends with a stop.
    waits = []
    monkeypatch.setattr(portal_guard, "sleep",
                        lambda s: (waits.append(s), portal_guard.request_stop(),
                                   portal_guard.check()))
    back = HttpClient(cfg, backfill=True)
    back._bootstrapped = True
    back.session = _Session(_ok)
    with pytest.raises(portal_guard.Stopping):
        back.get(HOST + "/x")
    assert waits and back.session.calls == 0


def test_a_slow_answer_and_a_5xx_mark_strain_but_a_slow_body_does_not(tmp_path):
    from tenders.http_client import HttpClient
    cfg = _cfg(tmp_path)
    c = HttpClient(cfg)
    c._bootstrapped = True
    c.session = _Session(lambda: _ok(seconds=2))
    c.get(HOST + "/doc")   # quick headers, however long the body took
    assert portal_guard.strained_for(cfg, HOST) == 0
    c.session = _Session(lambda: _ok(seconds=12))
    c.get(HOST + "/x")
    assert portal_guard.strained_for(cfg, HOST) > 0
    assert "12s answer" in portal_guard._strain_file(cfg, HOST).read_text()


def test_a_stop_request_refuses_the_next_request(tmp_path):
    from tenders.http_client import HttpClient
    cfg = _cfg(tmp_path)
    c = HttpClient(cfg)
    c._bootstrapped = True
    c.session = _Session(_ok)
    portal_guard.request_stop()
    # BaseException: the per-tender `except Exception` handlers let it through.
    with pytest.raises(portal_guard.Stopping):
        try:
            c.get(HOST + "/x")
        except Exception:  # noqa: BLE001
            pytest.fail("Stopping was caught as an ordinary error")
    assert c.session.calls == 0
    t = time.monotonic()
    with pytest.raises(portal_guard.Stopping):
        portal_guard.sleep(30)
    assert time.monotonic() - t < 1


def test_sigterm_mid_request_ends_the_scraper_promptly(tmp_path):
    # The signal path end to end: a process blocked in a portal request on its
    # main thread, as the scraper is most of the time, exits on SIGTERM well
    # inside systemd's 20 s stop timeout.
    code = (
        "import signal, threading, time\n"
        "from tenders import portal_guard\n"
        "signal.signal(signal.SIGTERM, lambda *a: portal_guard.on_signal())\n"
        "try:\n"
        "    with portal_guard.in_request():\n"
        "        print('in request', flush=True)\n"
        "        time.sleep(60)\n"
        "except portal_guard.Stopping:\n"
        "    print('stopped', flush=True)\n")
    p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    assert p.stdout.readline().strip() == "in request"
    t = time.monotonic()
    p.terminate()
    assert p.stdout.readline().strip() == "stopped"
    p.wait(timeout=5)
    assert time.monotonic() - t < 5


# -- a tender the search cannot find ------------------------------------------

def _db(tmp_path, **cols):
    db = tmp_path / "data" / "t.db"
    db.parent.mkdir(exist_ok=True)
    init_db(db)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    row = {"tender_id": "2019_OLD_123456_1", "first_seen_at": "x", "last_updated_at": "x",
           "status": "discovered", "sp_token": "SOldTokenOldTokenOldToken=", **cols}
    conn.execute(f"INSERT INTO tenders ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                 list(row.values()))
    conn.commit()
    return conn


class _Api:
    def __init__(self):
        self.searches = 0

    def find(self, tender_id):
        self.searches += 1
        return None


def test_a_missed_lookup_is_recorded_and_not_repeated_for_a_week(tmp_path):
    from tenders import gepnic
    conn = _db(tmp_path)
    api = _Api()
    assert gepnic.resolve(conn, api, "2019_OLD_123456_1") is None
    assert gepnic.resolve(conn, api, "2019_OLD_123456_1") is None
    assert api.searches == 1
    assert conn.execute("SELECT lookup_missed_at FROM tenders").fetchone()[0]
    conn.execute("UPDATE tenders SET lookup_missed_at = datetime('now', '-8 days')")
    gepnic.resolve(conn, api, "2019_OLD_123456_1")
    assert api.searches == 2


def test_not_found_is_not_a_read_anywhere(tmp_path, monkeypatch):
    from tenders import enrich_awards, gepnic, pipeline, stage_summary
    conn = _db(tmp_path)
    monkeypatch.setattr(gepnic.Api, "find", lambda self, tid: None)
    cfg = SimpleNamespace(host=HOST, docs_dir=tmp_path / "docs", raw={})
    client = SimpleNamespace(cfg=cfg)

    res = pipeline.fetch_and_store_detail(conn, client, cfg, "2019_OLD_123456_1", None)
    assert res["ok"] is False
    res = enrich_awards.probe_tender_api(conn, client, cfg, "2019_OLD_123456_1",
                                         "SOldTokenOldTokenOldToken=")
    assert res.get("not_found")
    row = conn.execute("SELECT status, detail_read_at, award_probed_at, stage_probed_at,"
                       " lookup_missed_at FROM tenders").fetchone()
    assert tuple(row)[:4] == ("discovered", None, None, None) and row[4]
    # Held back from the queues that would otherwise search for it again.
    assert enrich_awards.candidates(conn, 10) == []
    assert conn.execute("SELECT count(*) FROM tenders WHERE status='discovered' AND"
                        " (lookup_missed_at IS NULL OR datetime(lookup_missed_at)"
                        " < datetime('now', '-7 days'))").fetchone()[0] == 0

    # The stage sweep (no database in its workers) records it as an error
    # with a week's backoff, and does not stamp it.
    res = stage_summary._fetch_one_api(client, cfg, "2019_OLD_123456_1",
                                       "SOldTokenOldTokenOldToken=", documents=False)
    assert res.get("not_found") and res["error"] == stage_summary.NOT_FOUND_ERROR
    stage_summary.ensure_tables(conn)
    stage_summary._store_result(conn, cfg, res, now="2026-12-07T06:00:00+00:00",
                                progress=lambda m: None)
    assert conn.execute("SELECT stage_probed_at FROM tenders").fetchone()[0] is None
    conn.execute("UPDATE stage_errors SET failed_at = datetime('now', '-2 days')")
    conn.commit()
    assert conn.execute(stage_summary._QUEUE_SQL, (10,)).fetchall() == []


def test_a_stop_cancels_a_long_read_but_never_a_write(tmp_path):
    from tenders.db import connect
    conn = connect(tmp_path / "data" / "t.db")
    conn.execute("CREATE TABLE n (i)")
    conn.commit()
    slow = ("WITH RECURSIVE c(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM c WHERE i < 5000000)"
            " SELECT count(*) FROM c")
    portal_guard.request_stop()
    with pytest.raises(sqlite3.OperationalError, match="interrupted"):
        conn.execute(slow).fetchone()
    # Inside a write transaction the same work runs to the end.
    conn.execute("INSERT INTO n VALUES (1)")
    assert conn.in_transaction
    assert conn.execute(slow).fetchone()[0] == 5000000
    conn.commit()


def test_concurrent_verified_labels_keep_every_image_with_its_own_answer(tmp_path):
    # Four processes saving at once, as the scraper's workers do.
    code = (
        "import base64, sys\n"
        "from types import SimpleNamespace\n"
        "from tenders.captcha import save_verified_label\n"
        f"cfg = SimpleNamespace(captcha_dir={str(tmp_path)!r})\n"
        "w = sys.argv[1]\n"
        "for i in range(40):\n"
        "    text = f'{w}{i:05d}'\n"
        "    uri = 'data:image/png;base64,' + base64.b64encode(text.encode()).decode()\n"
        "    assert save_verified_label(uri, text, cfg)\n")
    procs = [subprocess.Popen([sys.executable, "-c", code, w]) for w in "ABCD"]
    assert all(p.wait(timeout=120) == 0 for p in procs)
    import json
    labels = json.loads((tmp_path / "labels.json").read_text())
    verified = json.loads((tmp_path / "verified.json").read_text())
    assert len(labels) == 160 and len(verified) == 160 == len(set(verified))
    for fname, text in labels.items():
        # The image bytes are the answer here, so a mismatch is a mix-up.
        assert (tmp_path / "raw" / fname).read_bytes().decode() == text
