"""Tax registrations printed beside each bidder in the evaluation summaries.

The finance and technical summaries the portal publishes list every bidder as
"dnconstruction(GSTN-33AASPE1312P2ZN)". A GSTIN carries the holder's PAN in
characters 3-12, and a PAN belongs to one taxpayer. So two differently named
bidders in the same tender with the same PAN are one taxpayer submitting two
bids — the single collusion signal this archive can show outright rather than
infer.

Found this way on 2026-10-06: in 2022_CoC_243151_1 "dnconstruction" and
"sathiyaenterprises" are printed with the identical GSTIN, and the two names
met in 408 Corporation tenders, trading first and second place. The OCR text
read one of the two as ...P22N; the signed PDF says ...P2ZN for both. That is
why matching is on the PAN, not the whole GSTIN: OCR damage clusters in the
last three characters (entity code, the literal Z, the checksum), and a
ten-character PAN surviving OCR identically for two different taxpayers is not
a realistic accident.

Derived data in its own tables, created here rather than in db.SCHEMA: an
additive table needs no migration, and declaring it there would trigger an
11 GB pre-migration snapshot on the next start for no benefit.

Bounded per run so it can finish (CLAUDE.md): it remembers which documents it
has read and takes the next slice each time.
"""

from __future__ import annotations

import logging
import re

from .config import load_config
from .gstin import repair
from .index_fts import begin_immediate, commit, open_writer
from .util import now_iso

log = logging.getLogger("tax-ids")

