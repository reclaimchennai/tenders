"""Continuous text extraction, decoupled from the scrape cycle.

``forward_capture.run_forward()`` calls ``run_extract`` only *after* its detail
loop finishes, which was fine when that loop was a few hundred tenders. It is
now tens of thousands: the cycle that began 2026-08-10 04:00 queued 80,813, and
at the portal's politeness spacing that is days before extraction gets a single
turn. Meanwhile every captured document stays invisible to search — which is the
one thing the archive exists to provide.

Extraction is pure local CPU (pdfplumber, tesseract, openpyxl) and touches the
portal not at all, so sequencing it behind a rate-limited network loop buys
nothing. This runs it independently instead, in bounded slices so a crash costs
one slice, and niced so OCR yields to the scraper that still has to meet its
delays.
"""

from __future__ import annotations

import json
import logging
import os
import time

# Long enough to amortise process start, short enough that a kill is cheap.
SLICE_SECONDS = 900
# 3, down from 4. Four tesseract workers on scanned PDFs pushed the cgroup to
# 2.88 GB against its old 2 GB MemoryHigh, which is what triggered the
# throttling stalls. Three fits the 3 GB hard limit with headroom.
WORKERS = 3
IDLE_SLEEP = 300

# Every Nth cycle also retries documents recorded as error/missing/timeout,
# rather than only ever extracting freshly captured ones.
#
# Deliberately not a separate job. 218,192 documents were stuck as 'missing'
# on 2026-09-04 — reclaim had been freeing local copies before extraction
# ever reached them, and extraction had no way to read them back from R2 at
# the time (both are now fixed: reclaim requires doc_text first, and
# _extract_for_row falls back to the object store). A dedicated recovery unit
# for the backlog was tried first and OOM-killed the box three times running,
# even down to a single worker and a 1G ceiling — at the time the box's
# baseline load (five live scrapers, this loop's own 4 workers, a 2.6G web
# process) used nearly all 15G of RAM with swap exhausted, so *any* additional
# worker process tipped it over.
#
# That condition no longer holds, and on 2026-09-15 it was still being cited to
# justify a 3G cap that made the retry pass impossible: retention has since
# released 1.1M documents and extraction has caught up, and the box now sits at
# 3G used with 12G available. Interleaving is still the right design, but the
# memory argument for it is history — check `free` before repeating it.
# Interleaving retry into this loop's existing, already-provisioned workers
# costs no new memory at all — it only changes what they spend some of their
# already-running time on.
RETRY_EVERY_N_CYCLES = 4

# How many documents one retry pass may take. Bounded because an unbounded one
# could not finish: the retry backlog is 218,182 documents recorded 'missing'
# from the 2026-09-03 races, and queueing all of them put the process past its
# 3G MemoryMax about 70 seconds in — before the extraction loop had committed
# more than a handful. systemd restarted it, the cycle counter reset to zero,
# four quick small cycles followed, and the fifth queued all 218,000 again.
#
# That ran for four days and moved the backlog by roughly nothing: the count
# read 218,799 / 218,781 / 218,793 / 218,790 across successive attempts. The
# work was never impossible — a 20-document sample found all 20 present in both
# R2 and a Drive tar — it just never got far enough to record anything.
#
# 3,000 is what one slice comfortably finishes, so every pass ends by committing
# its chunk and the next pass starts from a genuinely smaller backlog. About a
# day to clear at the current cadence, against four days of no progress at all.
RETRY_LIMIT = 3_000

# Floor on how often the loop may come back round. SLICE_SECONDS is a *ceiling*
# on a slice, not a floor: run_extract returns as soon as the queue is empty, so
# with the scraper trickling in 1-3 new documents a slice finished in ~8s and
# this loop spun continuously. Combined with the full tenders_fts rebuild that
# rebuild_fts used to do unconditionally, that was ~170,000 rows reindexed every
# 14 seconds, which took the public site down on 2026-08-15 (see index_fts's
# module docstring for the full account). Both halves are fixed — indexing is
# incremental now — but a busy-loop against the archive's single write lock is
# worth preventing on its own, so a slice that returns early is paced here.
MIN_CYCLE_SECONDS = 60



