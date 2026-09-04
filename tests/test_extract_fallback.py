"""_extract_for_row's object-store fallback.

Found on 2026-09-04: 218,192 documents were permanently stuck with
method='missing' — the largest single outcome in doc_text after the two real
success methods — because this function only ever read local disk.
tenders-reclaim frees a local copy the moment R2 has verified bytes with no
regard for whether extraction has run yet, and the 2026-09-02 migration
deleted 515,427 local files in one step; either alone leaves a genuinely
preserved document with nothing on disk to extract from. A random sample of
ten 'missing' rows was ten-for-ten present in R2.

These tests use plain .txt content (via _extract_plain) rather than a real
PDF, since the property under test is which *source* the bytes came from, not
which format parser ran.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tenders import extract_text as ext


class _FakeResponse:
    def __init__(self, content: bytes, status_code: int = 200):
        self.content = content
        self.status_code = status_code
        self.closed = False

    def close(self):
        self.closed = True


def test_a_present_local_file_never_touches_the_object_store(tmp_path, monkeypatch):
    root = tmp_path
    (root / "data" / "docs" / "T").mkdir(parents=True)
    (root / "data" / "docs" / "T" / "a.txt").write_bytes(b"hello local")
    monkeypatch.setattr(ext.objstore, "open_stream",
                        lambda *a, **k: pytest.fail("must not call R2 when local exists"))
    text, method = ext._extract_for_row("data/docs/T/a.txt", root, cfg=None, doc_timeout=5.0)
    assert (text, method) == ("hello local", "text")


def test_a_missing_local_file_falls_back_to_the_object_store(tmp_path, monkeypatch):
    monkeypatch.setattr(ext.objstore, "configured", lambda: True)
    monkeypatch.setattr(ext.objstore, "open_stream",
                        lambda rel, **k: _FakeResponse(b"hello from r2"))
    text, method = ext._extract_for_row("data/docs/T/gone.txt", tmp_path,
                                        cfg=None, doc_timeout=5.0)
    assert (text, method) == ("hello from r2", "text")


def test_the_staged_temp_file_is_cleaned_up_after_a_successful_fallback(
        tmp_path, monkeypatch):
    staged: list[Path] = []
    real_extract_one = ext.extract_one

    def spying_extract_one(path, cfg):
        staged.append(path)
        assert path.exists(), "must extract from the staged file while it exists"
        return real_extract_one(path, cfg)

    monkeypatch.setattr(ext, "extract_one", spying_extract_one)
    monkeypatch.setattr(ext.objstore, "configured", lambda: True)
    monkeypatch.setattr(ext.objstore, "open_stream",
                        lambda rel, **k: _FakeResponse(b"content"))
    ext._extract_for_row("data/docs/T/gone.txt", tmp_path, cfg=None, doc_timeout=5.0)
    assert len(staged) == 1
    assert not staged[0].exists(), "the temp file must not outlive the call"
    assert not staged[0].parent.exists(), "its temp directory must be removed too"


def test_gone_from_disk_and_absent_from_the_object_store_is_still_missing(
        tmp_path, monkeypatch):
    """The honest outcome when a document really is unrecoverable — this must
    not be silently upgraded to a false success."""
    monkeypatch.setattr(ext.objstore, "configured", lambda: True)
    monkeypatch.setattr(ext.objstore, "open_stream", lambda rel, **k: None)
    text, method = ext._extract_for_row("data/docs/T/gone.txt", tmp_path,
                                        cfg=None, doc_timeout=5.0)
    assert (text, method) == ("", "missing")


def test_a_non_200_from_the_object_store_is_missing_not_a_crash(tmp_path, monkeypatch):
    monkeypatch.setattr(ext.objstore, "configured", lambda: True)
    monkeypatch.setattr(ext.objstore, "open_stream",
                        lambda rel, **k: _FakeResponse(b"", status_code=404))
    text, method = ext._extract_for_row("data/docs/T/gone.txt", tmp_path,
                                        cfg=None, doc_timeout=5.0)
    assert (text, method) == ("", "missing")


def test_no_object_store_configured_does_not_even_try(tmp_path, monkeypatch):
    """Every document local is a valid state elsewhere in this project
    (objstore.configured() is False on a box with no R2 credentials); the
    fallback must not raise when there is nowhere to fall back to."""
    monkeypatch.setattr(ext.objstore, "configured", lambda: False)
    monkeypatch.setattr(ext.objstore, "open_stream",
                        lambda *a, **k: pytest.fail("must not call R2 when unconfigured"))
    text, method = ext._extract_for_row("data/docs/T/gone.txt", tmp_path,
                                        cfg=None, doc_timeout=5.0)
    assert (text, method) == ("", "missing")


def test_a_response_closes_even_when_extraction_of_it_fails(tmp_path, monkeypatch):
    resp = _FakeResponse(b"content")
    monkeypatch.setattr(ext.objstore, "configured", lambda: True)
    monkeypatch.setattr(ext.objstore, "open_stream", lambda rel, **k: resp)
    monkeypatch.setattr(ext, "extract_one",
                        lambda path, cfg: (_ for _ in ()).throw(RuntimeError("boom")))
    text, method = ext._extract_for_row("data/docs/T/gone.txt", tmp_path,
                                        cfg=None, doc_timeout=5.0)
    assert (text, method) == ("", "error")
    assert resp.closed
