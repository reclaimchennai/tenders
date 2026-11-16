"""db_maint's integrity check is done a table at a time inside a budget.

The single whole-database quick_check ran past the unit's 30-minute timeout on
three consecutive days (14-16 Nov 2026) and was killed, reporting nothing.
"""

from __future__ import annotations

import importlib.util
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

spec = importlib.util.spec_from_file_location(
    "db_maint", Path(__file__).parent.parent / "scripts" / "db_maint.py")
dbm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dbm)


def _db(tmp_path):
    conn = sqlite3.connect(tmp_path / "x.db")
    for t in ("a", "b", "c"):
        conn.execute(f"CREATE TABLE {t} (x)")
        conn.executemany(f"INSERT INTO {t} VALUES (?)", [(i,) for i in range(50)])
    conn.commit()
    return conn


class Clock:
    def __init__(self, step):
        self.t, self.step = 0.0, step

    def __call__(self):
        self.t += self.step
        return self.t


def test_rotation_checks_the_oldest_first_and_stops_at_the_budget(tmp_path):
    conn = _db(tmp_path)
    now = datetime(2026, 11, 16, tzinfo=timezone.utc)
    # Each clock read advances 1 s; a 3 s budget covers about one table.
    ok, lines = dbm.quick_check(conn, budget_s=3, hard_s=1000, clock=Clock(1), now=now)
    assert ok and len(lines) == 1 and lines[0].startswith("a: ok")
    ok, lines = dbm.quick_check(conn, budget_s=3, hard_s=1000, clock=Clock(1),
                                now=now.replace(day=17))
    assert lines[0].startswith("b: ok")
    state = json.loads((tmp_path / dbm.STATE_NAME).read_text())
    assert set(state) == {"a", "b"}


def test_a_table_over_the_hard_limit_is_interrupted_and_moved_last(tmp_path):
    conn = _db(tmp_path)
    ok, lines = dbm.quick_check(conn, budget_s=10_000, hard_s=0, clock=Clock(1), ops=1)
    assert ok and "interrupted" in lines[0]
    state = json.loads((tmp_path / dbm.STATE_NAME).read_text())
    assert state["a"]["interrupted"]
    ok, lines = dbm.quick_check(conn, budget_s=10_000, hard_s=10_000, clock=Clock(0))
    assert [ln.split(":")[0] for ln in lines] == ["b", "c", "a"]


def test_damage_is_reported_not_ok(tmp_path, monkeypatch):
    conn = _db(tmp_path)

    class Bad:
        def __init__(self, c):
            self.c = c

        def execute(self, sql, *a):
            if sql.startswith("PRAGMA quick_check"):
                return [("row 3 missing from index",)]
            return self.c.execute(sql, *a)

        def set_progress_handler(self, *a):
            pass
    ok, lines = dbm.quick_check(Bad(conn), clock=Clock(0))
    assert not ok and "row 3 missing" in lines[0]
