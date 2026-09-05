"""Alarm on the failures this archive has actually had, not hypothetical ones.

Every incident in the first week of September 2026 was silent. Nothing
crashed; units sat "active" while doing nothing, and the damage was found
only because someone went looking:

* extraction wedged twice in kernel ``D`` state on a memory-cgroup limit and
  made zero progress for five hours while its service showed as running;
* a transient network failure wrote ``method='missing'`` onto 257,458
  documents in one hour — a durable claim that they hold no recoverable text
  — every sampled one of which was in R2 the whole time;
* nine temp directories left by OOM-killed archive builds held 20 GB while
  the disk reached 5.1 GB free, hours from stopping the live scraper;
* 3,414 documents sat in neither R2, Drive, nor local disk for two days
  after being released before the Drive precondition existed.

So each check here is a real incident turned into a question that answers
itself. The ordering is deliberate: CRITICAL is reserved for anything that
threatens a document the portal has already deleted, because that is the only
loss this project cannot undo.

Exits 2 on any CRITICAL, 1 on WARN only, 0 when clean, and writes
~/ALERT-archive.txt when anything is wrong so a human sees it without
reading logs.
"""

from __future__ import annotations

import logging
import sys
import time
from pathlib import Path

log = logging.getLogger("archive-health")

ALERT_FILE = Path.home() / "ALERT-archive.txt"

# Sections the portal destroys within days. Losing one is unrecoverable, which
# is why every check involving them is CRITICAL rather than WARN.
IRREPLACEABLE = ("NIT Document", "Work Item Documents", "PreBid Meeting Document",
                 "Extracted from zip", "Extracted from rar")

# Extraction is considered stalled if a backlog exists and nothing has been
# written for this long. The wedges lasted five hours; a healthy loop writes
# continuously, and its own slice ceiling is 900s.
STALL_MINUTES = 45

# Free space below this is a warning; the backfill guard sits at 20 GB, so
# reaching this means the guard is not holding and live capture is next.
DISK_WARN_GB = 12.0
DISK_CRITICAL_GB = 4.0

# A temp directory older than this belongs to a dead run.
STALE_TEMP_HOURS = 2.0


def _gb(n: float) -> str:
    return f"{n / 2**30:.1f} GB"


def main() -> int:
    from tenders.config import load_config, setup_logging
    from tenders.db import connect

    setup_logging(logging.INFO)
    cfg = load_config()
    root = cfg.db_path.parent.parent
    conn = connect(cfg.db_path, read_only=True)

    critical: list[str] = []
    warn: list[str] = []

    try:
        # --- 1. Irreplaceable documents must never be held in one place only.
        ph = ",".join("?" * len(IRREPLACEABLE))
        orphan = conn.execute(
            f"SELECT COUNT(*) FROM documents WHERE status='captured'"
            f"  AND section IN ({ph}) AND drive_archive IS NULL", IRREPLACEABLE
        ).fetchone()[0]
        if orphan:
            critical.append(
                f"{orphan:,} irreplaceable document(s) have no Google Drive copy. "
                f"These vanish from the portal within days of bidding closing; "
                f"a single-copy failure loses them permanently.")

        released_nd = conn.execute(
            f"SELECT COUNT(*) FROM documents WHERE status='captured'"
            f"  AND section IN ({ph}) AND discarded_at IS NOT NULL", IRREPLACEABLE
        ).fetchone()[0]
        if released_nd:
            critical.append(
                f"{released_nd:,} irreplaceable document(s) are marked released. "
                f"retention must never touch these — only portal-durable sections.")

        # --- 2. Nothing released without the cold copy that justified it.
        no_cold = conn.execute(
            "SELECT COUNT(*) FROM documents"
            "  WHERE discarded_at IS NOT NULL AND drive_archive IS NULL"
        ).fetchone()[0]
        if no_cold:
            critical.append(
                f"{no_cold:,} document(s) released with no Drive copy — their "
                f"bytes are in neither R2, Drive, nor local disk.")

        # --- 3. Nothing released before its text was extracted.
        no_text = conn.execute(
            "SELECT COUNT(*) FROM documents d LEFT JOIN doc_text x"
            "   ON x.document_id = d.id"
            " WHERE d.discarded_at IS NOT NULL"
            "   AND (x.document_id IS NULL OR x.char_count = 0)"
        ).fetchone()[0]
        if no_text:
            critical.append(
                f"{no_text:,} document(s) released without extracted text. The "
                f"data was the reason for releasing the bytes; releasing first "
                f"loses both.")

        # --- 4. Extraction actually progressing, not merely "active".
        backlog = conn.execute(
            "SELECT COUNT(*) FROM documents d LEFT JOIN doc_text x"
            "   ON x.document_id = d.id"
            " WHERE d.status='captured'"
            "   AND (x.document_id IS NULL OR x.method IN ('missing','deferred'))"
        ).fetchone()[0]
        last = conn.execute("SELECT MAX(extracted_at) FROM doc_text").fetchone()[0]
        if backlog and last:
            import datetime as dt
            try:
                seen = dt.datetime.fromisoformat(last.replace("Z", "+00:00"))
                if seen.tzinfo is None:
                    seen = seen.replace(tzinfo=dt.timezone.utc)
                idle_min = (dt.datetime.now(dt.timezone.utc) - seen).total_seconds() / 60
                if idle_min > STALL_MINUTES:
                    warn.append(
                        f"extraction has written nothing for {idle_min:.0f} min "
                        f"with {backlog:,} document(s) waiting — it has wedged "
                        f"silently in kernel D state before, twice.")
            except ValueError:
                pass

        # --- 5. Disk, which is what ultimately silences live capture.
        import shutil
        free = shutil.disk_usage(root).free
        if free < DISK_CRITICAL_GB * 2**30:
            critical.append(
                f"only {_gb(free)} free — the live scraper is close to being "
                f"unable to write documents that cannot be re-fetched.")
        elif free < DISK_WARN_GB * 2**30:
            warn.append(f"only {_gb(free)} free; the backfill guard should have "
                        f"paused durable capture at 20 GB.")

        # --- 6. Temp directories from killed runs, which caused the disk event.
        import tempfile
        now = time.time()
        stale_bytes = 0
        stale_n = 0
        for pattern in ("drivearch-*", "extract-r2-*", "tender-ocr-*"):
            for p in Path(tempfile.gettempdir()).glob(pattern):
                try:
                    if not p.is_dir() or now - p.stat().st_mtime < STALE_TEMP_HOURS * 3600:
                        continue
                    stale_bytes += sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
                    stale_n += 1
                except OSError:
                    continue
        if stale_bytes > 1 * 2**30:
            warn.append(f"{stale_n} stale temp director(ies) holding "
                        f"{_gb(stale_bytes)} from killed runs.")
    finally:
        conn.close()

    lines = ([f"CRITICAL: {m}" for m in critical] + [f"WARN: {m}" for m in warn])
    if lines:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())
        ALERT_FILE.write_text(f"archive health, {stamp}\n\n" + "\n\n".join(lines) + "\n")
        for line in lines:
            (log.error if line.startswith("CRITICAL") else log.warning)("%s", line)
    else:
        ALERT_FILE.unlink(missing_ok=True)
        log.info("archive health: all checks passed")
    return 2 if critical else (1 if warn else 0)


if __name__ == "__main__":
    sys.exit(main())
