"""Capture live tender documents through the GePNIC captcha gate.

Validated download flow:

1. GET a document's ``DirectLink`` -> a ``DocDownCaptcha`` page with an inline
   image captcha (``frmCaptcha`` form).
2. Solve the captcha and POST the form. A wrong answer re-renders the captcha
   ("Invalid Captcha"); retry with a fresh one.
3. The captcha is **session-wide**: once solved, the server streams every
   tender's documents without a further challenge, so we solve exactly one
   captcha per run (tracked on ``client.captcha_verified``).

Document links carry a per-render ``sp=`` token, and tokens minted before the
session was verified are stale, so after unlocking we re-fetch each tender's
detail page to get working links — including the "Download as zip file" bundle
that holds the work-item documents. Files stream to ``data/docs/<tender_id>/``
with the server's own filename, SHA-256 and size recorded; the per-document
status filter skips already-captured files on re-runs.
"""

from __future__ import annotations

import hashlib
import io
import logging
import os
import re
import shutil
import zipfile
from pathlib import Path

from .captcha import save_verified_label, solve_image
from .doc_lifecycle import (
    due_clause,
    next_recheck_after,
    note_download_failed,
    record_event,
)
from .db import retry_locked
from .jsf import extract_form
from .http_client import HttpClient
from .parse_detail import parse_detail
from .util import now_iso

log = logging.getLogger("download")

