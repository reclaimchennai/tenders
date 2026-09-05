"""Upload non-durable documents that r2-sync's path excludes would miss.

r2-sync excludes ``*/stages/**`` and ``*/aoc/**`` from R2, because those hold
the award and stage documents the portal keeps for a decade — the ones this
archive extracts data from and then junks rather than storing twice.

But the path is only an approximation of durability. The authority is
``documents.section``, and the two disagree occasionally: as of 2026-09-05
exactly one Work Item Document (id 88989, a genuinely irreplaceable tender
document) sits at ``.../stages/1312-34.pdf``. A path-based exclude would
silently skip it forever, and a document the portal has since deleted with no
copy in R2 is precisely the failure this project exists to prevent.

So this closes the gap from the other direction: ask the database which
documents are non-durable *by section*, look only at the ones whose path the
exclude would drop, and upload any that are not in the bucket. That set is
tiny — one document today — so this costs one HEAD each and nothing else.

Deliberately not a full reconciliation of all 57,555 non-durable documents.
r2-sync already covers every one whose path is not excluded, and re-verifying
them here would just duplicate its work at the cost of tens of thousands of
extra requests per run.
"""

from __future__ import annotations

import logging
import subprocess
import sys

log = logging.getLogger("r2-strays")

DRIVE_REMOTE = "r2:tenders/docs"

# Mirrors the --exclude patterns in r2-sync.sh. If those change, change these.
EXCLUDED_PATH_FRAGMENTS = ("/stages/", "/aoc/")

# Mirrors retention.PORTAL_DURABLE — the sections R2 deliberately does not hold.
DURABLE_SECTIONS = ("Stage summary", "Award of Contract")


def main() -> int:
    from tenders.config import load_config, setup_logging
    from tenders.db import connect
    from tenders import objstore

    setup_logging(logging.INFO)
    cfg = load_config()
    root = cfg.db_path.parent.parent

    if not objstore.configured():
        log.info("no object store configured; nothing to do")
        return 0

    conn = connect(cfg.db_path, read_only=True)
    try:
        placeholders = ",".join("?" * len(DURABLE_SECTIONS))
        like = " OR ".join("stored_path LIKE ?" for _ in EXCLUDED_PATH_FRAGMENTS)
        rows = conn.execute(
            f"SELECT id, stored_path FROM documents"
            f" WHERE status='captured' AND stored_path IS NOT NULL"
            f"   AND section NOT IN ({placeholders})"
            f"   AND ({like})",
            (*DURABLE_SECTIONS, *(f"%{f}%" for f in EXCLUDED_PATH_FRAGMENTS)),
        ).fetchall()
    finally:
        conn.close()

    log.info("%d non-durable document(s) sit in an excluded path", len(rows))
    uploaded = missing_local = failed = 0
    for row in rows:
        stored = row["stored_path"]
        if objstore.head(stored) is not None:
            continue
        local = root / stored
        if not local.exists():
            # Already reclaimed locally and never uploaded. Nothing this script
            # can do — flagged loudly because it means a non-durable document
            # exists in neither place, which is the one outcome that matters.
            log.error("NON-DURABLE DOCUMENT WITH NO COPY: id=%s %s — not in R2"
                      " and not on disk", row["id"], stored)
            missing_local += 1
            continue
        key = f"{DRIVE_REMOTE}/{objstore.object_key(stored)}"
        out = subprocess.run(
            ["rclone", "copyto", str(local), key, "--s3-chunk-size", "16M",
             "--timeout", "3m", "--contimeout", "30s", "--retries", "3"],
            capture_output=True, text=True, timeout=600)
        if out.returncode != 0:
            log.warning("upload failed for %s: %s", stored,
                        (out.stderr or "").strip()[:200])
            failed += 1
            continue
        log.info("uploaded stray non-durable document: %s", stored)
        uploaded += 1

    log.info("strays: %d uploaded, %d failed, %d with no copy anywhere",
             uploaded, failed, missing_local)
    return 1 if missing_local else 0


if __name__ == "__main__":
    sys.exit(main())
