"""Re-fetch award documents this archive released but cannot serve or read.

Two populations, both created on 2026-09-03 by releases that happened before
retention grew its preconditions:

  * documents with no Drive copy — their bytes are in neither R2, Drive nor
    local disk, so the archive holds nothing but the text it already
    extracted;
  * documents whose text was never extracted — the bytes are safe on Drive,
    but the data the release was supposed to preserve was never captured.

Both are recoverable: the portal serves award documents for a decade, and two
fetched by hand on 2026-09-05 came back as real PDFs. They were re-queued for
the ordinary award sweep, but that queue is ordered recently-closed-first and
holds 326,000+ tenders, so these 2020-2025 rows sit a long way down it. This
probes exactly the affected tenders instead.

Safe to re-run: probe_tender stamps award_probed_at either way, and
store_document clears discarded_at when it writes bytes, so a recovered
document simply becomes an ordinary held document again.
"""

from __future__ import annotations

import logging
import sys

log = logging.getLogger("recover-awards")


def main() -> int:
    from tenders.config import load_config, setup_logging
    from tenders.db import connect
    from tenders.enrich_awards import probe_tender
    from tenders.http_client import HttpClient
    from tenders.site_guard import BACKFILL_MIN_FREE_MB, disk_ok

    setup_logging(logging.INFO)
    cfg = load_config()
    limit = int(sys.argv[1]) if len(sys.argv) > 1 else 0

    reader = connect(cfg.db_path, read_only=True)
    try:
        sql = """SELECT DISTINCT d.tender_id, t.sp_token
                   FROM documents d
                   JOIN tenders t ON t.tender_id = d.tender_id
              LEFT JOIN doc_text x ON x.document_id = d.id
                  WHERE d.status='captured'
                    AND d.section='Award of Contract'
                    AND d.discarded_at IS NOT NULL
                    AND t.sp_token IS NOT NULL
                    AND (d.drive_archive IS NULL
                         OR x.document_id IS NULL
                         OR x.char_count = 0)"""
        if limit:
            sql += f" LIMIT {int(limit)}"
        rows = reader.execute(sql).fetchall()
    finally:
        reader.close()

    log.info("%d tender(s) to re-probe", len(rows))
    conn = connect(cfg.db_path, busy_timeout_ms=120_000)
    client = HttpClient(cfg)
    found = missed = failed = 0
    try:
        for i, r in enumerate(rows, 1):
            if not disk_ok(min_free_mb=BACKFILL_MIN_FREE_MB):
                log.warning("disk below the backfill floor; stopping cleanly")
                break
            try:
                res = probe_tender(conn, client, cfg, r["tender_id"], r["sp_token"])
                if res.get("award"):
                    found += 1
                else:
                    missed += 1
            except Exception as exc:  # noqa: BLE001 - one tender, not the run
                log.warning("probe failed for %s: %s", r["tender_id"], exc)
                failed += 1
            # Release this connection's read snapshot between fetches; each one
            # takes seconds, during which other writers commit.
            try:
                conn.rollback()
            except Exception:  # noqa: BLE001
                pass
            if i % 200 == 0:
                log.info("  [%d/%d] %d recovered, %d had no award, %d failed",
                         i, len(rows), found, missed, failed)
    finally:
        conn.close()
    log.info("done: %d recovered, %d had no award document, %d failed",
             found, missed, failed)
    return 0


if __name__ == "__main__":
    sys.exit(main())