_SAFE = re.compile(r"[^A-Za-z0-9._\-() ]+")
# RFC 6266 Content-Disposition filename (handles filename= and filename*=UTF-8'').
_CD_FNAME = re.compile(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", re.IGNORECASE)


def safe_filename(name: str) -> str:
    name = name.strip().replace("/", "_").replace("\\", "_")
    return _SAFE.sub("_", name)[:200] or "document"


def _looks_like_html(content: bytes, content_type: str) -> bool:
    if "text/html" in (content_type or "").lower():
        return True
    head = content[:512].lstrip().lower()
    return head.startswith(b"<html") or head.startswith(b"<!doctype html")


def _disposition_name(resp) -> str | None:
    """The server's own filename for the download (e.g. 'work_815982.zip')."""
    m = _CD_FNAME.search(resp.headers.get("Content-Disposition", "") or "")
    if not m:
        return None
    from urllib.parse import unquote

    return unquote(m.group(1).strip()) or None


def _verify_session(client: HttpClient, cfg, doc_download_url: str,
                    progress=None) -> bool:
    """Solve the document-download captcha once, marking the session verified.

    The GePNIC captcha is session-wide: a single solved captcha unlocks every
    tender's documents for the rest of the session, so we only do this once per
    run and short-circuit thereafter via ``client.captcha_verified``.
    """
    _p = progress or (lambda msg: log.info(msg))
    if client.captcha_verified:
        return True
    attempts = int(cfg.scrape.get("captcha_attempts", 6))
    manual = bool(cfg.scrape.get("captcha_manual", False))
    host = cfg.host
    for i in range(1, attempts + 1):
        page = client.get(doc_download_url)
        # Already verified upstream: the gate streams the file instead of HTML.
        if not page.headers.get("Content-Type", "").startswith("text/html"):
            client.captcha_verified = True
            return True
        form = extract_form(page.text, "frmCaptcha")
        if not form or not form.get("captcha_src"):
            # No captcha challenge on an HTML page → session already unlocked.
            client.captcha_verified = True
            return True
        _p(f"    captcha attempt {i}/{attempts}…")
        solution = solve_image(form["captcha_src"], manual=manual)
        if not solution:
            _p(f"    attempt {i}: no solution")
            continue
        _p(f"    attempt {i}: trying {solution!r}…")
        fields = dict(form["fields"])
        fields["captchaText"] = solution
        fields["Submit"] = "Submit"
        resp = client.post(host + form["action"], data=fields)
        if "Invalid Captcha" in resp.text:
            _p(f"    attempt {i}: ✗ wrong ({solution!r})")
            continue
        # Server accepted it — verified solution doubles as a free training label.
        saved = save_verified_label(form["captcha_src"], solution, cfg)
        client.captcha_verified = True
        _p(f"    attempt {i}: ✓ captcha solved, session unlocked"
           + (f"  [saved {saved}]" if saved else ""))
        return True
    _p(f"    captcha not solved after {attempts} attempts")
    return False


def _fresh_links(client: HttpClient, cfg, detail_url: str) -> dict[str, str]:
    """Re-parse the detail page in the verified session for working links.

    Document links carry a per-render ``sp=`` token; tokens minted before the
    session was captcha-verified are stale, so we re-fetch the detail page once
    the session is unlocked to obtain links that stream directly (this also
    yields the 'Download as zip file' bundle).
    """
    parsed = parse_detail(client.get(detail_url).text, base_url=cfg.base_url)
    return {d["filename"]: d["download_url"]
            for d in parsed["documents"] if d.get("download_url")}


# RAR bundles are RAR5, which no pure-Python decoder in the dependency set can
# read, so this shells out to bsdtar (libarchive). libarchive was chosen over
# unrar/unar because it is in Ubuntu main with security updates, and already
# reads the zip and 7z cases if they are ever needed here.
#
# Small in number, large in content: only 32 RAR documents exist in the whole
# archive and 27 were lost before capture, but the five held on disk contain 20
# PDFs — 765 kV substation drawings, a geotechnical report, and the three bid
# volumes of a live CMWSSB sewer contract. Left packed, none of that is
# viewable in a browser or reachable by search.
RAR_MAGIC = (b"Rar!\x1a\x07\x00", b"Rar!\x1a\x07\x01\x00")
_BSDTAR_TIMEOUT_S = 600


def is_rar(path: Path) -> bool:
    """True if this file is a RAR archive, by signature rather than suffix."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(8)
    except OSError:
        return False
    return any(head.startswith(m) for m in RAR_MAGIC)


def _rar_members(rar_path: Path):
    """Yield ``(name, bytes)`` for each file in a RAR, or nothing if unreadable.

    Extracted to a temporary directory in one pass rather than a call per
    member: bsdtar has no random access into a solid archive, so per-member
    extraction would re-scan the whole file each time.
    """
    import shutil
    import subprocess
    import tempfile

    if shutil.which("bsdtar") is None:
        log.warning("bsdtar not installed; cannot unpack %s", rar_path.name)
        return
    with tempfile.TemporaryDirectory(prefix="tender-rar-") as tmp:
        try:
            res = subprocess.run(
                ["bsdtar", "-xf", str(rar_path), "-C", tmp],
                capture_output=True, timeout=_BSDTAR_TIMEOUT_S)
        except (subprocess.SubprocessError, OSError) as exc:
            log.warning("unpack rar %s failed: %s", rar_path, exc)
            return
        if res.returncode != 0:
            log.warning("unpack rar %s failed: %s", rar_path,
                        res.stderr[:200].decode("utf-8", "replace"))
            return
        for f in sorted(Path(tmp).rglob("*")):
            if f.is_file():
                try:
                    yield f.name, f.read_bytes()
                except OSError as exc:
                    log.warning("rar member %s unreadable: %s", f.name, exc)


def _zip_members(zip_path: Path):
    """Yield ``(name, bytes)`` for each file in a zip, or nothing if unreadable."""
    import zipfile

    try:
        zf = zipfile.ZipFile(zip_path)
    except Exception as exc:  # noqa: BLE001 - a genuinely unreadable bundle
        log.warning("explode zip %s unreadable: %s", zip_path, exc)
        return
    with zf:
        for m in zf.infolist():
            if m.is_dir():
                continue
            inner = Path(m.filename).name
            if not inner:
                continue
            try:
                yield inner, zf.read(m)
            except Exception as exc:  # noqa: BLE001
                log.warning("zip member %s of %s unreadable: %s",
                            inner, zip_path, exc)


def explode_bundle(conn, cfg, tender_id: str, bundle_path: Path, dest_dir: Path,
                   progress=None) -> int:
    """Unpack a captured zip or RAR bundle into individual captured document rows.

    The bundle contains the work-item files (BOQ, drawings, bid volumes) whose
    individual rows are otherwise 'lost'/'missing'. Each member is written to
    disk and matched to its existing document row by filename (marking it
    captured), or inserted as a new captured doc — so every file is
    individually downloadable, viewable and text-indexed.
    """
    _p = progress or (lambda msg: log.info(msg))
    rar = is_rar(bundle_path)
    members = _rar_members(bundle_path) if rar else _zip_members(bundle_path)
    section = "Extracted from rar" if rar else "Extracted from zip"
    added = 0
    existing = {r["filename"]: r["id"] for r in conn.execute(
        "SELECT id, filename FROM documents WHERE tender_id=?", (tender_id,))}
    existing_lc = {k.lower(): v for k, v in existing.items()}
    sub = dest_dir / "_unzipped"
    sub.mkdir(parents=True, exist_ok=True)
    for inner, data in members:
        # Per-member isolation: one unreadable entry (or one locked write) must
        # not abandon the remaining files. A blanket try/except around the whole
        # loop once swallowed "database is locked" and dropped every member
        # silently — irreplaceable data lost to a log line.
        try:
            target = sub / safe_filename(inner)
            doc_id = existing.get(inner) or existing_lc.get(inner.lower())
            if doc_id is None:
                conn.execute(
                    "INSERT OR IGNORE INTO documents (tender_id, filename, section,"
                    " status, source, first_seen_at) VALUES (?, ?, ?,"
                    " 'pending', 'scraped', ?)",
                    (tender_id, inner, section, now_iso()))
                got = conn.execute(
                    "SELECT id FROM documents WHERE tender_id=? AND filename=?"
                    " AND section=?", (tender_id, inner, section)).fetchone()
                if got is None:
                    continue
                doc_id = got["id"]
                existing[inner] = doc_id
            store_document(conn, cfg, doc_id, target, data, None)
            conn.commit()
            added += 1
        except Exception as exc:  # noqa: BLE001
            log.warning("explode %s member %s failed: %s", bundle_path, inner, exc)
            _p(f"    ↳ ✗ {inner}: {exc}")
    if added:
        _p(f"    ↳ unpacked {added} file(s) from {bundle_path.name}")
    return added


# The old name, kept because callers and tests use it.
explode_zip = explode_bundle


def explode_existing_zips(db_path=None, *, limit: int = 0) -> dict:
    """Backfill: unpack every already-captured zip or RAR bundle into docs."""
    from .config import load_config
    from .db import connect, init_db

    cfg = load_config()
    db_path = db_path or cfg.db_path
    init_db(db_path)
    conn = connect(db_path)
    root = cfg.db_path.parent.parent
    zips = files = 0
    try:
        sql = ("SELECT tender_id, stored_path FROM documents WHERE status='captured' "
               "AND (lower(filename) LIKE '%.zip' OR lower(filename) LIKE '%.rar') "
               "AND stored_path IS NOT NULL")
        rows = conn.execute(sql + (f" LIMIT {int(limit)}" if limit else "")).fetchall()
        for r in rows:
            zp = root / r["stored_path"]
            if not zp.exists():
                continue
            n = explode_bundle(conn, cfg, r["tender_id"], zp, zp.parent)
            if n:
                zips += 1
                files += n
    finally:
        conn.close()
    return {"zips": zips, "files_added": files}


def _fail(conn, row, tender_id: str, reason: str) -> None:
    """Record a failed capture attempt, honouring the retry schedule.

    A captured document being *re-checked* for modification must never be
    downgraded: its bytes are already safe on disk and a transient portal error
    says nothing about them. Only its next re-check is pushed out.
    """
    if row["status"] == "captured":
        conn.execute("UPDATE documents SET recheck_at=? WHERE id=?",
                     (next_recheck_after(), row["id"]))
        return
    note_download_failed(conn, row["id"], tender_id, row["attempts"] or 0, reason)


def download_for_tender(conn, client: HttpClient, cfg, tender_id: str,
                        detail_url: str | None = None, progress=None,
                        recheck_budget: int = 0) -> dict:
    """Capture this tender's outstanding documents, and optionally re-check some.

    Two row sets are fetched in one captcha-verified pass:

    * **missing** — pending/failed rows whose retry schedule says they are due.
      Undue rows are skipped entirely; that is what keeps an unavailable file
      from being probed on every cycle forever.
    * **re-check** — already-captured rows whose bytes are old enough (or whose
      declared size changed on the detail page) to be worth re-downloading and
      hash-comparing, so a quietly re-published document is caught. Bounded by
      ``recheck_budget`` because this is the expensive half.
    """
    _p = progress or (lambda msg: log.info(msg))
    missing = conn.execute(
        "SELECT id, filename, section, download_url, status, attempts FROM documents "
        f"WHERE tender_id=? AND status IN ('pending','failed') AND {due_clause('documents')} "
        "AND download_url IS NOT NULL",
        (tender_id,),
    ).fetchall()
    rechecks = []
    if recheck_budget > 0:
        rechecks = conn.execute(
            "SELECT id, filename, section, download_url, status, attempts FROM documents d"
            " WHERE tender_id=? AND status='captured' AND download_url IS NOT NULL"
            "   AND (recheck_at IS NULL OR datetime(recheck_at) <= datetime('now'))"
            # Explicitly-triggered re-checks (a changed declared size) carry a
            # past timestamp and must outrank the blind never-checked sweep.
            " ORDER BY (recheck_at IS NULL), recheck_at LIMIT ?",
            (tender_id, recheck_budget),
        ).fetchall()
    rows = list(missing) + list(rechecks)
    if not rows:
        return {"captured": 0, "failed": 0, "rechecked": 0, "modified": 0}

    dest_dir = Path(cfg.docs_dir) / tender_id
    dest_dir.mkdir(parents=True, exist_ok=True)
    captured = failed = rechecked = modified = 0

    # Since 2026-12-06 tntenders serves documents through its JSON service:
    # one captcha per document, no session-wide unlock, and no page links to
    # refresh. Rows still holding an old page link are left for the detail
    # re-read to replace (it rewrites download_url for every listed file).
    from .gepnic import Api, is_doc_url, is_tntenders
    api = None
    if is_tntenders(cfg):
        api = Api(client)
        rows = [r for r in rows if is_doc_url(r["download_url"])]
        if not rows:
            return {"captured": 0, "failed": 0, "rechecked": 0, "modified": 0}
    # Solve the captcha once for the whole session, then fetch fresh links.
    if api is None and not _verify_session(client, cfg, rows[0]["download_url"], progress=_p):
        for row in rows:
            _fail(conn, row, tender_id, "captcha_unsolved")
        conn.commit()
        return {"captured": 0, "failed": len(missing), "rechecked": 0,
                "modified": 0, "reason": "captcha_unsolved"}

    link_map: dict[str, str] = {}
    if detail_url and api is None:
        try:
            link_map = _fresh_links(client, cfg, detail_url)
        except Exception as exc:  # noqa: BLE001
            log.debug("fresh-link refetch failed for %s: %s", tender_id, exc)
    # Fall back to stored links (valid for tenders fetched while already verified).
    for row in rows:
        link_map.setdefault(row["filename"], row["download_url"])

    for row in rows:
        is_recheck = row["status"] == "captured"
        url = row["download_url"] if api is not None else link_map.get(row["filename"])
        if not url:
            _fail(conn, row, tender_id, "no_download_link")
            conn.commit()   # not left open across the next document's request
            if not is_recheck:
                failed += 1
                _p(f"    {row['filename']}  ✗ no download link")
            continue
        try:
            _p(f"    {row['filename']}  {'re-checking' if is_recheck else 'downloading'}…")
            resp = api.download(url) if api is not None else client.get(url)
            content = resp.content
            ctype = resp.headers.get("Content-Type", "")
            # Each write below is its own short transaction, retried when the
            # database is busy. The bytes are in hand and the portal may
            # delete them at close: a busy moment used to fail this INSERT,
            # which marked the document failed and dropped what had been
            # downloaded. Retrying is safe because a lock error is raised by
            # a transaction's first write, before anything is on disk.
            retry_locked(conn, lambda: conn.execute(
                "INSERT INTO fetch_log (url, tender_id, http_status, kind, fetched_at)"
                " VALUES (?, ?, ?, 'document', ?)",
                (url, tender_id, resp.status_code, now_iso())),
                what=f"log {tender_id}/{row['filename']}")
            if resp.status_code != 200 or _looks_like_html(content, ctype):
                _fail(conn, row, tender_id, f"http_{resp.status_code}")
                if not is_recheck:
                    failed += 1
                    _p(f"    {row['filename']}  ✗ bad response ({resp.status_code})")
                conn.commit()
                continue
            # Prefer the server's own filename (gives the real zip name).
            fname = safe_filename(_disposition_name(resp) or row["filename"])
            target = dest_dir / fname
            outcome = retry_locked(
                conn, lambda: store_document(conn, cfg, row["id"], target,
                                             content, ctype),
                what=f"store {tender_id}/{row['filename']}")
            size_kb = len(content) // 1024
            if is_recheck:
                rechecked += 1
                if outcome == "modified":
                    modified += 1
                    _p(f"    {fname}  ⟳ MODIFIED, previous version preserved")
            else:
                captured += 1
                _p(f"    {fname}  ✓ {size_kb} KB")
            # A zip bundle holds the otherwise-missing work-item files; unpack it.
            # Unchanged bundles are skipped: their members cannot have changed.
            if outcome != "unchanged" and (fname.lower().endswith((".zip", ".rar"))
                                           or "zip" in (ctype or "").lower()
                                           or is_rar(target)):
                captured += explode_bundle(conn, cfg, tender_id, target, dest_dir, _p)
        except Exception as exc:  # noqa: BLE001
            log.warning("download failed %s/%s: %s", tender_id, row["filename"], exc)
            try:
                conn.rollback()
                retry_locked(conn, lambda: _fail(conn, row, tender_id, str(exc)[:200]),
                             what=f"record failure {tender_id}/{row['filename']}")
            except Exception as exc2:  # noqa: BLE001 - the row stays due; next pass retries
                log.warning("could not record the failure for %s/%s: %s",
                            tender_id, row["filename"], exc2)
            if not is_recheck:
                failed += 1
            _p(f"    {row['filename']}  ✗ {exc}")
        conn.commit()
    return {"captured": captured, "failed": failed, "rechecked": rechecked,
            "modified": modified}


class VersionPreservationError(RuntimeError):
    """Raised when a superseded file could not be safely copied aside.

    Losing the previous version is not an acceptable outcome, so the new bytes
    are refused rather than written over an unpreserved predecessor.
    """


def _preserve_previous(conn, cfg, row, doc_id: int) -> str | None:
    """Copy the currently-stored file aside and record it in document_versions.

    Copy, never move: the live ``stored_path`` stays valid for the web app and
    for anything already linking to it, and nothing under data/docs is removed.
    The old bytes are re-hashed from disk rather than trusted from the DB, so the
    version row describes what was actually archived.
    """
    root = cfg.db_path.parent.parent
    old_rel = row["stored_path"]
    if not old_rel:
        return None
    old_path = root / old_rel
    if not old_path.exists():
        # Nothing to preserve; the integrity pass will already have flagged this.
        return None

    old_bytes_sha = hashlib.sha256()
    with open(old_path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            old_bytes_sha.update(chunk)
    old_sha = old_bytes_sha.hexdigest()

    versions = old_path.parent / "versions"
    versions.mkdir(parents=True, exist_ok=True)
    stamp = re.sub(r"[^0-9T]", "", (row["downloaded_at"] or now_iso()))[:15]
    vpath = versions / f"{stamp}_{old_sha[:12]}_{old_path.name}"
    if not vpath.exists():
        shutil.copy2(old_path, vpath)
    if vpath.stat().st_size != old_path.stat().st_size:
        raise VersionPreservationError(f"short copy of {old_path} -> {vpath}")

    conn.execute(
        "INSERT OR IGNORE INTO document_versions (document_id, tender_id, filename,"
        " sha256, byte_size, stored_path, content_type, captured_at, superseded_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (doc_id, row["tender_id"], row["filename"], old_sha,
         vpath.stat().st_size, str(vpath.relative_to(root)), row["content_type"],
         row["downloaded_at"], now_iso()),
    )
    return old_sha


def _archive_fingerprint(data: bytes) -> str | None:
    """Content identity of a zip, ignoring when it was generated.

    The portal's "download as zip" bundles are built server-side on demand and
    embed the moment of generation in every member's header, so re-fetching an
    unchanged bundle returns different bytes every time. Comparing raw sha256
    therefore reported a re-publication on every freshness re-check: measured
    across the archive, 495 of 498 preserved "versions" were this — same member
    names, same sizes, same CRCs, a different timestamp. Zero zip versions had
    genuinely different contents.

    That noise is not merely untidy. The version chain exists to catch a
    specification quietly edited mid-bid, which is among the most serious things
    this archive can find; burying the real ones under hundreds of false ones
    destroys the signal, and the page said "Replaced on the portal" about
    tenders where nothing had been replaced.

    So a zip is identified by what it contains — each member's name, size and
    CRC-32 — and not by its bytes. Returns None for anything that is not a
    readable zip, where the raw hash is the right answer.
    """
    if not data[:2] == b"PK":
        return None
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            members = sorted((i.filename, i.file_size, i.CRC) for i in z.infolist())
    except (zipfile.BadZipFile, OSError, RuntimeError):
        return None
    digest = hashlib.sha256()
    for name, size, crc in members:
        digest.update(f"{name}\x00{size}\x00{crc}\x00".encode("utf-8", "replace"))
    return "zipc:" + digest.hexdigest()


def store_document(conn, cfg, doc_id: int, target: Path, content: bytes,
                   content_type: str | None) -> str:
    """Write captured bytes for a document, versioning any predecessor.

    Returns 'new' | 'unchanged' | 'modified'. A re-published document is the
    whole point of the version chain — a specification quietly edited mid-bid is
    what this archive exists to catch — so the previous file is copied aside
    *before* anything is written.
    """
    sha = hashlib.sha256(content).hexdigest()
    row = conn.execute(
        "SELECT id, tender_id, filename, sha256, stored_path, content_type,"
        " downloaded_at, status, discarded_at FROM documents WHERE id=?",
        (doc_id,)).fetchone()
    prev_sha = row["sha256"] if row else None

    # A server-generated zip re-hashes differently every fetch; compare what it
    # holds instead (see _archive_fingerprint). Falls back to the raw hash for
    # everything else, and for a zip we cannot read.
    same = prev_sha == sha
    if not same and prev_sha and row and row["stored_path"]:
        fp_new = _archive_fingerprint(content)
        if fp_new is not None:
            old_path = cfg.db_path.parent.parent / row["stored_path"]
            try:
                same = fp_new == _archive_fingerprint(old_path.read_bytes())
            except OSError:
                same = False
            if same:
                log.debug("%s: zip re-generated with identical contents; "
                          "not a new version", row["filename"])

    outcome = "new"
    if prev_sha and same:
        outcome = "unchanged"
    elif prev_sha:
        _preserve_previous(conn, cfg, row, doc_id)
        outcome = "modified"

    now = now_iso()
    # "Unchanged" is only a reason to skip the write if we are actually still
    # holding the bytes. For a released document we are not: retention deleted
    # the local file and the R2 object, and the row serves a 410. Re-fetching
    # such a document returns byte-identical content, so this branch declared
    # it unchanged and wrote nothing — leaving it released, with the bytes we
    # had just downloaded thrown away.
    #
    # That made every recovery path silently ineffective. On 2026-09-07 a
    # re-probe of 1,399 tenders whose award documents exist in neither R2,
    # Drive nor local disk reported all of them recovered and restored exactly
    # none: the fetch succeeded, the sha matched, and the function returned
    # here. The count of unrecoverable documents did not move by one.
    #
    # Deliberately keyed on discarded_at rather than on the file being absent.
    # A document reclaimed to R2 also has no local file, but it is held and
    # servable, and rewriting it on every recheck would refill the disk that
    # reclaim exists to free.
    still_held = row is None or row["discarded_at"] is None
    if outcome == "unchanged" and still_held:
        # Nothing was written, so stored_path must keep pointing at the file
        # that actually exists — re-checks are told the bytes are still good and
        # when to look again, and nothing else about the row moves.
        conn.execute(
            "UPDATE documents SET verified_at=?, recheck_at=?, attempts=0,"
            " next_attempt_at=NULL, last_attempt_at=? WHERE id=?",
            (now, next_recheck_after(), now, doc_id),
        )
        return outcome

    target.parent.mkdir(parents=True, exist_ok=True)
    # Written aside and renamed: a process stopped mid-write (a shutdown ends
    # worker threads where they stand) must not leave a truncated file under
    # a row that says the document is held.
    part = target.with_name(target.name + ".part")
    part.write_bytes(content)
    os.replace(part, target)
    rel = str(target.relative_to(cfg.db_path.parent.parent))
    conn.execute(
        # discarded_at is cleared because holding the bytes is exactly what it
        # denies: a document whose file we have just written is held, whatever
        # an earlier retention pass decided. Without this, a re-fetched
        # document would keep serving the "we no longer store this" 410 while
        # its file sat on disk.
        "UPDATE documents SET status='captured', stored_path=?, byte_size=?,"
        " sha256=?, content_type=?, downloaded_at=?, attempts=0,"
        " next_attempt_at=NULL, last_attempt_at=?, verified_at=?, recheck_at=?,"
        " discarded_at=NULL, version_count=version_count + ? WHERE id=?",
        (rel, len(content), sha, content_type, now, now, now,
         next_recheck_after(), 1 if outcome == "modified" else 0, doc_id),
    )
    if outcome == "modified":
        # Stale extracted text would otherwise keep describing the old file;
        # dropping the row re-queues it for the next extraction pass.
        conn.execute("DELETE FROM doc_text WHERE document_id=?", (doc_id,))
        record_event(conn, doc_id, row["tender_id"], "version_captured",
                     f"{prev_sha[:12]} -> {sha[:12]}", at=now)
    elif outcome == "new":
        record_event(conn, doc_id, row["tender_id"] if row else None,
                     "captured", sha[:12], at=now)
    elif outcome == "unchanged":
        # Reached only via the released path above: same bytes, but this
        # archive is holding them again rather than serving a 410 for them.
        record_event(conn, doc_id, row["tender_id"] if row else None,
                     "recaptured", sha[:12], at=now)
    return outcome


def _mark_captured(conn, doc_id, target: Path, content: bytes, cfg, content_type):
    """Back-compat shim: write + record, versioning any predecessor."""
    return store_document(conn, cfg, doc_id, target, content, content_type)