def sweep_ocr_temp(age_s: float = 3600.0) -> int:
    """Delete orphaned pytesseract/poppler temp files. Returns bytes freed.

    Only touches entries older than an hour, so a slice running concurrently
    in another worker never has its working files pulled out from under it.
    """
    import tempfile
    import shutil as _shutil
    from pathlib import Path as _Path

    root = _Path(tempfile.gettempdir())
    now = time.time()
    freed = 0
    for pattern in ("tess_*", "tender-ocr-*", "extract-r2-*"):
        for p in root.glob(pattern):
            try:
                if now - p.stat().st_mtime < age_s:
                    continue
                if p.is_dir():
                    size = sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
                    _shutil.rmtree(p, ignore_errors=True)
                else:
                    size = p.stat().st_size
                    p.unlink(missing_ok=True)
                freed += size
            except OSError:
                continue
    return freed


def main() -> int:
    from tenders.config import setup_logging

    setup_logging(logging.INFO)
    log = logging.getLogger("extract-loop")
    os.nice(10)

    from tenders.extract_text import run_extract
    from tenders.index_fts import rebuild_fts

    # A startup sweep with no age grace. Nothing under these prefixes can

    # belong to this process yet, so anything present was orphaned by a

    # previous run — and the run that matters is the one killed by the OOM

    # killer, which restarts every RestartSec and leaves another ~530 MB

    # behind each time. On 2026-09-08 that loop ran twelve times in an hour

    # on one 92 MP page and took the disk from 19 GB free to 1.7 GB. The

    # per-slice sweep could not help: its one-hour grace is longer than the

    # whole crash cycle, and a process that dies before finishing a slice

    # never reaches it anyway.

    try:

        freed = sweep_ocr_temp(age_s=0.0)

        if freed:

            log.warning("swept %.1f MiB left by a previous run", freed / 2**20)

    except Exception as exc:  # noqa: BLE001 - housekeeping, never fatal

        log.warning("startup OCR temp sweep failed: %s", exc)


    cycle = 0
    while True:
        started = time.monotonic()
        cycle += 1
        retry = (cycle % RETRY_EVERY_N_CYCLES == 0)
        try:
            res = run_extract(max_seconds=SLICE_SECONDS, workers=WORKERS,
                              retry=retry,
                              limit=RETRY_LIMIT if retry else 0)
        except Exception as exc:  # noqa: BLE001 - a bad document must not end the loop
            log.warning("extract slice failed: %s", exc)
            time.sleep(60)
            continue

        done = res.get("processed", 0)
        log.info("slice: %s", json.dumps(res))

        # Index after every slice, not only the ones that extracted something.
        # rebuild_fts covers *tenders* as well as documents, and gating it on
        # `if done:` meant a tender the scraper had just discovered stayed
        # unsearchable until some unrelated document happened to need
        # extracting — on a quiet queue, potentially for hours. Both sides are
        # incremental now, so a pass with nothing to do writes nothing, which
        # is what makes running it unconditionally the cheap option.
        # Sweep OCR leftovers before indexing. pytesseract stages each page
        # as a temp PPM and a worker killed mid-call orphans it; at 200 dpi an
        # A0 drawing is 178 MB, and these had reached 2.5 GB by 2026-09-08 on
        # a disk down to 13 GB. The extraction loop is the right owner: it is
        # what creates them, and it comes round every slice rather than daily.
        try:
            freed = sweep_ocr_temp()
            if freed:
                log.info("swept %.1f MiB of orphaned OCR temp files",
                         freed / 2**20)
        except Exception as exc:  # noqa: BLE001 - housekeeping, never fatal
            log.warning("OCR temp sweep failed: %s", exc)

        try:
            log.info("index: %s", json.dumps(rebuild_fts()))
        except Exception as exc:  # noqa: BLE001
            log.warning("index rebuild failed: %s", exc)

        if not done:
            log.info("nothing to extract; sleeping %ds", IDLE_SLEEP)
            time.sleep(IDLE_SLEEP)
            continue

        # Pace the loop even when there is work: see MIN_CYCLE_SECONDS.
        spent = time.monotonic() - started
        if spent < MIN_CYCLE_SECONDS:
            time.sleep(MIN_CYCLE_SECONDS - spent)


if __name__ == "__main__":
    raise SystemExit(main())
