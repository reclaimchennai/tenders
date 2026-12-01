"""Bulk data: every public table as Parquet (and CSV for the main three), in R2.

The site's API answers questions a tender at a time; anybody who wants the
whole archive should not have to page through 756,000 tenders to get it. This
job writes each public table to a file, uploads it to the archive's R2 bucket
under ``bulk/v1/``, and writes ``bulk/v1/manifest.json`` naming every file with
its row count, size, sha256 and columns. The site serves the manifest at
``/api/v1/bulk`` and the files at ``/bulk/v1/<name>`` (streamed from R2, with
Range support so downloads resume).

What is *not* exported, and why:

* internal scheduling columns (capture attempts, next-attempt times, probe
  stamps) — they describe this archive's crawler, not the tender;
* ``sp_token``, ``detail_html_path`` — portal session tokens and local paths;
* bidders' tax ids (``bid_tax_ids``) — a proprietor's PAN is a person's;
* subscriptions, watches and alerts — readers' own data.

Bounded (CLAUDE.md, "Bound every batch job"): the document-text export is
split by document id into partitions of ``TEXT_PART`` ids. A partition is
re-written when its fingerprint (row count, newest extraction) changes, and at
most ``max_text_parts`` partitions are written per run, so the first full export
spreads over several runs instead of holding the box for hours. Each file is
uploaded and deleted locally before the next is written, and the job stops if
free disk falls under the backfill floor.
"""
from __future__ import annotations

import gzip
import csv
import hashlib
import json
import logging
import os
import sqlite3
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import pyarrow as pa
import pyarrow.parquet as pq

from . import objstore
from .site_guard import BACKFILL_MIN_FREE_MB, disk_ok

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parents[2]
DB = ROOT / "data" / "tenders.db"
WORK = ROOT / "data" / "exports"
STATE = WORK / "state.json"
MANIFEST = WORK / "manifest.json"
PREFIX = "bulk/v1"
SITE = "https://tenders.reclaimchennai.city"
# Where the files are downloaded from. The site streams them from R2 today;
# when the bucket gets a public domain, set TENDERS_BULK_BASE to it and every
# URL in the manifest moves there with the same paths.
BULK_BASE = os.environ.get("TENDERS_BULK_BASE", f"{SITE}/{PREFIX}").rstrip("/")
TEXT_PART = 1_000_000
BATCH = 20_000

F, I, S = pa.float64(), pa.int64(), pa.string()


def _cols(spec: str) -> list[tuple[str, str, pa.DataType]]:
    """'out=expr:type, ...' → [(name, sql expression, arrow type)]."""
    out = []
    for item in spec.split(","):
        item = item.strip()
        if not item:
            continue
        name, _, typ = item.partition(":")
        name, _, expr = name.partition("=")
        out.append((name.strip(), (expr or name).strip(),
                    {"f": F, "i": I, "": S, "s": S}[typ.strip()]))
    return out


