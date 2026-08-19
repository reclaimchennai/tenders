"""The stale-code guard in scripts/healthcheck.py.

Found the hard way on 2026-08-19. A search-recall complaint traced back to a
fix written on 17 August that had never taken effect: tenders-scraper had been
running since 16 August, so the daemon was executing code a day older than the
checkout. Nothing crashed, nothing exited, every probe passed — the box served
the previous version and looked healthy doing it, for two days.

Editing a file does not deploy it, and nothing anywhere said so.
"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import healthcheck as hc  # noqa: E402


@pytest.fixture()
def tree(tmp_path):
    """A checkout-shaped directory with one source file."""
    pkg = tmp_path / "src" / "tenders"
    pkg.mkdir(parents=True)
    (pkg / "thing.py").write_text("x = 1\n")
    return tmp_path


def _at(tree, when: datetime):
    f = tree / "src" / "tenders" / "thing.py"
    ts = when.timestamp()
    import os
    os.utime(f, (ts, ts))
    return f


def test_a_unit_started_before_the_last_edit_is_reported(tree, monkeypatch, caplog):
    edited = datetime.now(timezone.utc) - timedelta(hours=2)
    _at(tree, edited)
    monkeypatch.setattr(hc, "STALE_UNITS", ("tenders-scraper.service",))
    monkeypatch.setattr(hc, "_unit_started_at",
                        lambda unit: edited - timedelta(days=1))
    with caplog.at_level("WARNING"):
        assert hc.report_stale_units(tree) == ["tenders-scraper.service"]
    assert "STALE CODE" in caplog.text
    assert "systemctl --user restart" in caplog.text, "must say how to fix it"


def test_a_unit_started_after_the_last_edit_is_current(tree, monkeypatch):
    edited = datetime.now(timezone.utc) - timedelta(hours=2)
    _at(tree, edited)
    monkeypatch.setattr(hc, "STALE_UNITS", ("tenders-scraper.service",))
    monkeypatch.setattr(hc, "_unit_started_at",
                        lambda unit: edited + timedelta(minutes=1))
    assert hc.report_stale_units(tree) == []


def test_a_file_saved_moments_ago_is_not_reported(tree, monkeypatch):
    """Warning about a buffer written thirty seconds ago is noise, and would
    fire continuously during an editing session."""
    just_now = datetime.now(timezone.utc)
    _at(tree, just_now)
    monkeypatch.setattr(hc, "STALE_UNITS", ("tenders-scraper.service",))
    monkeypatch.setattr(hc, "_unit_started_at",
                        lambda unit: just_now - timedelta(days=1))
    assert hc.report_stale_units(tree) == []


def test_an_undeterminable_unit_is_not_reported(tree, monkeypatch):
    """A unit that is not installed, or systemctl being unavailable, must not
    produce a warning about code staleness it knows nothing about."""
    _at(tree, datetime.now(timezone.utc) - timedelta(hours=2))
    monkeypatch.setattr(hc, "STALE_UNITS", ("nope.service",))
    monkeypatch.setattr(hc, "_unit_started_at", lambda unit: None)
    assert hc.report_stale_units(tree) == []


def test_pycache_is_ignored(tree, monkeypatch):
    """Compiled bytecode is rewritten whenever the interpreter feels like it and
    says nothing about whether the source changed."""
    edited = datetime.now(timezone.utc) - timedelta(hours=2)
    _at(tree, edited)
    cache = tree / "src" / "tenders" / "__pycache__"
    cache.mkdir()
    stamp = datetime.now(timezone.utc)
    f = cache / "thing.cpython-312.pyc"
    f.write_bytes(b"\x00")
    import os
    os.utime(f, (stamp.timestamp(), stamp.timestamp()))
    monkeypatch.setattr(hc, "STALE_UNITS", ("tenders-scraper.service",))
    monkeypatch.setattr(hc, "_unit_started_at",
                        lambda unit: edited + timedelta(minutes=1))
    assert hc.report_stale_units(tree) == [], "a .pyc must not mark a unit stale"


def test_a_missing_source_tree_is_survivable(tmp_path, monkeypatch):
    """The watchdog must never be the reason nothing is watching."""
    monkeypatch.setattr(hc, "STALE_UNITS", ("tenders-scraper.service",))
    assert hc.report_stale_units(tmp_path) == []


def test_the_guard_runs_even_when_the_site_is_healthy():
    """A stale daemon passes every probe — that is precisely why it was missed,
    so the check cannot live on the failure path."""
    src = Path(hc.__file__).read_text()
    main_body = src[src.index("def main() -> int:"):]
    assert main_body.index("report_stale_units()") < main_body.index("check_health(url)")
