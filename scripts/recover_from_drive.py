"""Extract text for documents whose only surviving copy is a Drive archive.

The population this exists for: 4,843 Stage summary documents on 2026-09-07
that have a drive_archive and a stored_path but no doc_text row at all, no
local file, and nothing in R2. archive_health reports them as "released
without extracted text", which is accurate but understates how recoverable
they are — the bytes are safe, they are simply inside a tar on Drive, and the
ordinary extraction queue cannot reach them because it reads local disk and
R2 only.

Re-fetching them from the portal is the wrong repair even though these are
durable sections: it spends hundreds of requests against tntenders.gov.in to
retrieve bytes this archive already holds. Streaming the tar back is cheaper,
faster and does not touch the portal at all.

Streamed, never downloaded whole: `rclone cat` into `tar -x` of just the
members wanted, so a 2 GiB archive costs no disk beyond the members
themselves. The local copies are removed again once their text is stored —
these are durable documents, whose bytes belong on Drive and whose data
belongs in the database, which is the whole point of the split.

Safe to re-run: it selects only documents still missing text, and writing
doc_text is idempotent per document.
"""

from __future__ import annotations

import logging
import subprocess
import sys
import tarfile
from pathlib import Path

log = logging.getLogger("recover-drive")

# Chosen to match drive_archive.DRIVE_REMOTE rather than be configurable:
# reading from anywhere else would silently produce wrong bytes.
from tenders.drive_archive import DRIVE_REMOTE  # noqa: E402


def _members_for(rows) -> dict:
    """stored_path -> document id, keyed as the tar stores them."""
    return {r["stored_path"]: r["id"] for r in rows if r["stored_path"]}


def restore_and_extract(archive: str, rows, cfg, conn, *, root: Path) -> dict:
    """Stream one tar from Drive and extract text for its wanted members."""
    from tenders.extract_text import extract_one
    from tenders.util import now_iso

    wanted = _members_for(rows)
    stats = {"restored": 0, "extracted": 0, "empty": 0, "absent": 0}
    log.info("%s: streaming for %d document(s)", archive, len(wanted))

    proc = subprocess.Popen(
        ["rclone", "cat", f"{DRIVE_REMOTE}/{archive}"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    seen = set()
    try:
        # Stream mode: the tar is read once, forwards only, which is why the
        # member list is a dict lookup rather than a per-document seek.
        with tarfile.open(fileobj=proc.stdout, mode="r|") as tf:
            for member in tf:
                if member.name not in wanted or not member.isfile():
                    continue
                seen.add(member.name)
                src = tf.extractfile(member)
                if src is None:
                    continue
                dest = root / member.name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(src.read())
                stats["restored"] += 1
                doc_id = wanted[member.name]
                try:
                    text, method = extract_one(dest, cfg)
                except Exception as exc:  # noqa: BLE001 - one document, not the run
                    log.warning("extract failed for %s: %s", member.name, exc)
                    text, method = "", "error"
                if text:
                    stats["extracted"] += 1
                else:
                    stats["empty"] += 1
                conn.execute(
                    "INSERT OR REPLACE INTO doc_text (document_id, text, method,"
                    " char_count, extracted_at) VALUES (?,?,?,?,?)",
                    (doc_id, text, method, len(text), now_iso()))
                conn.commit()
                # Durable document: the bytes belong on Drive, not on this
                # disk, and holding them here is what filled it before.
                dest.unlink(missing_ok=True)
    finally:
        if proc.stdout:
            proc.stdout.close()
        proc.wait()

    stats["absent"] = len(wanted) - len(seen)
    if stats["absent"]:
        log.warning("%s: %d document(s) were not in the archive that claims "
                    "them — these need a portal re-fetch instead",
                    archive, stats["absent"])
    return stats


def main() -> int:
    from tenders.config import load_config, setup_logging
    from tenders.db import connect

    setup_logging(logging.INFO)
    cfg = load_config()
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else 0
    root = cfg.db_path.parent.parent

    reader = connect(cfg.db_path, read_only=True)
    try:
        # Scoped to released documents specifically, not everything without
        # text. Without discarded_at the same query matches 735,209 rows —
        # the entire ordinary extraction backlog plus every zip bundle that
        # legitimately has no text of its own — and would pull gigabytes back
        # from Drive to do work the extraction loop is already doing from
        # local disk and R2. The population that genuinely cannot be reached
        # any other way is the released one.
        sql = """SELECT d.id, d.stored_path, d.drive_archive
                   FROM documents d
              LEFT JOIN doc_text x ON x.document_id = d.id
                  WHERE d.discarded_at IS NOT NULL
                    AND d.drive_archive IS NOT NULL
                    AND d.stored_path IS NOT NULL
                    AND x.document_id IS NULL
               ORDER BY d.drive_archive, d.id"""
        if limit:
            sql += f" LIMIT {int(limit)}"
        rows = reader.execute(sql).fetchall()
    finally:
        reader.close()

    by_archive: dict[str, list] = {}
    for r in rows:
        by_archive.setdefault(r["drive_archive"], []).append(r)
    log.info("%d document(s) across %d archive(s)", len(rows), len(by_archive))

    conn = connect(cfg.db_path, busy_timeout_ms=120_000)
    total = {"restored": 0, "extracted": 0, "empty": 0, "absent": 0}
    try:
        for archive, arows in sorted(by_archive.items()):
            s = restore_and_extract(archive, arows, cfg, conn, root=root)
            for k in total:
                total[k] += s[k]
            log.info("%s: %s", archive, s)
    finally:
        conn.close()
    log.info("done: %s", total)
    return 0


if __name__ == "__main__":
    sys.exit(main())
