"""tenders-status-backfill on tntenders' JSON service: a window is searched
only when the portal's own count says every row arrived."""
import sqlite3
from types import SimpleNamespace

import pytest

from tenders import enumerate_status as es
from tenders import gepnic
from tenders.db import init_db

HOST = "https://tntenders.gov.in"
# home/tender-status-search-criteria on 2026-12-09.
PORTAL = ("To Be Opened Tenders", "Technical Bid Opening", "Technical Evaluation",
          "Financial Bid Opening", "Financial Evaluation", "AOC", "Retender", "Cancelled", "Concluded")


def _conn(tmp_path):
    db = tmp_path / "t.db"
    init_db(db)
    conn = sqlite3.connect(db, isolation_level=None)
    conn.row_factory = sqlite3.Row
    return conn


def _item(n):
    return {"id": f"wid{n:019d}", "tenderId": f"2026_TEST_{n}_1", "tenderTitle": f"t{n}",
            "tenderRefNo": f"r{n}", "orgChain": "Org||Unit"}


def _run(tmp_path, monkeypatch, pages, *, offered=PORTAL, fail_after=None,
         status="1"):
    conn = _conn(tmp_path)
    searched = []
    monkeypatch.setattr(gepnic.Api, "status_labels", lambda self: list(offered))

    def status_pages(self, label, a, b, max_pages=None):
        searched.append(label)
        assert (a, b) == ("2026-12-01", "2026-12-31")
        for i, (rows, total) in enumerate(pages):
            if fail_after is not None and i == fail_after:
                raise gepnic.PortalError("HTTP 500")
            yield rows, total
    monkeypatch.setattr(gepnic.Api, "status_pages", status_pages)
    cfg = SimpleNamespace(host=HOST, raw={"site": {"host": HOST}})
    client = SimpleNamespace(cfg=cfg)
    res = es.enumerate_window(conn, client, cfg, status, "01/12/2026", "31/12/2026",
                              progress=lambda m: None)
    key = es._window_key(status, "01/12/2026", "31/12/2026")
    row = conn.execute("SELECT complete FROM crawl_state WHERE listing=?", (key,)).fetchone()
    res["searched"] = searched
    return conn, res, (row["complete"] if row else None)


def test_a_window_is_complete_when_every_reported_row_arrived(tmp_path, monkeypatch):
    conn, res, complete = _run(tmp_path, monkeypatch,
                               [([_item(i) for i in range(50)], 60), ([_item(i) for i in range(50, 60)], 60)])
    assert res["complete"] and complete == 1 and res["new"] == 60
    r = conn.execute("SELECT detail_url, sp_token, work_item_id FROM tenders"
                     " WHERE tender_id='2026_TEST_7_1'").fetchone()
    assert r["sp_token"] == r["work_item_id"] == "wid" + "7".zfill(19)
    assert r["detail_url"].endswith("workItemId=" + r["work_item_id"])


def test_an_error_or_a_short_count_leaves_the_window_open(tmp_path, monkeypatch):
    _, res, complete = _run(tmp_path, monkeypatch,
                            [([_item(i) for i in range(50)], 60), ([], 60)], fail_after=1)
    assert not res["complete"] and complete == 0
    # The portal's pages ran out before its own count: not searched.
    _, res, complete = _run(tmp_path / "b", monkeypatch, [([_item(i) for i in range(10)], 60)]) \
        if (tmp_path / "b").mkdir() is None else (None, None, None)
    assert not res["complete"] and complete == 0


def test_a_status_the_portal_does_not_offer_is_not_guessed(tmp_path, monkeypatch):
    _, res, complete = _run(tmp_path, monkeypatch, [], offered=("Something else",), status="9")
    assert res.get("unmatched") and not res["complete"] and complete is None


def test_every_status_matches_the_portals_own_names(tmp_path, monkeypatch):
    for code in es.STATUSES:
        (tmp_path / code).mkdir()
        _, res, _ = _run(tmp_path / code, monkeypatch, [([], 0)], status=code)
        assert not res.get("unmatched"), code
    # Status 1 is searched under the portal's name; the stage stored keeps ours.
    conn, res, _ = _run(tmp_path / "s1", monkeypatch, [([_item(1)], 1)]) \
        if (tmp_path / "s1").mkdir() is None else (None, None, None)
    assert res["searched"] == ["To Be Opened Tenders"] and res["status"] == "To Be Opened"
