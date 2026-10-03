"""Shared test setup."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolated_r2_meter(tmp_path, monkeypatch):
    """Keep tests from adding to the live R2 operation meter.

    objstore counts every request it signs into data/r2_meter.db, which
    archive_health reads to alarm on the bill. A test suite signing requests
    against it would show up as real traffic.
    """
    from tenders import objstore

    monkeypatch.setattr(objstore, "METER_PATH", tmp_path / "r2_meter.db")
    objstore._meter_buf.clear()
    yield
    objstore._meter_buf.clear()
