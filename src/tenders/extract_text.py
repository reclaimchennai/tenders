"""Extract searchable text from captured documents.

Strategy per file type:
* PDF: read the embedded text layer first (pdfplumber). If a page yields too few
  characters it is treated as scanned and OCR'd (pdf2image -> Tesseract).
* Spreadsheets: openpyxl for the OOXML family, xlrd for legacy BIFF .xls.
* Plain text / CSV: decoded as-is.
Everything else is recorded as ``unsupported:<ext>``. Extraction is incremental:
only captured documents without a doc_text row are processed.

Every document processed gets a doc_text row **even when it yields no text** —
that row is what keeps the file out of the next pass's queue. Without it a
missing file, an unsupported type or a hard parse failure is re-selected on
every cycle forever, and (because the queue is a bare ``LIMIT``) starves the
documents behind it.
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import logging
import re
import signal
import tempfile
import threading
import time
from pathlib import Path

from . import objstore
from .config import load_config
from .db import init_db
from .index_fts import (
    begin_immediate,
    commit,
    ensure_docs_fts_aligned,
    index_document,
    open_writer,
)
from .util import now_iso

log = logging.getLogger("extract")

# The live scraper holds write locks for seconds at a time; db.connect() sets no
# busy_timeout, so without this an extraction pass dies on "database is locked"
# mid-batch and the whole backlog silently stops advancing.
BUSY_TIMEOUT_MS = 30_000

# Wall-clock ceiling per document. max_ocr_pages bounds page count but not the
# time a single pathological page can burn inside poppler/tesseract, and one
# such file must not stall a multi-hour catch-up.
DEFAULT_DOC_TIMEOUT_S = 1200

# Pages rendered per pdf2image call. Rendering page-at-a-time re-parses the
# whole PDF once per page (O(n) poppler startups for an n-page scan); batching
# amortises that, while a small batch keeps peak image RAM bounded.
OCR_BATCH_PAGES = 8

# Pages read per pdfplumber document handle (see _extract_pdf).
PDF_PAGE_CHUNK = 20

# Time budget for the OCR phase of a single PDF. max_ocr_pages bounds how many
# pages are OCR'd but not how long each takes, and an A0 drawing can be a minute
# on its own. Exceeding this stops OCR and keeps whatever the text layer and the
# completed pages produced, rather than letting the hard per-document timeout
# throw all of it away.
OCR_BUDGET_S = 600

# Guard against a single corrupt/generated file producing runaway text.
MAX_TEXT_CHARS = 8_000_000
# A per-document write transaction longer than this is logged.
SLOW_WRITE_S = 5.0

# Documents handed to one worker pool before it is torn down and recreated.
# Tearing the pool down periodically is what recycles workers; the obvious
# alternative, ProcessPoolExecutor(max_tasks_per_child=...), silently switches
# the start method to "spawn" and deadlocked this pass with no output at all.
#
# Lowered from 100 on 2026-09-15. The OCR path leaks steadily inside the
# workers — measured at roughly 40 MB/s across three of them, linear and
# unbounded, 0.03 GB to 3.86 GB in ninety seconds on a batch of scanned stage
# summaries. Recycling is the only thing that gives that memory back, so what
# matters is how long a pool generation lives, not how large the cap is: at
# 100 documents a generation outlived every ceiling it was given, taking out a
# 3G cap and then a 5G one in about three minutes each.
#
# 25 keeps a generation to roughly fifteen seconds of OCR, so peak sits near
# 3.6 GB against the 5G cap. The cost is four times as many pool creations —
# about 0.3s each, a rounding error against a 900s slice.
SLICE_SIZE = 25

# Address-space ceiling per worker. A single 17 MB scanned PDF drives pdfplumber
# past 2 GB, and several workers doing that at once would take the whole box
# down — including the live scraper, whose captures are unrepeatable. Exceeding
# the cap raises MemoryError inside one worker, which is recorded as an ordinary
# per-document 'error'.
# Must also satisfy workers * this + parent <= the unit's MemoryMax, or the
# per-worker guard cannot fire before the cgroup kills everything: at 3 workers
# and 2.5 GB apiece that is 7.5 GB against a 5 GB cap, so the limit protecting
# against one runaway document could never be reached. 1.4 GB still clears the
# 2 GB one 17 MB scanned PDF drives pdfplumber to.
WORKER_ADDRESS_SPACE_BYTES = 1_400_000_000

# Methods that represent "we could not get text this time" and are therefore
# safe to re-attempt when the caller asks for a retry pass.
# "deferred" is a fetch that failed for transport reasons rather than
# because the document is gone — always worth another attempt.
RETRYABLE_METHODS = ("error", "missing", "timeout", "deferred")

# How long a failed document waits before a retry pass takes it again.
#
# Retry passes run every few cycles and used to take every failed document
# every time. On 2026-10-03 all 261 'error' rows had been re-attempted that
# same day: corrupt PDFs ("No /Root object!") that fail identically on every
# attempt, each one fetched from R2 again for the purpose — a billed GET per
# document per pass, forever. 'error' and 'timeout' are properties of the file
# and repeat; 'missing' and 'deferred' are usually transport and clear within
# hours, so they come back sooner.
RETRY_BACKOFF_HOURS = {"error": 24 * 7, "timeout": 24 * 7,
                       "missing": 6, "deferred": 6}


class ExtractTimeout(Exception):
    pass


@contextlib.contextmanager
def _time_limit(seconds: float):
    """Abort the enclosed work after ``seconds`` using SIGALRM.

    Only usable on the main thread; elsewhere (and when disabled) this is a
    no-op rather than an error, since a missing timeout is far better than
    refusing to extract at all.
    """
    if seconds <= 0 or threading.current_thread() is not threading.main_thread():
        yield
        return

    def _fire(_signum, _frame):
        raise ExtractTimeout(f"exceeded {seconds:.0f}s")

    previous = signal.signal(signal.SIGALRM, _fire)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def _sniff(path: Path) -> str:
    """Container format from magic bytes.

    GePNIC filenames lie routinely — BOQ files named .xls are often real .xlsx
    and vice versa — so the parser is chosen by content, not by suffix.
    """
    try:
        with open(path, "rb") as fh:
            head = fh.read(8)
    except OSError:
        return ""
    if head[:4] == b"PK\x03\x04":
        return "zip"
    if head[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return "ole2"
    if head[:4] == b"%PDF":
        return "pdf"
    if head[:4] == b"Rar!":
        return "rar"
    return ""


def _contiguous_batches(pages: list[int], size: int):
    """Group sorted page indexes into runs of consecutive pages, capped at
    ``size`` so each pdf2image call renders one contiguous range."""
    batch: list[int] = []
    for p in pages:
        if batch and (p != batch[-1] + 1 or len(batch) >= size):
            yield batch
            batch = []
        batch.append(p)
    if batch:
        yield batch


# pdfminer emits "(cid:123)" for a glyph whose font gives no way to tell what
# character it is — no ToUnicode CMap, no standard encoding. The placeholder
# carries no information, but it is *text*, and a page full of it is long. That
# is enough to defeat a page-emptiness test based on length, which is how 3,383
# documents came to be stored with a text layer that is largely unreadable —
# 1,697 of them more than half junk, 5.1 million placeholders across the
# archive. Such a page is exactly as unreadable as a scan and has to take the
# same route: OCR the rendered image.
_CID_PLACEHOLDER = re.compile(r"\(cid:\d+\)")


def _readable_len(text: str) -> int:
    """Length of ``text`` counting only characters that carry meaning.

    Used instead of len() for the is-this-page-empty test so that a page whose
    every glyph failed to resolve is treated as the blank it effectively is.
    """
    return len(_CID_PLACEHOLDER.sub("", text).strip())


def cid_junk_ratio(text: str) -> float:
    """Share of ``text`` that is unresolvable glyph placeholders.

    Lets the backfill pick out already-stored extractions that predate the
    fallback above, without re-reading every PDF in the archive.
    """
    if not text:
        return 0.0
    return sum(len(m) for m in _CID_PLACEHOLDER.findall(text)) / len(text)


# A page this much unresolvable is worth re-reading with OCR even though it
# carries readable text too: what OCR costs on the readable part is a little
# fidelity, what it recovers on the rest is the difference between text and
# nothing. Measured over the archive, 2,131 documents are in this state — the
# junk is interspersed with a real English header, so no page ever looks empty.
CID_PAGE_RATIO = 0.30


def _needs_ocr(text: str, min_chars: int) -> bool:
    """Whether this page's text layer is too poor to keep.

    Two ways it can be. Empty of readable characters is the classic scan. The
    second is a page that is *long* but substantially unresolvable glyphs.

    Legacy-Tamil pages are deliberately excluded from the second test even when
    they carry some unresolvable glyphs. Their text is not lost, only encoded,
    and tamil_legacy.py converts it exactly; OCR would read Tamil script with
    English training data and return confident nonsense. Measured on
    NITE2-Buildings.pdf, whose Tamil converts cleanly, OCR produced
    "Camus =penm_Al Guiraflufused Life QUUBSLUYsToN".
    """
    from .tamil_legacy import looks_legacy

    if _readable_len(text) < min_chars:
        return True
    return cid_junk_ratio(text) > CID_PAGE_RATIO and not looks_legacy(text)


def _extract_pdf(path: Path, cfg) -> tuple[str, str]:
    import pdfplumber

    ocr_cfg = cfg.ocr
    min_chars = int(ocr_cfg["min_chars_per_page"])
    max_ocr = int(ocr_cfg["max_ocr_pages"])
    ocr_enabled = bool(ocr_cfg["enabled"])

    with pdfplumber.open(path) as pdf:
        n_pages = len(pdf.pages)
    texts: list[str] = [""] * n_pages
    scanned_pages: list[int] = []

    # Reopened per chunk rather than read in one pass: pdfminer caches every
    # indirect object it resolves for the lifetime of the document, so an
    # 828-page tender drawing set climbs past 2 GB before it finishes. Closing
    # the document every PDF_PAGE_CHUNK pages holds that near 120 MB.
    for start in range(0, n_pages, PDF_PAGE_CHUNK):
        wanted = list(range(start + 1, min(start + PDF_PAGE_CHUNK, n_pages) + 1))
        with pdfplumber.open(path, pages=wanted) as pdf:
            for offset, page in enumerate(pdf.pages):
                i = (page.page_number - 1) if page.page_number else (start + offset)
                try:
                    t = page.extract_text() or ""
                except Exception as exc:  # noqa: BLE001
                    # One unparseable page must not cost us the other 827.
                    log.debug("page %d of %s unreadable: %s", i, path.name, exc)
                    t = ""
                finally:
                    with contextlib.suppress(Exception):
                        page.flush_cache()
                if 0 <= i < n_pages:
                    texts[i] = t
                if _needs_ocr(t, min_chars):
                    scanned_pages.append(i)
    scanned_pages.sort()

    method = "pdf_layer"
    if scanned_pages and ocr_enabled and _tesseract_ok():
        try:
            import tempfile

            from pdf2image import convert_from_path
            from PIL import Image
            import pytesseract

            done = 0
            deadline = time.monotonic() + OCR_BUDGET_S
            for batch in _contiguous_batches(scanned_pages[:max_ocr], OCR_BATCH_PAGES):
                if time.monotonic() > deadline:
                    log.warning("OCR budget spent on %s after %d page(s)",
                                path.name, done)
                    break
                # Rendered to disk rather than memory: tender drawings are
                # routinely A0/A1, and one such page at 200 dpi is ~180 MB
                # decoded — a batch of them held in RAM was enough to push this
                # box towards the OOM killer.
                with tempfile.TemporaryDirectory(prefix="tender-ocr-") as tmp:
                    pages = convert_from_path(
                        path, first_page=batch[0] + 1, last_page=batch[-1] + 1,
                        dpi=200, output_folder=tmp, paths_only=True,
                    )
                    # pytesseract writes the image out as its own temp PPM
                    # before shelling out, and it takes that path from
                    # tempfile's default — the system temp dir, outside the
                    # TemporaryDirectory above. When OCR_BUDGET_S or the
                    # per-document timeout fires mid-call, or a worker is
                    # killed, that file is orphaned: at 200 dpi an A0 drawing
                    # is a 178 MB PPM, and 19 of them had accumulated to 2.5 GB
                    # by 2026-09-08, growing about one an hour on a disk that
                    # was down to 13 GB.
                    #
                    # Pointing tempfile at our own directory puts the PPM
                    # inside the tree that is removed when this block exits,
                    # however it exits. Process-local and restored immediately;
                    # extraction workers are single-threaded processes, so
                    # there is no other user of this global to disturb.
                    prev_tmpdir = tempfile.tempdir
                    tempfile.tempdir = tmp
                    try:
                        for offset, image_path in enumerate(pages):
                            page_no = batch[0] + offset
                            if page_no >= len(texts):
                                continue
                            with Image.open(image_path) as image:
                                texts[page_no] = pytesseract.image_to_string(
                                    _fit_for_ocr(image, path.name))
                            done += 1
                    finally:
                        tempfile.tempdir = prev_tmpdir
            # Only claim 'ocr' if OCR actually contributed; a failed attempt
            # left the text layer in place and should be labelled as such.
            if done:
                method = "ocr"
        except ExtractTimeout:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("OCR failed for %s: %s", path.name, exc)
    return "\n".join(texts).strip(), method


_ALL = 10 ** 7  # no row or column cap: extraction reads the whole sheet


def _sheet_text(sheets) -> str:
    out: list[str] = []
    for name, rows, _total in sheets:
        out.append(f"# {name}")
        for row in rows:
            cells = [c for c in row if c.strip()]
            if cells:
                out.append("\t".join(cells))
    return "\n".join(out).strip()


def _extract_xlsx(path: Path) -> tuple[str, str]:
    """Only what a reader sees (sheets.py: the same rules as the viewer)."""
    from openpyxl import load_workbook

    from .sheets import xlsx_sheets

    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        return _sheet_text(xlsx_sheets(wb, lambda v: "" if v is None else str(v),
                                       max_rows=_ALL, max_cols=_ALL)), "xlsx"
    finally:
        wb.close()


def _extract_xls(path: Path) -> tuple[str, str]:
    """Only what a reader sees: a GePNIC BoQ's placeholder sheet, hidden
    rows and columns, and the template's sample data are left out (sheets.py)."""
    from .sheets import open_xls, xls_sheets

    book = open_xls(path)
    try:
        return _sheet_text(xls_sheets(book, lambda ws, r, c: str(ws.cell_value(r, c)),
                                      max_rows=_ALL, max_cols=_ALL)), "xls"
    finally:
        book.release_resources()