# Registrations looked up by hand on the GST portal's public taxpayer search
# (services.gst.gov.in, "Search Taxpayer"). Shown beside a pair on /db and in
# the blog so a reader sees what the register itself says, and when it was
# checked. Only ever add an entry someone has actually looked up.
GST_VERIFIED = {
    "33AASPE1312P2ZN": {
        "business_name": "D N CONSTRUCTION", "entity_type": "Proprietorship",
        "registered": "2017-07-01", "pincode": "600083",
        "registration_type": "Regular", "checked": "2026-10-06",
    },
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS bid_tax_ids (
    document_id INTEGER NOT NULL,
    tender_id   TEXT NOT NULL,
    bidder_text TEXT NOT NULL,      -- the name as printed beside the number
    gstin       TEXT NOT NULL,
    pan         TEXT NOT NULL,      -- characters 3-12 of the GSTIN
    PRIMARY KEY (document_id, bidder_text, gstin)
);
CREATE INDEX IF NOT EXISTS idx_bid_tax_ids_pan ON bid_tax_ids(pan);
CREATE INDEX IF NOT EXISTS idx_bid_tax_ids_tender ON bid_tax_ids(tender_id);
CREATE TABLE IF NOT EXISTS tax_id_scanned (
    document_id INTEGER PRIMARY KEY,
    scanned_at  TEXT NOT NULL
);
"""

# Documents per run, and per write transaction. The write lock is held for one
# batch at a time, never for the run: the live scraper shares this database.
RUN_LIMIT = 60_000
WRITE_BATCH = 500

_MARK = re.compile(r"\(\s*GSTN?\s*[-:]?\s*")
_PAN = re.compile(r"[A-Z]{5}[0-9]{4}[A-Z]")
# Start of a row in the summary table: "1.00", "12.00".
_ROWNUM = re.compile(r"^\s*\d{1,3}\.\d{2}\s*")


def parse(text: str) -> list[tuple[str, str, str]]:
    """(bidder as printed, gstin, pan) for every registration in ``text``.

    Linear: it finds each "(GSTN-" marker and reads outward from it. The
    regex-only version backtracked across every name on a 221k-document pass
    and had not finished in ten minutes.
    """
    out = []
    for m in _MARK.finditer(text):
        tail = text[m.end():m.end() + 24]
        close = tail.find(")")
        if close < 0:
            continue
        gstin = re.sub(r"\s+", "", tail[:close]).upper()
        if len(gstin) != 15:
            continue      # "NA", or a number too damaged to trust
        # The checksum repairs a single OCR confusion where exactly one
        # variant is valid; an unrepairable number keeps its PAN only if
        # that PAN is well formed, since the PAN is what matching uses.
        gstin, _ = repair(gstin)
        if not _PAN.fullmatch(gstin[2:12]):
            continue
        line_start = text.rfind("\n", 0, m.start()) + 1
        line = text[line_start:m.start()]
        # Only the percentage-rate layout, where each bidder is its own
        # numbered row ("2.00 dnconstruction(GSTN-..."). The item-rate
        # layout prints bidders as column headers spread across pages, and
        # its text layer interleaves neighbouring headers: both pairs it
        # produced on 2026-10-06 could not be confirmed against the PDF.
        if not _ROWNUM.match(line):
            continue
        name = _ROWNUM.sub("", line).strip(" .,-()")
        if not name:
            continue
        out.append((name[:120], gstin, gstin[2:12]))
    return out


def scan(db_path=None, *, limit: int = RUN_LIMIT) -> dict:
    cfg = load_config()
    conn = open_writer(db_path or cfg.db_path)
    stats = {"documents": 0, "registrations": 0}
    try:
        conn.executescript(SCHEMA)
        rows = conn.execute(
            "SELECT d.id, d.tender_id, x.text FROM documents d"
            "  JOIN doc_text x ON x.document_id = d.id"
            " WHERE d.section = 'Stage summary'"
            "   AND (d.filename LIKE 'finsummary%' OR d.filename LIKE 'techsummary%')"
            "   AND instr(x.text, 'GSTN') > 0"
            "   AND d.id NOT IN (SELECT document_id FROM tax_id_scanned)"
            " ORDER BY d.id LIMIT ?", (limit,))
        found, done = [], []

        def flush():
            if not done:
                return
            begin_immediate(conn)
            conn.executemany("INSERT OR IGNORE INTO bid_tax_ids VALUES (?,?,?,?,?)", found)
            conn.executemany("INSERT OR IGNORE INTO tax_id_scanned VALUES (?,?)", done)
            commit(conn)
            found.clear(); done.clear()

        for doc_id, tender_id, text in rows.fetchall():
            stats["documents"] += 1
            for name, gstin, pan in parse(text or ""):
                found.append((doc_id, tender_id, name, gstin, pan))
                stats["registrations"] += 1
            done.append((doc_id, now_iso()))
            if len(done) >= WRITE_BATCH:
                flush()
        flush()
    finally:
        conn.close()
    log.info("tax ids: %s", stats)
    return stats


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower().replace("m/s", ""))


def shared(conn) -> list[dict]:
    """Two *recorded* bidders in one tender printed with the same PAN.

    The printed name is only trusted once it matches a bidder the portal
    recorded for that tender. OCR merges table rows, so the text before a
    registration number can carry a neighbouring bidder, a column header, or
    half of the line above; on the first pass 19 of 20 raw matches were the
    same firm read twice that way. A printed name matches a recorded bidder
    when the bidder's normalised name ends the printed text, which is how the
    summaries lay a row out ("1.00 dnconstruction(GSTN-...").
    """
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='bid_tax_ids'").fetchone():
        return []
    rows = conn.execute(
        "SELECT a.tender_id, a.pan, a.gstin, a.bidder_text, a.document_id FROM bid_tax_ids a"
        " WHERE a.pan IN (SELECT pan FROM bid_tax_ids GROUP BY document_id, pan"
        "                  HAVING count(DISTINCT bidder_text) > 1)").fetchall()
    bidders: dict[str, list[str]] = {}
    hits: dict[tuple, dict] = {}
    docs: dict[tuple, int] = {}
    for tender_id, pan, gstin, text, doc_id in rows:
        if tender_id not in bidders:
            bidders[tender_id] = [r[0] for r in conn.execute(
                "SELECT DISTINCT bidder FROM tender_bids WHERE tender_id=?", (tender_id,))]
        t = _norm(text)
        match = [b for b in bidders[tender_id] if _norm(b) and t.endswith(_norm(b))]
        if len(match) != 1:
            continue
        hits.setdefault((tender_id, pan), {})[match[0]] = gstin
        docs[(tender_id, pan)] = doc_id
    pairs: dict[tuple, dict] = {}
    for (tender_id, pan), firms in hits.items():
        names = sorted(firms)
        for i in range(len(names)):
            for j in range(i + 1, len(names)):
                k = (pan, names[i], names[j])
                e = pairs.setdefault(k, {"pan": pan, "a": names[i], "b": names[j],
                                         "gstin_a": firms[names[i]],
                                         "gstin_b": firms[names[j]], "tenders": [],
                                         "documents": []})
                e["tenders"].append(tender_id)
                e["documents"].append(docs[(tender_id, pan)])
    return sorted(pairs.values(), key=lambda e: -len(e["tenders"]))