# Each table: the SQL source, its columns (renamed to the API's names where the
# stored ones are crawler jargon), what the file holds, and whether a CSV copy
# is worth making (the three a spreadsheet user starts from).
TABLES: list[dict] = [
    dict(name="tenders", order="tender_id", csv=True, drop_from_csv={"raw_json"},
         desc="Every tender: identity, department, values, dates, status, award. "
              "raw_json is every field the portal published, as published.",
         cols=_cols("""tender_id, reference_number, title, short_name, work_description,
            organisation=organisation_chain, category=tender_category, tender_type, product_category,
            location, pincode, value_inr=tender_value_num:f, value_raw=tender_value_raw,
            emd_raw, fee_raw=tender_fee_raw, published_at=published_date, opening_at=opening_date,
            closing_at=closing_date, portal=source, cancelled_at, cancellation_note,
            corrigendum_count:i, award_stage, awarded_at, awarded_to,
            award_value_inr=award_value_num:f, award_value_raw, award_ref,
            value_estimated_inr=value_estimated_num:f, value_estimated_source,
            first_seen_at, last_updated_at, raw_json"""),
         sql="SELECT {cols} FROM tenders"),
    dict(name="documents", order="id", csv=True,
         desc="Every document a tender listed. status 'captured' with a url: the archive holds "
              "the file. 'lost': the portal deleted it before it could be captured.",
         cols=_cols("""document_id=id:i, tender_id, filename, section, description, declared_size,
            byte_size:i, sha256, content_type, status, first_seen_at, downloaded_at,
            discarded_at, version_count:i, stored_path"""),
         sql="SELECT {cols} FROM documents"),
    dict(name="document_versions", order="id",
         desc="Earlier copies of a document the portal later replaced.",
         cols=_cols("""version_id=id:i, document_id:i, tender_id, filename, sha256,
            byte_size:i, content_type, captured_at, superseded_at"""),
         sql="SELECT {cols} FROM document_versions"),
    dict(name="bids", order="tender_id, bid_number", csv=True,
         desc="Every bid the portal recorded: bidder, status, the department's remark, "
              "quoted and awarded value, rank.",
         cols=_cols("""tender_id, bid_number, bidder, submitted_at, status, remarks,
            status_updated_at, value_inr=value_num:f, value_raw, rank,
            awarded_value_inr=awarded_value_num:f, awarded_value_raw, currency"""),
         sql="SELECT {cols} FROM tender_bids"),
    dict(name="corrigenda", order="tender_id, kind, num",
         desc="Amendments: corrigenda and addenda with their dates.",
         cols=_cols("""tender_id, kind, num:i, title, description, published_at,
            published_raw, document, dates_json, reason"""),
         sql="SELECT {cols} FROM tender_corrigenda"),
    dict(name="item_rates", order="tender_id, item_code, bidder",
         desc="Item-wise quoted rates read from comparative statements.",
         cols=_cols("""tender_id, item_code, item, qty:f, unit, bidder, rate_wo_tax:f, tax:f,
            rate_with_tax:f, rank, source_document_id=source_doc_id:i"""),
         sql="SELECT {cols} FROM tender_item_rates"),
    dict(name="places", order="tender_id",
         desc="Where a tender's work is, only as precisely as its own record says "
              "(precision: street, ward, zone, local_body, pincode). evidence/quote are the "
              "words the place was read from.",
         cols=_cols("""tender_id, precision, body, unit_id, ward, zone, pincode, lat:f, lng:f,
            roads, evidence, source, source_document_id=source_doc:i, quote, computed_at"""),
         sql="SELECT {cols} FROM tender_geo"),
    dict(name="redflags", order="tender_id, reason",
         desc="Mechanical flags (e.g. short bid windows) with the measured detail. A flag is "
              "a pattern, not a finding.",
         cols=_cols("tender_id, reason, severity, window_hours:f, published_at, closing_at, detail, detected_at"),
         sql="SELECT {cols} FROM redflags"),
    dict(name="series", order="series_id",
         desc="Recurring purchases: the same work bought year after year.",
         cols=_cols("series_id, org, label, n_years:i, n_tenders:i, first_fy, last_fy, n_priced:i, curated:i, built_at"),
         sql="SELECT {cols} FROM tender_series"),
    dict(name="series_members", order="series_id, tender_id",
         desc="Which tender belongs to which recurring series, by financial year.",
         cols=_cols("series_id, tender_id, fy"),
         sql="SELECT {cols} FROM tender_series_members"),
    dict(name="cmrl_notices", order="post_id",
         desc="Chennai Metro Rail notices from chennaimetrorail.org, linked to tenders where matched.",
         cols=_cols("post_id:i, section, department, title, ref_no, published_date, closing_at, link, tender_id, first_seen_at, gone_at"),
         sql="SELECT {cols} FROM cmrl_nit"),
    dict(name="cmrl_awards", order="row_key",
         desc="Chennai Metro Rail award lists from chennaimetrorail.org.",
         cols=_cols("row_key, department, ref_no, tender_id, work, nit_date, mode, contractor, value_raw, value_inr=value_num:f, awarded_date"),
         sql="SELECT {cols} FROM cmrl_awards"),
]