def _extract_plain(path: Path) -> tuple[str, str]:
    data = path.read_bytes()[:MAX_TEXT_CHARS]
    for encoding in ("utf-8", "utf-16", "cp1252"):
        try:
            return data.decode(encoding).strip(), "text"
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace").strip(), "text"


# Decoded pixels one page may occupy before OCR. A tender drawing at 200 dpi
# is routinely A0/A1, and on 2026-09-08 one rendered to 92,607,408 pixels —
# about 278 MB decoded as RGB. Two workers reached it at once and the unit's
# 3 GB MemoryMax fired.
#
# That alone would be survivable; MemoryMax plus Restart=on-failure exists to
# absorb exactly that, and the box had taken roughly one such kill an hour for
# a day without trouble. What made it an outage is that the killed process
# leaves its half-built page renders behind, and the restart picks the same
# document and dies the same way: twelve kills in the 02:00 hour, about 530 MB
# of orphaned temp each, which took the disk from 19 GB free to 1.7 GB.
# A poison document is not a rare event to ride out, it is a loop.
#
# 40 MP is roughly A0 at 150 dpi — comfortably readable for OCR, and small
# enough that three workers on the largest pages stay well inside the cap.
OCR_MAX_PIXELS = 40_000_000


def _fit_for_ocr(image, name: str):
    """Downscale a page that is too large to OCR safely. Never skips it.

    Downscaled rather than skipped because the alternative is losing the
    document's text entirely, and the pages that trip this are site plans and
    schedules — exactly the drawings a reader is most likely to want searched.
    LANCZOS keeps small type legible at the ratios involved here.
    """
    w, h = image.size
    if w * h <= OCR_MAX_PIXELS:
        return image
    from PIL import Image as _Image

    scale = (OCR_MAX_PIXELS / float(w * h)) ** 0.5
    new = (max(1, int(w * scale)), max(1, int(h * scale)))
    log.info("%s: page is %d MP, downscaling to %d MP for OCR",
             name, w * h // 1_000_000, new[0] * new[1] // 1_000_000)
    return image.resize(new, _Image.LANCZOS)


def _tesseract_ok() -> bool:
    from .captcha import tesseract_available

    return tesseract_available()


def extract_one(path: Path, cfg) -> tuple[str, str]:
    """Return ``(text, method)`` for one file. Never raises for content reasons;
    a parse failure becomes ``('', 'error')`` so the caller can record it."""
    ext = path.suffix.lower()
    kind = _sniff(path)
    try:
        if ext == ".pdf" or kind == "pdf":
            return _extract_pdf(path, cfg)
        if ext in (".xlsx", ".xlsm") or (ext == ".xls" and kind == "zip"):
            return _extract_xlsx(path)
        if ext == ".xls":
            try:
                return _extract_xls(path)
            except Exception:
                # Some "legacy" BOQ files are OOXML or SpreadsheetML with an
                # .xls suffix that also fails the magic-byte sniff.
                return _extract_xlsx(path)
        if ext in (".txt", ".csv", ".tsv", ".xml", ".json"):
            return _extract_plain(path)
        if ext == ".zip":
            # download_docs.explode_zip already unpacks every bundle member into
            # its own captured document row, so the members are indexed
            # individually. Re-reading the archive here would only duplicate
            # them; the row exists purely to retire the zip from the queue.
            return "", "zip-bundle"
        if ext == ".rar" or kind == "rar":
            # Same standing as a zip: download_docs.explode_bundle unpacks every
            # member into its own captured document row via bsdtar, so the
            # members are indexed individually and re-reading the archive here
            # would only duplicate them. The row exists to retire the bundle
            # from the queue.
            return "", "rar-bundle"
    except ExtractTimeout:
        raise
    except Exception as exc:  # noqa: BLE001
        log.warning("extract error %s: %s", path.name, exc)
        return "", "error"
    return "", f"unsupported:{ext.lstrip('.') or 'noext'}"


def _extract_for_row(rel: str, root: Path, cfg, doc_timeout: float) -> tuple[str, str]:
    """Resolve one queued document to ``(text, method)``, absorbing every
    failure mode into a recordable method so the caller always writes a row.

    Falls back to the object store when the local copy is gone. Found on
    2026-09-04: 218,192 documents — the largest single outcome in doc_text
    after the two real success methods combined — were permanently stuck as
    'missing' with no path back to them, because this read only ever looked
    at local disk. Nothing here was actually lost: a random sample of ten
    'missing' rows was ten-for-ten present in R2. tenders-reclaim frees a
    local copy the moment R2 has verified bytes, with no regard for whether
    extraction has run yet, and the original 2026-09-02 migration deleted
    515,427 local files in one step — either alone was enough to leave a
    genuinely captured, genuinely preserved document with nothing on this
    disk for extraction to read.
    """
    path = root / rel
    if path.exists():
        try:
            with _time_limit(doc_timeout):
                return extract_one(path, cfg)
        except ExtractTimeout as exc:
            log.warning("extract timed out for %s: %s", rel, exc)
            return "", "timeout"
        except Exception as exc:  # noqa: BLE001
            # Per-document isolation: nothing a single file does may end the
            # pass, but it must leave a visible trace.
            log.warning("extract failed for %s: %s", rel, exc)
            return "", "error"

    if not objstore.configured():
        log.warning("captured file absent on disk: %s", rel)
        return "", "missing"

    # extract_one dispatches on path.suffix and reads real files (pdfplumber,
    # openpyxl, tesseract via a temp PPM), so the object is staged to a real
    # file with the original name rather than taught to accept bytes — the
    # smaller, safer change, and it keeps this fallback path exercising the
    # exact same extraction code as the ordinary local-file one.
    #
    # fetch_bytes rather than open_stream because the two failure modes must
    # not be recorded the same way. 'absent' means the bucket really does not
    # have it, which is a fact about the archive worth storing. 'error' means
    # the network just failed, which is a fact about the last thirty seconds —
    # and on 2026-09-05 recording it as 'missing' wrote that verdict onto
    # 257,458 documents in a single hour during one transient outage, every
    # sampled one of which was in R2 the whole time.
    data, reason = objstore.fetch_bytes(rel)
    if reason == "absent":
        log.warning("captured file absent on disk and not in the object"
                    " store: %s", rel)
        return "", "missing"
    if reason != "ok" or data is None:
        return "", "deferred"
    tmp_dir = Path(tempfile.mkdtemp(prefix="extract-r2-"))
    tmp_path = tmp_dir / Path(rel).name
    tmp_path.write_bytes(data)
    try:
        with _time_limit(doc_timeout):
            return extract_one(tmp_path, cfg)
    except ExtractTimeout as exc:
        log.warning("extract timed out for %s (from object store): %s", rel, exc)
        return "", "timeout"
    except Exception as exc:  # noqa: BLE001
        log.warning("extract failed for %s (from object store): %s", rel, exc)
        return "", "error"
    finally:
        import shutil
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _init_worker() -> None:
    import os
    import resource

    # Tesseract defaults to OpenMP across all cores, so N workers each spawn N
    # threads and spend more time contending than recognising — and this box
    # also runs the live scraper. One thread per worker keeps the parallelism
    # where we control it.
    os.environ.setdefault("OMP_THREAD_LIMIT", "1")

    _soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    cap = WORKER_ADDRESS_SPACE_BYTES
    if hard != resource.RLIM_INFINITY:
        cap = min(cap, hard)
    with contextlib.suppress(ValueError, OSError):
        resource.setrlimit(resource.RLIMIT_AS, (cap, hard))


def _worker(args: tuple[int, str, str, float]) -> tuple[int, str, str]:
    doc_id, rel, root, doc_timeout = args
    text, method = _extract_for_row(rel, Path(root), load_config(), doc_timeout)
    return doc_id, text, method


def _extract_slice(slice_rows, root: Path, cfg, doc_timeout: float, workers: int):
    """Yield ``(doc_id, text, method)`` for a slice, in parallel when asked.

    Parsing and OCR are CPU-bound and wholly independent per file, so a process
    pool is the one place real speed is available. A fresh pool per slice keeps
    a worker crash (poppler and tesseract are native code) contained: the slice
    falls back to in-process extraction instead of losing the whole run.
    """
    if workers <= 1:
        for row in slice_rows:
            text, method = _extract_for_row(row["stored_path"], root, cfg, doc_timeout)
            yield row["id"], text, method
        return

    from concurrent.futures import ProcessPoolExecutor, as_completed
    from concurrent.futures.process import BrokenProcessPool

    payload = [(r["id"], r["stored_path"], str(root), doc_timeout) for r in slice_rows]
    done: set[int] = set()
    try:
        with ProcessPoolExecutor(max_workers=workers, initializer=_init_worker) as pool:
            # as_completed, not map: map yields in submission order, so a single
            # 800-page document at the head of a slice would hold back every
            # result behind it — and with them the commits that make a
            # multi-hour run resumable.
            futures = [pool.submit(_worker, item) for item in payload]
            for fut in as_completed(futures):
                doc_id, text, method = fut.result()
                done.add(doc_id)
                yield doc_id, text, method
    except BrokenProcessPool as exc:
        log.warning("worker pool died (%s); finishing slice in-process", exc)
        for row in slice_rows:
            if row["id"] in done:
                continue
            text, method = _extract_for_row(row["stored_path"], root, cfg, doc_timeout)
            yield row["id"], text, method


# A stored extraction is worth redoing when this much of it is unresolvable
# glyph placeholders. Well under the p50 of 30% measured across the affected
# documents, because anything above a few percent means the text layer was
# already failing and OCR can only improve on it.
CID_REDO_RATIO = 0.05


def _cid_junk_ids(conn, threshold: float = CID_REDO_RATIO) -> set[int]:
    """Documents whose stored text is mostly unresolvable glyph placeholders.

    These were extracted before _readable_len() sent such pages to OCR, so
    their text layer looks full and is unreadable. The ratio cannot be computed
    in SQL, so the LIKE narrows the scan and Python does the arithmetic.
    """
    return {row["document_id"] for row in conn.execute(
        "SELECT document_id, text FROM doc_text WHERE text LIKE '%(cid:%'")
        if cid_junk_ratio(row["text"]) > threshold}


# What GePNIC's BoQ templates put into text before sheets.py left them out
# (measured 2026-12-09: 50,599 and 49,159 .xls documents).
BOQ_TEMPLATE_PHRASES = ('"Please Enable Macros to View BoQ information"',
                        '"Construction of chamber for 100mm sluice plates"')


def _boq_template_rows(conn, limit: int = 0) -> list:
    """Captured .xls documents whose stored text still carries a BoQ
    template's placeholder or sample bill. Re-extracting one removes it from
    this set, so a stopped pass resumes where it left off."""
    ids: set[int] = set()
    for phrase in BOQ_TEMPLATE_PHRASES:
        ids |= {r[0] for r in conn.execute(
            "SELECT rowid FROM docs_fts WHERE docs_fts MATCH ?", (phrase,))}
    if not ids:
        return []
    rows = []
    found = sorted(ids)
    for i in range(0, len(found), 900):
        chunk = found[i:i + 900]
        rows += conn.execute(
            "SELECT d.id, d.stored_path, d.tender_id, d.filename FROM documents d"
            f" WHERE d.id IN ({','.join('?' * len(chunk))}) AND d.status='captured'"
            "  AND d.stored_path IS NOT NULL AND lower(d.filename) LIKE '%.xls'", chunk).fetchall()
    rows.sort(key=lambda r: r["id"])
    return rows[:limit] if limit else rows


def _retry_clause(now: _dt.datetime | None = None) -> tuple[str, list]:
    """SQL (to OR onto the queue) selecting failed documents due a retry."""
    now = now or _dt.datetime.now(_dt.timezone.utc)
    sql, params = "", []
    for method in RETRYABLE_METHODS:
        cutoff = (now - _dt.timedelta(hours=RETRY_BACKOFF_HOURS[method])
                  ).isoformat(timespec="seconds")
        sql += " OR (t.method = ? AND t.extracted_at < ?)"
        params.extend((method, cutoff))
    return sql, params


def run_extract(db_path=None, *, limit: int = 0, retry: bool = False,
                max_seconds: float = 0, workers: int = 1,
                redo_cid: bool = False, redo_boq_template: bool = False) -> dict:
    """Extract text for captured documents that have none yet.

    limit        maximum documents this pass; 0 (the default) means the whole
                 backlog. The old default of 200 structurally starved the
                 pipeline: run_forward() calls this once per cycle after a
                 multi-hour capture loop, so the queue grew thousands of
                 documents per cycle while draining only a couple hundred.
    retry        also re-attempt documents previously recorded as error/
                 missing/timeout (not unsupported ones, which will not change).

    A document re-published on the portal is always re-extracted: store_document
    drops its doc_text row on a sha256 change, and the extracted_at/downloaded_at
    comparison below catches any other path that replaces the bytes in place, so
    text describing a superseded version can never linger in the index.
    max_seconds  optional wall-clock budget for the whole pass; 0 = unbounded.
    workers      parallel extraction processes; 1 (the default) keeps the
                 daemon's behaviour unchanged, higher values are for catch-up
                 runs where OCR dominates.
    """
    from tqdm import tqdm

    cfg = load_config()
    db_path = db_path or cfg.db_path
    init_db(db_path)
    conn = open_writer(db_path)
    root = cfg.db_path.parent.parent
    doc_timeout = float(cfg.ocr.get("per_doc_timeout_s", DEFAULT_DOC_TIMEOUT_S))

    started = time.monotonic()
    processed = ok = 0
    methods: dict[str, int] = {}
    try:
        where_retry = ""
        params: list = []
        if retry:
            where_retry, retry_params = _retry_clause()
            params.extend(retry_params)
        sql = (
            "SELECT d.id, d.stored_path, d.tender_id, d.filename FROM documents d "
            "LEFT JOIN doc_text t ON t.document_id = d.id "
            "WHERE d.status='captured' AND d.stored_path IS NOT NULL "
            f"  AND (t.document_id IS NULL OR t.extracted_at < d.downloaded_at"
            f"       {where_retry}) "
            "ORDER BY d.id"
        )
        if limit:
            sql += " LIMIT ?"
            params.append(limit)
        # Only the BoQs when asked: the extraction service drains the normal
        # backlog, two passes over one queue would contend for it, and the
        # backlog query alone reads the whole documents table.
        rows = (_boq_template_rows(conn, limit) if redo_boq_template
                else conn.execute(sql, params).fetchall())
        if redo_cid:
            # Re-queue the documents stored with an unreadable text layer.
            # Appended rather than folded into the SQL because the junk test is
            # a ratio, not a pattern; ordering is restored so a resumed pass
            # still walks the archive predictably.
            have = {r["id"] for r in rows}
            extra = _cid_junk_ids(conn) - have
            if extra:
                placeholders = ",".join("?" * len(extra))
                rows = rows + conn.execute(
                    "SELECT d.id, d.stored_path, d.tender_id, d.filename"
                    f" FROM documents d WHERE d.id IN ({placeholders})"
                    "  AND d.status='captured' AND d.stored_path IS NOT NULL",
                    list(extra)).fetchall()
                rows.sort(key=lambda r: r["id"])
                if limit:
                    rows = rows[:limit]
            log.info("extract: %d document(s) re-queued for unreadable text layer",
                     len(extra))
        log.info("extract: %d document(s) queued", len(rows))
        ensure_docs_fts_aligned(conn)
        meta = {r["id"]: (r["tender_id"], r["filename"]) for r in rows}

        bar = tqdm(total=len(rows), unit="doc", ncols=90, disable=not _isatty(),
                   bar_format="{l_bar}{bar}| {n_fmt}/{total_fmt} [{elapsed}<{remaining}]")
        out_of_time = False
        for start in range(0, len(rows), SLICE_SIZE):
            if out_of_time:
                break
            chunk = rows[start:start + SLICE_SIZE]
            for doc_id, text, method in _extract_slice(chunk, root, cfg, doc_timeout,
                                                       workers):
                if len(text) > MAX_TEXT_CHARS:
                    text = text[:MAX_TEXT_CHARS]
                # One document, one transaction, opened as a writer up front.
                # Without this the connection is in autocommit (see
                # open_writer), so each statement stood alone, commit() found
                # no transaction to retry, and a passing scraper write killed
                # the whole pass with "database is locked" — 100 documents in,
                # with nothing committed. begin_immediate takes the write lock
                # first and turns that contention into a survivable wait.
                begin_immediate(conn)
                held_from = time.monotonic()
                # Read before overwriting: with an external-content index this
                # is the last moment the previously indexed text exists, and
                # FTS5 needs it back verbatim to unpick the old terms.
                prev = conn.execute(
                    "SELECT text FROM doc_text WHERE document_id=? AND text<>''",
                    (doc_id,),
                ).fetchone()
                if prev and not text and method in RETRYABLE_METHODS:
                    # A failed read never erases text already on record. Found
                    # 2026-11-09: 24,427 released documents whose text had been
                    # overwritten with an empty 'missing' or 'error' row. A
                    # released stage document was downloaded again, retention
                    # released it again on the strength of the old row before
                    # re-extraction ran, and re-extraction then found no file
                    # (a release removes the R2 copy too; Drive holds it) and
                    # replaced the text with nothing. Only the attempt is
                    # recorded, so the retry backoff paces the next one; the
                    # text and the index stay as they were.
                    conn.execute(
                        "UPDATE doc_text SET method=?, extracted_at=? WHERE document_id=?",
                        (method, now_iso(), doc_id))
                    commit(conn)
                    processed += 1
                    bar.update(1)
                    methods[method] = methods.get(method, 0) + 1
                    continue
                conn.execute(
                    "INSERT OR REPLACE INTO doc_text (document_id, text, method, "
                    "char_count, extracted_at) VALUES (?, ?, ?, ?, ?)",
                    (doc_id, text, method, len(text), now_iso()),
                )
                tender_id, filename = meta.get(doc_id, (None, None))
                index_document(conn, doc_id, tender_id, filename, text,
                               old_text=prev[0] if prev else None)
                # Committed per document rather than per batch: a batch would
                # hold the single write lock across minutes of OCR and block the
                # live scraper. WAL + synchronous=NORMAL makes these cheap.
                commit(conn)
                held = time.monotonic() - held_from
                if held > SLOW_WRITE_S:
                    # Measured, so the next fix is aimed: the lock sampler saw
                    # this loop hold the write lock 38 s and 49 s (2026-11-13).
                    log.warning("extract: write lock held %.1fs for document %d"
                                " (%d chars, replacing %d)", held, doc_id, len(text),
                                len(prev[0]) if prev else 0)

                processed += 1
                bar.update(1)
                methods[method] = methods.get(method, 0) + 1
                if text:
                    ok += 1
                if processed % 100 == 0:
                    log.info("extract: %d/%d done (%d with text, %.0fs elapsed)",
                             processed, len(rows), ok, time.monotonic() - started)
            if max_seconds and time.monotonic() - started > max_seconds:
                log.info("extract: time budget reached after %d document(s)", processed)
                out_of_time = True
        bar.close()
        commit(conn)
    finally:
        conn.close()

    result = {"processed": processed, "with_text": ok, "methods": methods,
              "elapsed_s": round(time.monotonic() - started, 1)}
    log.info("extract done: %s", result)
    return result


def _isatty() -> bool:
    import sys

    return bool(getattr(sys.stderr, "isatty", lambda: False)())
