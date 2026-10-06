"""Pack scanned evaluation summaries into shards for the Colab OCR pass.

The first OCR pass (tesseract, at extraction time) reads these signed scans
badly: a photographed, rotated finance summary came back with a GST number's
"2ZN" as "22N", and most bidder rows lose their registration entirely. A
stronger model needs a GPU this host does not have, so the documents go to
Colab and the results come back as data.

What a shard holds:
  * the PDFs, as stored, under their document id;
  * manifest.jsonl, one line per document, carrying what the archive already
    knows about that tender — its estimate and every recorded bid (firm,
    amount, rank, status). Those are the anchors the Colab script checks each
    OCR'd row against, so a misread amount is caught rather than stored.

Where the bytes come from: these are durable documents, so their only copy is
usually a tar on Drive. Each tar is streamed once (`rclone cat | tar -x` of
just the members wanted), never downloaded whole, and the staged files are
removed as soon as their shard is uploaded. Disk use is bounded by one shard.

Resumable and bounded: shards already on Drive are skipped, and --max-tars
caps one run (CLAUDE.md: bound every batch job so it can finish).

    python scripts/ocr_bundle.py --dept CoC --max-tars 60
"""

from __future__ import annotations

import argparse
import json
import logging
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tenders.drive_archive import DRIVE_REMOTE  # noqa: E402

log = logging.getLogger("ocr-bundle")

OUT_REMOTE = DRIVE_REMOTE.rsplit("/", 1)[0] + "/ocr-v2/in"

SELECT = """
SELECT d.id, d.tender_id, d.filename, d.stored_path, d.drive_archive
  FROM documents d JOIN doc_text x ON x.document_id = d.id
 WHERE d.section = 'Stage summary' AND d.status = 'captured'
   AND (d.filename LIKE 'finsummary%' OR d.filename LIKE 'techsummary%'
        OR d.filename LIKE 'finance\\_%' ESCAPE '\\')
   AND x.method = 'ocr' AND d.tender_id >= ?
   AND d.tender_id LIKE ?
   AND d.tender_id IN (SELECT tender_id FROM tender_bids
                        GROUP BY tender_id HAVING count(*) >= 2)
 ORDER BY d.drive_archive, d.id
"""


def anchors(conn, tender_id: str) -> dict:
    t = conn.execute("SELECT tender_value_num, title FROM tenders WHERE tender_id=?",
                     (tender_id,)).fetchone()
    bids = [dict(bidder=r[0], value=r[1], rank=r[2], status=r[3]) for r in conn.execute(
        "SELECT bidder, value_num, rank, status FROM tender_bids WHERE tender_id=?",
        (tender_id,))]
    return {"estimate": t[0] if t else None, "title": (t[1] if t else "")[:200],
            "bids": bids}


def done_shards() -> set[str]:
    out = subprocess.run(["rclone", "lsf", OUT_REMOTE], capture_output=True, text=True)
    return {l.strip() for l in out.stdout.splitlines() if l.strip().endswith(".zip")}


def run(dept: str, since: str, max_tars: int) -> None:
    conn = sqlite3.connect(f"file:{ROOT/'data'/'tenders.db'}?mode=ro", uri=True, timeout=60)
    rows = conn.execute(SELECT, (since, f"%{dept}%" if dept else "%")).fetchall()
    # LIKE narrows the scan; the exact "_CoC_" segment is checked here, since
    # "CoC" alone would also match a department code containing it.
    rows = [r for r in rows if not dept or f"_{dept}_" in r[1]]
    by_tar: dict[str, list] = {}
    for r in rows:
        by_tar.setdefault(r[4] or "", []).append(r)
    log.info("%d documents across %d tars", len(rows), len(by_tar))

    have = done_shards()
    stage = Path(tempfile.mkdtemp(prefix="ocrbundle-"))
    try:
        for n, (tar, docs) in enumerate(sorted(by_tar.items())):
            if n >= max_tars:
                break
            shard_name = f"{dept or 'all'}-{(tar or 'local').replace('.tar', '')}.zip"
            if shard_name in have:
                continue
            work = stage / "x"
            work.mkdir(exist_ok=True)
            members = [d[3] for d in docs if d[3]]
            local = [d for d in docs if d[3] and (ROOT / d[3]).exists()]
            for d in local:
                dest = work / d[3]
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(ROOT / d[3], dest)
            if tar and len(local) < len(docs):
                lst = stage / "members.txt"
                lst.write_text("\n".join(members) + "\n")
                cat = subprocess.Popen(["rclone", "cat", f"{DRIVE_REMOTE}/{tar}"],
                                       stdout=subprocess.PIPE)
                subprocess.run(["tar", "-x", "-C", str(work), "-T", str(lst),
                                "--ignore-failed-read"], stdin=cat.stdout,
                               stderr=subprocess.DEVNULL)
                cat.stdout.close()
                cat.wait()
            zpath = stage / shard_name
            kept = 0
            with zipfile.ZipFile(zpath, "w", zipfile.ZIP_STORED) as z:
                lines = []
                for doc_id, tender_id, filename, sp, _ in docs:
                    src = work / sp if sp else None
                    if not src or not src.exists():
                        continue
                    arc = f"{doc_id}{Path(filename).suffix.lower() or '.pdf'}"
                    z.write(src, arc)
                    lines.append(json.dumps({"document_id": doc_id, "tender_id": tender_id,
                                             "filename": filename, "file": arc,
                                             **anchors(conn, tender_id)}))
                    kept += 1
                z.writestr("manifest.jsonl", "\n".join(lines) + "\n")
            shutil.rmtree(work, ignore_errors=True)
            if kept:
                r = subprocess.run(["rclone", "copy", str(zpath), OUT_REMOTE,
                                    "--retries", "5"], capture_output=True, text=True)
                if r.returncode != 0:
                    log.error("upload of %s failed: %s", shard_name, r.stderr[-400:])
            log.info("%s: %d of %d documents, %.0f MB", shard_name, kept, len(docs),
                     zpath.stat().st_size / 2**20)
            zpath.unlink(missing_ok=True)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
        conn.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    ap = argparse.ArgumentParser()
    ap.add_argument("--dept", default="CoC")
    ap.add_argument("--since", default="2022")
    ap.add_argument("--max-tars", type=int, default=60)
    a = ap.parse_args()
    run(a.dept, a.since, a.max_tars)