TEXT = dict(name="document_text",
            desc="Text extracted from every captured document (PDF text layer, OCR for scans, "
                 "spreadsheets as text), partitioned by document id. method says how it was read.",
            cols=_cols("document_id:i, tender_id, filename, method, char_count:i, extracted_at, text"))


def _connect() -> sqlite3.Connection:
    c = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=60)
    c.execute("PRAGMA query_only=1")
    return c


def _select(cols) -> str:
    return ", ".join(f"{expr} AS {name}" if expr != name else name for name, expr, _ in cols)


def _doc_url(document_id, status, stored_path, discarded_at) -> str | None:
    if status == "captured" and stored_path and not discarded_at:
        return f"{SITE}/doc/{document_id}"
    return None


def _r2_key(stored_path) -> str | None:
    """The file's key in the bucket, or None for the kinds r2-sync never
    uploads (stage summaries, award letters: served from this box only)."""
    if not stored_path or any(f in stored_path for f in objstore.R2_EXCLUDED_PATH_FRAGMENTS):
        return None
    return objstore.object_key(stored_path)


def _write(conn, spec: dict, sql: str, params: tuple, out: Path, *, csv_out: Path | None) -> int:
    """Stream a query into Parquet (and CSV), BATCH rows at a time."""
    cols = list(spec["cols"])
    is_docs = spec["name"] == "documents"
    if is_docs:
        # stored_path is a local path; the public columns are the url and key.
        cols = [c for c in cols if c[0] != "stored_path"] + [("url", "", S), ("r2_key", "", S)]
    schema = pa.schema([(n, t) for n, _, t in cols])
    names = [n for n, _, _ in cols]
    pw = pq.ParquetWriter(out, schema, compression="zstd", compression_level=9)
    cw = cf = None
    csv_names = [n for n in names if n not in spec.get("drop_from_csv", ())]
    if csv_out:
        cf = gzip.open(csv_out, "wt", newline="", encoding="utf-8", compresslevel=6)
        cw = csv.writer(cf)
        cw.writerow(csv_names)
    n = 0
    cur = conn.execute(sql, params)
    try:
        while True:
            rows = cur.fetchmany(BATCH)
            if not rows:
                break
            if is_docs:
                # id, ..., status(9), ..., discarded_at(12), version_count, stored_path(14)
                rows = [r[:14] + (_doc_url(r[0], r[9], r[14], r[12]), _r2_key(r[14])
                                  if r[9] == "captured" and not r[12] else None) for r in rows]
            # SQLite types per value, not per column: a text column can hold
            # an integer ("2065" typed into a numeric-looking field).
            batch = pa.RecordBatch.from_arrays(
                [pa.array([r[i] if r[i] is None or t != S or isinstance(r[i], str) else str(r[i])
                           for r in rows], type=t) for i, (_, _, t) in enumerate(cols)],
                schema=schema)
            pw.write_batch(batch)
            if cw:
                idx = [names.index(c) for c in csv_names]
                cw.writerows([[r[i] for i in idx] for r in rows])
            n += len(rows)
    finally:
        pw.close()
        if cf:
            cf.close()
    return n


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _upload(local: Path, key: str) -> None:
    dst = f"{objstore.REMOTE}:{objstore.BUCKET}/{key}"
    subprocess.run(["rclone", "copyto", str(local), dst, "--s3-no-check-bucket",
                    "--retries", "3", "--low-level-retries", "5"],
                   check=True, timeout=3600, capture_output=True)
    # rclone's multipart upload: one create, one per 5 MiB part, one complete.
    objstore.record_ops("bulk-export", a=2 + local.stat().st_size // (5 << 20) + 1)


def _entry(spec: dict, local: Path, rows: int, fmt: str, *, part: str | None = None,
           columns=None) -> dict:
    rel = local.name if not part else f"{spec['name']}/{local.name}"
    return {"table": spec["name"], "format": fmt, "path": rel,
            "url": f"{BULK_BASE}/{quote(rel)}", "rows": rows,
            "bytes": local.stat().st_size, "sha256": _sha256(local),
            **({"partition": part} if part else {}),
            "columns": columns if columns is not None else [c[0] for c in spec["cols"]],
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def _ship(local: Path, entry: dict, files: dict) -> None:
    _upload(local, f"{PREFIX}/{entry['path']}")
    files[entry["path"]] = entry
    local.unlink()


def _load(p: Path, default):
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return default


def _fingerprint(conn, spec: dict) -> list:
    """Cheap change detection: row count and the table's own change stamp."""
    stamp = {"tenders": "max(last_updated_at)", "documents": "max(id)",
             "bids": "max(last_updated_at)"}.get(spec["name"])
    src = spec["sql"].split(" FROM ", 1)[1]
    return list(conn.execute(f"SELECT count(*){', ' + stamp if stamp else ''} FROM {src}").fetchone())


def _write_manifest(files: dict, state: dict) -> None:
    by_table: dict[str, list] = {}
    for e in sorted(files.values(), key=lambda e: e["path"]):
        by_table.setdefault(e["table"], []).append(e)
    desc = {t["name"]: t["desc"] for t in TABLES + [TEXT]}
    manifest = {
        "name": "Tamil Nadu e-procurement tenders archive — bulk data",
        "publisher": "Reclaim Chennai (tenders.reclaimchennai.city)",
        "license": "Public records from tntenders.gov.in, eprocure.gov.in and chennaimetrorail.org, "
                   "reproduced as published. Cite tenders.reclaimchennai.city.",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "base_url": BULK_BASE,
        "documents": ("Every captured file is downloadable at the url column of documents.parquet "
                      "(Range requests supported). document_urls.aria2.txt.gz lists them all in "
                      "aria2c input form, saving each as <tender_id>/<filename>."),
        "tables": [{"table": t, "description": desc.get(t, ""), "files": by_table[t]}
                   for t in [x["name"] for x in TABLES + [TEXT]] + ["document_urls"]
                   if t in by_table],
    }
    WORK.mkdir(parents=True, exist_ok=True)
    tmp = MANIFEST.with_suffix(".tmp")
    tmp.write_text(json.dumps(manifest, indent=1, ensure_ascii=False))
    _upload(tmp, f"{PREFIX}/manifest.json")
    tmp.replace(MANIFEST)
    state["files"] = files
    STATE.write_text(json.dumps(state, indent=1))


def _aria2_list(conn, out: Path) -> int:
    """Every held document as an aria2c input list: url, then where to save it."""
    n = 0
    with gzip.open(out, "wt", encoding="utf-8") as f:
        for did, tid, name, sp in conn.execute(
                "SELECT id, tender_id, filename, stored_path FROM documents"
                " WHERE status='captured' AND stored_path IS NOT NULL AND discarded_at IS NULL"
                " ORDER BY id"):
            sub = objstore.object_key(sp).removeprefix("docs/")
            f.write(f"{SITE}/doc/{did}\n  out={sub}\n")
            n += 1
    return n


def run(*, max_text_parts: int = 3, budget_min: float = 150, force: bool = False,
        only: set[str] | None = None) -> dict:
    """Export what changed. Returns what was written."""
    WORK.mkdir(parents=True, exist_ok=True)
    state = _load(STATE, {})
    files: dict = state.get("files", {})
    fps: dict = state.setdefault("fingerprints", {})
    t0 = time.monotonic()
    done: list[str] = []
    conn = _connect()

    def room() -> bool:
        if not disk_ok(WORK, min_free_mb=BACKFILL_MIN_FREE_MB):
            log.warning("bulk export: disk under the backfill floor, stopping")
            return False
        return (time.monotonic() - t0) / 60 < budget_min

    for spec in TABLES:
        if only and spec["name"] not in only:
            continue
        if not room():
            break
        fp = _fingerprint(conn, spec)
        if not force and fps.get(spec["name"]) == fp and f"{spec['name']}.parquet" in files:
            continue
        sql = spec["sql"].format(cols=_select(spec["cols"])) + f" ORDER BY {spec['order']}"
        pq_path = WORK / f"{spec['name']}.parquet"
        csv_path = WORK / f"{spec['name']}.csv.gz" if spec.get("csv") else None
        rows = _write(conn, spec, sql, (), pq_path, csv_out=csv_path)
        cols = [c[0] for c in spec["cols"]]
        if spec["name"] == "documents":
            cols = [c for c in cols if c != "stored_path"] + ["url", "r2_key"]
        _ship(pq_path, _entry(spec, pq_path, rows, "parquet", columns=cols), files)
        if csv_path:
            csv_cols = [c for c in cols if c not in spec.get("drop_from_csv", ())]
            _ship(csv_path, _entry(spec, csv_path, rows, "csv.gz", columns=csv_cols), files)
        if spec["name"] == "documents":
            ar = WORK / "document_urls.aria2.txt.gz"
            n = _aria2_list(conn, ar)
            _ship(ar, _entry({"name": "document_urls", "cols": []}, ar, n, "aria2c input",
                             columns=["url", "out"]), files)
        fps[spec["name"]] = fp
        done.append(spec["name"])
        _write_manifest(files, state)
        log.info("bulk export: %s, %d rows", spec["name"], rows)

    if not only or "document_text" in only:
        top = conn.execute("SELECT max(document_id) FROM doc_text").fetchone()[0] or 0
        written = 0
        for lo in range(0, top + 1, TEXT_PART):
            if written >= max_text_parts or not room():
                break
            hi = lo + TEXT_PART - 1
            part = f"{lo:08d}-{hi:08d}"
            fp = list(conn.execute(
                "SELECT count(*), max(extracted_at) FROM doc_text INDEXED BY idx_doc_text_meta"
                " WHERE document_id BETWEEN ? AND ?", (lo, hi)).fetchone())
            key = f"document_text/{part}.parquet"
            if not fp[0] or (not force and fps.get(key) == fp and key in files):
                continue
            out = WORK / f"{part}.parquet"
            rows = _write(conn, TEXT,
                          "SELECT dt.document_id, d.tender_id, d.filename, dt.method, dt.char_count,"
                          " dt.extracted_at, dt.text FROM doc_text dt JOIN documents d ON d.id = dt.document_id"
                          " WHERE dt.document_id BETWEEN ? AND ? ORDER BY dt.document_id",
                          (lo, hi), out, csv_out=None)
            _ship(out, _entry(TEXT, out, rows, "parquet", part=part), files)
            fps[key] = fp
            written += 1
            done.append(key)
            _write_manifest(files, state)
            log.info("bulk export: %s, %d rows", key, rows)
    if not done and not MANIFEST.exists() and files:
        _write_manifest(files, state)
    objstore.flush_meter()
    return {"written": done, "minutes": round((time.monotonic() - t0) / 60, 1)}


def manifest() -> dict | None:
    """The current manifest, for the API (the local copy of what is in R2)."""
    return _load(MANIFEST, None)


if __name__ == "__main__":
    import argparse

    from .config import setup_logging
    setup_logging(logging.INFO)
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--max-text-parts", type=int, default=3)
    ap.add_argument("--budget-min", type=float, default=150)
    ap.add_argument("--force", action="store_true", help="re-export even unchanged tables")
    ap.add_argument("--only", nargs="*", help="table names (document_text for the text)")
    a = ap.parse_args()
    print(run(max_text_parts=a.max_text_parts, budget_min=a.budget_min, force=a.force,
              only=set(a.only) if a.only else None))
