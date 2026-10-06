"""Bring the Colab OCR results back into the archive.

Reads every *.jsonl that colab/tender_ocr.py wrote to Drive (ocr-v2/out) and
stores it as derived data in its own tables. Nothing the first pass extracted
is overwritten: doc_text stays exactly as it was, and the second reading sits
beside it with the checks it passed, so any figure built on it can say which
reading it used and why it was trusted.

Trusted rows carrying a GST registration are also added to bid_tax_ids under
the bidder the portal recorded (the row's anchor), which is what the
"one taxpayer, two bidders" section of /db reads.

Re-runnable: a result file already ingested is skipped by name.

    python scripts/ocr_ingest.py
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from tenders.config import load_config  # noqa: E402
from tenders.drive_archive import DRIVE_REMOTE  # noqa: E402
from tenders.index_fts import begin_immediate, commit, open_writer  # noqa: E402
from tenders.tax_ids import SCHEMA as TAX_SCHEMA  # noqa: E402

log = logging.getLogger("ocr-ingest")
OUT_REMOTE = DRIVE_REMOTE.rsplit("/", 1)[0] + "/ocr-v2/out"

SCHEMA = """
CREATE TABLE IF NOT EXISTS ocr_v2_docs (
    document_id   INTEGER NOT NULL,
    engine        TEXT NOT NULL,
    tender_id     TEXT,
    remarks_json  TEXT,
    text          TEXT,
    needs_recheck INTEGER,
    error         TEXT,
    source_file   TEXT,
    PRIMARY KEY (document_id, engine)
);
CREATE TABLE IF NOT EXISTS ocr_v2_rows (
    document_id   INTEGER NOT NULL,
    engine        TEXT NOT NULL,
    tender_id     TEXT,
    name          TEXT,
    gstin         TEXT,
    gstin_check   TEXT,
    estimate      REAL,
    pct           REAL,
    amount        REAL,
    anchor_bidder TEXT,
    trusted       INTEGER
);
CREATE INDEX IF NOT EXISTS idx_ocr_v2_rows_doc ON ocr_v2_rows(document_id);
CREATE TABLE IF NOT EXISTS ocr_v2_ingested (
    source_file TEXT PRIMARY KEY,
    ingested_at TEXT NOT NULL
);
"""


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    conn = open_writer(load_config().db_path)
    conn.executescript(SCHEMA)
    conn.executescript(TAX_SCHEMA)
    done = {r[0] for r in conn.execute("SELECT source_file FROM ocr_v2_ingested")}
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run(["rclone", "copy", OUT_REMOTE, tmp, "--include", "*.jsonl"],
                       check=True)
        files = sorted(Path(tmp).glob("*.jsonl"))
        for f in files:
            if f.name in done:
                continue
            docs = rows = 0
            begin_immediate(conn)
            for line in f.read_text().splitlines():
                if not line.strip():
                    continue
                r = json.loads(line)
                engine = r.get("engine", "paddleocr-vl")
                conn.execute("DELETE FROM ocr_v2_rows WHERE document_id=? AND engine=?",
                             (r["document_id"], engine))
                conn.execute(
                    "INSERT OR REPLACE INTO ocr_v2_docs VALUES (?,?,?,?,?,?,?,?)",
                    (r["document_id"], engine, r.get("tender_id"),
                     json.dumps(r.get("remarks") or {}),
                     "\n".join(p.get("text", "") for p in r.get("pages", []))[:50000],
                     int(bool(r.get("needs_recheck"))), r.get("error"), f.name))
                docs += 1
                for x in r.get("rows", []):
                    conn.execute(
                        "INSERT INTO ocr_v2_rows VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                        (r["document_id"], engine, r.get("tender_id"), x.get("name"),
                         x.get("gstin"), x.get("gstin_check"), x.get("estimate"),
                         x.get("pct"), x.get("amount"), x.get("anchor_bidder"),
                         int(bool(x.get("trusted")))))
                    rows += 1
                    g = x.get("gstin")
                    if (x.get("trusted") and x.get("anchor_bidder") and g
                            and x.get("gstin_check") in ("valid", "corrected")):
                        conn.execute("INSERT OR IGNORE INTO bid_tax_ids VALUES (?,?,?,?,?)",
                                     (r["document_id"], r.get("tender_id"),
                                      x["anchor_bidder"], g, g[2:12]))
            conn.execute("INSERT INTO ocr_v2_ingested VALUES (?, datetime('now'))", (f.name,))
            commit(conn)
            log.info("%s: %d documents, %d rows", f.name, docs, rows)
    conn.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
