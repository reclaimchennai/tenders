"""Detail-fetch pipeline: fetch -> archive raw HTML -> parse -> store.

Advances tenders from any status to 'detailed' (or 'failed'), writing clean,
authoritative metadata and document rows parsed from the live detail page.
Optionally downloads live documents in the same pass.
"""

from __future__ import annotations

import gzip
import json
import logging
import sqlite3

from .config import load_config
from .db import connect, init_db
from .doc_lifecycle import note_link_appeared, note_missing, record_event
from .gepnic import Api, PortalError, is_tntenders, parsed_detail, remember, resolve, tender_url
from .http_client import HttpClient
from .parse_detail import FIELD_MAP, cancellation, cancellation_revoked, parse_detail
from .redflags import check_and_flag, check_limited_and_flag
from .util import now_iso, parse_date, parse_money

log = logging.getLogger("pipeline")


def normalise_detail_url(url: str | None) -> str | None:
    """Repair ``FrontEndViewTender`` permalinks minted with the wrong component.

    ``parse_listing.permalink`` rewrites a listing row's ``page=`` to name the
    detail page but leaves ``component=`` as the listing wrote it. Every other
    surface writes ``component=$DirectLink``, but ``WebTenderStatusLists`` — the
    surface both historical backfills run on — writes ``component=view``, and
    the portal answers that pair with "Your session in the client area has
    expired" rather than the tender. Same ``sp`` token, same page, no data.

    That silently disabled recovery for the 15,328 dateless tenders those
    backfills found, which is the entire point of having stored a permalink for
    them, so the shape is corrected here at the moment of use as well as at the
    source.
    """
    if not url or "FrontEndViewTender" not in url:
        return url
    return url.replace("component=view&", "component=%24DirectLink&")


def archive_html(cfg, tender_id: str, html: str, suffix: str = "html") -> str:
    ts = now_iso().replace(":", "").replace("-", "")
    d = cfg.html_dir / tender_id
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{ts}.{suffix}.gz"
    with gzip.open(path, "wt", encoding="utf-8") as f:
        f.write(html)
    return str(path.relative_to(cfg.db_path.parent.parent))


def _apply_fields(conn, tender_id: str, parsed: dict, html_path: str) -> None:
    fields = parsed["fields"]
    corrigenda = parsed.get("corrigenda") or []
    cols: dict = {"tender_id": tender_id}
    for label, (base, is_date, is_money) in FIELD_MAP.items():
        val = fields.get(label)
        if val in (None, "", "NA"):
            val = None
        if is_date:
            cols[base] = parse_date(val)
            cols[f"{base}_raw"] = val
        elif is_money:
            cols[f"{base}_raw"] = val
            if base == "tender_value":
                cols["tender_value_num"] = parse_money(val)
        else:
            cols[base] = val

    cols["raw_json"] = json.dumps(fields, ensure_ascii=False)
    cols["corrigenda_json"] = json.dumps(corrigenda, ensure_ascii=False)
    cols["corrigendum_count"] = len(corrigenda)
    cols["detail_html_path"] = html_path
    cols["status"] = "detailed"
    cols["last_updated_at"] = now_iso()
    cols["detail_read_at"] = cols["last_updated_at"]
    cols["doc_start_at"] = parse_date(fields.get("Document Download / Sale Start Date") or None)

    sets = ", ".join(f"{k} = :{k}" for k in cols if k != "tender_id")
    # A CSV row becomes scraped once its detail page is read. A central-portal
    # row (cppp.py) stays what it is: the source says which portal it is from.
    sets += ", source = CASE WHEN source = 'cppp' THEN 'cppp' ELSE 'scraped' END"
    # A cancellation corrigendum is the only cancellation signal an ordinary
    # detail page carries. It is recorded sticky (COALESCE): the portal can and
    # does drop corrigendum rows, and an archive that quietly un-cancels a
    # tender because a table changed is worse than useless. Only a published
    # revocation clears it.
    cancel = cancellation(corrigenda)
    cols["cancelled_at"] = now_iso() if cancel else None
    cols["cancellation_note"] = (cancel or {}).get("title") if cancel else None
    if cancellation_revoked(corrigenda):
        # The one thing that clears it: the portal's own revocation notice,
        # not a row going missing.
        sets += ", cancelled_at = NULL, cancellation_note = NULL"
    else:
        sets += (", cancelled_at = COALESCE(cancelled_at, :cancelled_at)"
                 ", cancellation_note = COALESCE(cancellation_note, :cancellation_note)")

    # Ensure the row exists (it normally does from discovery/CSV).
    conn.execute(
        "INSERT INTO tenders (tender_id, first_seen_at, last_updated_at) "
        "VALUES (:tender_id, :ts, :ts) ON CONFLICT(tender_id) DO NOTHING",
        {"tender_id": tender_id, "ts": now_iso()},
    )
    conn.execute(f"UPDATE tenders SET {sets} WHERE tender_id = :tender_id", cols)

    # The detail page is the first point at which the bid-submission and
    # advertisement dates exist, so this is where a short-window red flag
    # raised provisionally from a listing row is confirmed — or retracted,
    # if those dates prove the window was never short. Re-read the stored row
    # rather than using `cols`: published_date/closing_date are COALESCEd above
    # and the merged values are what the flag must be judged on.
    row = conn.execute(
        "SELECT published_date, closing_date, raw_json, tender_type FROM tenders"
        " WHERE tender_id = ?", (tender_id,)).fetchone()
    if row is not None:
        try:
            raw = json.loads(row["raw_json"] or "{}")
        except (TypeError, ValueError):
            raw = {}
        check_and_flag(conn, tender_id, row["published_date"], row["closing_date"],
                       raw=raw if isinstance(raw, dict) else {})
        # The detail page is also where tender_type first becomes known — a
        # listing row does not carry it — so restricted bidding is judged here
        # too rather than waiting for the next full backfill.
        check_limited_and_flag(conn, tender_id, row["tender_type"])


def _rejection_reason(fields: dict, tender_id: str) -> str | None:
    """Why this parse must not be written, or None if it is a real detail page.

    An ``sp`` token is an opaque tender key we never mint ourselves, so a token
    that resolves to a *different* tender means the row's provenance is wrong.
    Silently merging that tender's value and dates into this one would fabricate
    a record, which is the one thing an evidence archive may never do.
    """
    if not fields.get("Tender ID") and not fields.get("Organisation Chain"):
        return "no tender fields on page"
    stated = (fields.get("Tender ID") or "").strip()
    if stated and stated != tender_id:
        return f"page is for {stated}"
    return None


def _apply_documents(conn, tender_id: str, documents: list[dict]) -> None:
    """Reconcile the parsed document list against stored rows.

    Beyond the upsert this records the *transitions* the retry schedule and the
    publish-lag report are built on (see doc_lifecycle): a document seen without
    a download link, and a link later appearing for one. The prior row therefore
    has to be read before it is overwritten — the old single-statement upsert
    could not tell "still missing" from "just went missing".
    """
    # A live scrape is the authoritative, clean document list. Drop the
    # low-confidence CSV-recovered rows (mangled filenames) for this tender.
    conn.execute("DELETE FROM documents WHERE tender_id=? AND source='csv'", (tender_id,))
    now = now_iso()
    for d in documents:
        has_link = bool(d.get("download_url"))
        status = "pending" if has_link else "lost"
        prev = conn.execute(
            "SELECT id, status, declared_size, link_first_seen_at,"
            " first_seen_missing_at, attempts FROM documents"
            " WHERE tender_id=? AND filename=? AND section IS ?",
            (tender_id, d["filename"], d.get("section")),
        ).fetchone()

        conn.execute(
            """
            INSERT INTO documents
                (tender_id, filename, section, description, declared_size,
                 download_url, status, source, first_seen_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 'scraped', ?)
            ON CONFLICT(tender_id, filename, section) DO UPDATE SET
                description   = excluded.description,
                declared_size = excluded.declared_size,
                download_url  = excluded.download_url,
                source        = 'scraped',
                first_seen_at = COALESCE(documents.first_seen_at, excluded.first_seen_at),
                -- never downgrade a captured doc back to lost/pending
                status = CASE WHEN documents.status='captured'
                              THEN 'captured' ELSE excluded.status END
            """,
            (
                tender_id,
                d["filename"],
                d.get("section"),
                d.get("description"),
                d.get("declared_size"),
                d.get("download_url"),
                status,
                now,
            ),
        )

        if prev is None:
            row = conn.execute(
                "SELECT id FROM documents WHERE tender_id=? AND filename=? AND section IS ?",
                (tender_id, d["filename"], d.get("section")),
            ).fetchone()
            if row is None:  # pragma: no cover - the insert above just ran
                continue
            doc_id = row["id"]
            if has_link:
                conn.execute(
                    "UPDATE documents SET link_first_seen_at=? WHERE id=?",
                    (now, doc_id))
            else:
                note_missing(conn, doc_id, tender_id, None, 0, first_time=True)
            continue

        doc_id = prev["id"]
        if prev["status"] == "captured":
            # The detail page's own size column is a free change signal: no
            # request of ours is needed to notice a re-published file, so a
            # changed size short-circuits the (expensive) 12-hourly re-download.
            new_size = d.get("declared_size")
            if new_size and prev["declared_size"] and new_size != prev["declared_size"]:
                conn.execute("UPDATE documents SET recheck_at=? WHERE id=?", (now, doc_id))
                record_event(conn, doc_id, tender_id, "declared_size_changed",
                             f"{prev['declared_size']} -> {new_size}", at=now)
            continue

        if has_link:
            # Only a genuine missing -> present transition clears the retry
            # budget. A 'failed' row already has a link; resetting its counter
            # here would erase the download backoff and re-probe every cycle.
            if prev["status"] == "lost" or not prev["link_first_seen_at"]:
                note_link_appeared(conn, doc_id, tender_id)
        else:
            note_missing(conn, doc_id, tender_id, prev["first_seen_missing_at"],
                         prev["attempts"] or 0,
                         first_time=prev["first_seen_missing_at"] is None)


def fetch_and_store_detail(conn, client: HttpClient, cfg, tender_id: str, url: str,
                           download: bool = False, progress=None,
                           recheck_budget: int = 0) -> dict:
    _p = progress or (lambda *_: None)
    if is_tntenders(cfg):
        # Never hold a caller's pending write across the portal: a tender
        # search costs a captcha and several seconds, and the live poll lost
        # its turn to "database is locked" behind one on 2026-12-07.
        if conn.in_transaction:
            conn.commit()
        return _fetch_and_store_api(conn, client, cfg, tender_id, url, download,
                                    _p, recheck_budget)
    fixed = normalise_detail_url(url)
    if fixed != url:
        conn.execute(
            "UPDATE tenders SET detail_url=? WHERE tender_id=? AND detail_url=?",
            (fixed, tender_id, url))
        conn.commit()       # never hold the write lock across the request
        url = fixed
    resp = client.get(url)
    html = resp.text
    html_path = archive_html(cfg, tender_id, html)
    conn.execute(
        "INSERT INTO fetch_log (url, tender_id, http_status, kind, html_path, fetched_at)"
        " VALUES (?, ?, ?, 'detail', ?, ?)",
        (url, tender_id, resp.status_code, html_path, now_iso()),
    )
    if resp.status_code != 200:
        conn.execute(
            "UPDATE tenders SET status='failed', last_updated_at=?, detail_read_at=?"
            " WHERE tender_id=?",
            (now_iso(), now_iso(), tender_id),
        )
        conn.commit()
        return {"tender_id": tender_id, "ok": False, "http": resp.status_code}

    parsed = parse_detail(html, base_url=cfg.base_url)
    # The portal answers several failure modes with a 200 and a page that has no
    # caption/field grid at all — a session-expired notice, a maintenance stub.
    # Writing that parse would overwrite a tender's recovered title, reference
    # number and organisation chain with NULL and then mark it 'detailed', so
    # the loss would never be retried. Refuse it, and fail loudly instead.
    bad = _rejection_reason(parsed["fields"], tender_id)
    if bad:
        conn.execute(
            "UPDATE tenders SET status='failed', last_updated_at=?, detail_read_at=?"
            " WHERE tender_id=?",
            (now_iso(), now_iso(), tender_id),
        )
        conn.commit()
        log.warning("detail page for %s rejected (%s); metadata left intact",
                    tender_id, bad)
        return {"tender_id": tender_id, "ok": False, "rejected": bad}

    _apply_fields(conn, tender_id, parsed, html_path)
    _apply_documents(conn, tender_id, parsed["documents"])
    conn.commit()

    # The full corrigendum history, which the detail page itself does not
    # list. Its links are session-bound, so they are followed now, on this
    # client, and at most daily while the tender's dates can still move.
    n_corr = None
    try:
        from .corrigenda import due as corr_due, ensure as corr_ensure
        from .corrigenda import fetch_and_store as corr_fetch, history_links
        if history_links(html):
            corr_ensure(conn)
            closing = conn.execute("SELECT closing_date FROM tenders WHERE tender_id=?",
                                   (tender_id,)).fetchone()
            if corr_due(conn, tender_id, closing[0] if closing else None,
                        listed=parsed.get("corrigenda")):
                def _keep(h, kind):
                    ts = now_iso().replace(":", "").replace("-", "")
                    d = cfg.html_dir / tender_id
                    d.mkdir(parents=True, exist_ok=True)
                    with gzip.open(d / f"{ts}.corrigenda-{kind}.html.gz", "wt", encoding="utf-8") as f:
                        f.write(h)
                n_corr = corr_fetch(conn, client, tender_id, html, now=now_iso(), archive=_keep)
                conn.commit()
    except Exception as exc:  # noqa: BLE001 - never fail a detail capture over its history
        log.warning("corrigendum history for %s failed: %s", tender_id, exc)
        conn.rollback()

    n_live = sum(1 for d in parsed["documents"] if d.get("download_url"))
    result = {
        "tender_id": tender_id,
        "ok": True,
        "documents": len(parsed["documents"]),
        "live_documents": n_live,
        "corrigenda": n_corr,
    }

    if download and n_live:
        from .download_docs import download_for_tender

        result["downloaded"] = download_for_tender(
            conn, client, cfg, tender_id, detail_url=url, progress=_p,
            recheck_budget=recheck_budget)
    return result


def run_detail_parallel(db_path=None, *, limit: int = 0, workers: int = 8,
                        interval: float = 0.5, jitter: float = 0.3,
                        download: bool = False, open_only: bool = False,
                        progress=None) -> dict:
    """Detail-fetch the ``discovered`` backlog with several workers at once.

    ``open_only`` selects instead the tenders still open (by IST closing date)
    that were never read or still have documents outstanding, closing soonest
    first: the catch-up after an outage, when the portal deletes documents at
    close and the live scraper's single session cannot reach them all in time.

    The status-list enumeration recovers a tender's *existence* but carries no
    dates — the surface simply does not return them — so 657,450 tenders sit
    as bare records that no analysis can use. Only a detail fetch fills in the
    publication date, value and category that the /db dashboard reports on, and
    at run_detail's sequential ~5.6s per tender the backlog is 42 days.

    ``download`` stays off by default and should stay off for this backlog.
    The documents attached to these historical tenders are overwhelmingly
    stage summaries and award documents, which the portal keeps for a decade;
    fetching their metadata is what the analysis needs, and pulling the files
    as well is what took the disk to 5.1 GB free on 2026-09-05.

    Resumable for free: a tender moves discovered -> detailed as it succeeds,
    so a restart re-selects only what is left.
    """
    import queue
    import threading

    from .site_guard import (BACKFILL_MIN_FREE_MB, checkpoint_if_large,
                             disk_ok, wait_until_healthy)

    _p = progress or (lambda m: log.info("%s", m))
    cfg = load_config()
    db_path = db_path or cfg.db_path
    cfg.ensure_dirs()
    init_db(db_path)

    reader = connect(db_path, read_only=True)
    try:
        sql = ("SELECT tender_id, detail_url FROM tenders "
               "WHERE detail_url IS NOT NULL AND status='discovered' "
               "AND (lookup_missed_at IS NULL OR datetime(lookup_missed_at) < datetime('now', '-7 days')) "
               "ORDER BY first_seen_at")
        if open_only:
            sql = ("SELECT t.tender_id, t.detail_url FROM tenders t"
                   " WHERE t.detail_url IS NOT NULL AND t.source IS NOT 'cppp'"
                   "   AND t.closing_date IS NOT NULL"
                   "   AND datetime(t.closing_date) > datetime('now', '+5 hours', '+30 minutes')"
                   "   AND (t.status != 'detailed' OR EXISTS (SELECT 1 FROM documents d"
                   "        WHERE d.tender_id = t.tender_id AND d.status IN ('pending', 'failed')))"
                   " ORDER BY t.closing_date ASC")
        rows = (reader.execute(sql + " LIMIT ?", (limit,)).fetchall()
                if limit and limit > 0 else reader.execute(sql).fetchall())
    finally:
        reader.close()

    jobs: queue.Queue = queue.Queue()
    for r in rows:
        if r["detail_url"]:
            jobs.put((r["tender_id"], r["detail_url"]))
    total = jobs.qsize()
    _p(f"detail backfill: {total:,} tender(s) over {workers} worker(s)")

    lock = threading.Lock()
    stats = {"processed": 0, "ok": 0, "failed": 0, "aborted": False}
    stop = threading.Event()

    def walk() -> None:
        # One connection and one HTTP session per thread: SQLite connections
        # are not shareable across threads (see db.ThreadLocalReader for what
        # sharing one silently does to results), and each client keeps its own
        # politeness spacing.
        # 120s, not the default 30s. Six workers writing concurrently, on a box
        # already running the live scraper, extraction and the maintenance
        # timers, lost 10 of the first 120 tenders to "database is locked" —
        # each one a wasted portal fetch that has to be made again. Waiting is
        # always cheaper than re-fetching.
        conn = connect(db_path, busy_timeout_ms=120_000)
        client = HttpClient(cfg, min_interval=interval, jitter=jitter, backfill=True)
        try:
            while not stop.is_set():
                # This is a backfill of material the portal keeps for years, so
                # it yields to both the disk and the live site — the documents
                # the live scraper is capturing meanwhile are the ones that
                # disappear within days.
                if not disk_ok(min_free_mb=BACKFILL_MIN_FREE_MB):
                    with lock:
                        if not stats["aborted"]:
                            stats["aborted"] = True
                            _p("  disk below the backfill floor; stopping cleanly")
                    stop.set()
                    return
                try:
                    tid, url = jobs.get_nowait()
                except queue.Empty:
                    return
                try:
                    result = fetch_and_store_detail(conn, client, cfg, tid, url,
                                                    download=download)
                    with lock:
                        stats["processed"] += 1
                        if result.get("ok"):
                            stats["ok"] += 1
                        done = stats["processed"]
                except sqlite3.OperationalError as exc:
                    # A stale read snapshot, not plain lock contention: this
                    # kept failing through a 120s busy_timeout, which cannot
                    # help when the connection's snapshot predates another
                    # writer's commit. Reopening takes a fresh one. The portal
                    # fetch is the expensive half and it already succeeded, so
                    # the tender is put back rather than counted as failed —
                    # it stays 'discovered' and would be re-selected anyway.
                    log.warning("detail hit a stale snapshot for %s (%s);"
                                " reopening and requeueing", tid, exc)
                    try:
                        conn.rollback()
                        conn.close()
                    except sqlite3.Error:
                        pass
                    conn = connect(db_path, busy_timeout_ms=120_000)
                    jobs.put((tid, url))
                    continue
                except Exception as exc:  # noqa: BLE001 - one tender, not the run
                    log.warning("detail failed for %s: %s", tid, exc)
                    with lock:
                        stats["processed"] += 1
                        stats["failed"] += 1
                        done = stats["processed"]
                # End the implicit read transaction so this connection is not
                # still holding a snapshot while the next portal fetch runs —
                # several seconds during which other writers commit.
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass
                if done % 500 == 0:
                    _p(f"  [{done:,}/{total:,}] {stats['ok']:,} ok,"
                       f" {stats['failed']:,} failed")
                    wait_until_healthy(progress=_p)
                    checkpoint_if_large(db_path, progress=_p)
        finally:
            client.close()   # the shared backfill slot (portal_guard)
            conn.close()

    threads = [threading.Thread(target=walk, daemon=True, name=f"detail-{i}")
               for i in range(max(1, workers))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    _p(f"detail backfill done: {stats['ok']:,} ok, {stats['failed']:,} failed"
       f" of {stats['processed']:,}")
    return stats


def run_detail(db_path=None, *, limit: int = 50, tender_id: str | None = None,
               download: bool = False) -> dict:
    from tqdm import tqdm

    cfg = load_config()
    db_path = db_path or cfg.db_path
    cfg.ensure_dirs()
    init_db(db_path)
    conn = connect(db_path)
    client = HttpClient(cfg, backfill=True)
    processed: list[dict] = []
    try:
        if tender_id:
            rows = conn.execute(
                "SELECT tender_id, detail_url FROM tenders WHERE tender_id=?",
                (tender_id,),
            ).fetchall()
        else:
            # limit <= 0 means "process every discovered tender".
            sql = ("SELECT tender_id, detail_url FROM tenders "
                   "WHERE detail_url IS NOT NULL AND status='discovered' "
                   "AND (lookup_missed_at IS NULL OR datetime(lookup_missed_at) < datetime('now', '-7 days')) "
                   "ORDER BY first_seen_at")
            rows = (conn.execute(sql + " LIMIT ?", (limit,)).fetchall()
                    if limit and limit > 0 else conn.execute(sql).fetchall())
        rows = [r for r in rows if r["detail_url"]]
        bar = tqdm(rows, unit="tender", ncols=90,
                   bar_format="{l_bar}{bar}| {n_fmt}/{total_fmt} [{elapsed}<{remaining}]")
        for row in bar:
            tid = row["tender_id"]
            bar.set_description(f"{tid[:30]}")
            try:
                result = fetch_and_store_detail(
                    conn, client, cfg, tid, row["detail_url"],
                    download=download, progress=tqdm.write,
                )
                processed.append(result)
                n_live = result.get("live_documents", 0)
                dl = result.get("downloaded") or {}
                if download and n_live:
                    cap = dl.get("captured", 0)
                    fail = dl.get("failed", 0)
                    reason = f"  ↳ {n_live} live docs → {cap} captured" + (
                        f", {fail} failed" if fail else "")
                else:
                    reason = f"  ↳ {result.get('documents', 0)} docs ({n_live} live)"
                tqdm.write(f"  {tid}  {reason}")
            except Exception as exc:  # noqa: BLE001
                log.warning("detail failed for %s: %s", tid, exc)
                tqdm.write(f"  {tid}  ✗ {exc}")
                processed.append({"tender_id": tid, "ok": False, "error": str(exc)})
    finally:
        conn.close()
    ok = sum(1 for r in processed if r.get("ok"))
    tqdm.write(f"\nDone: {ok}/{len(processed)} ok, {client.request_count} requests")
    return {"processed": len(processed), "ok": ok,
            "results": processed[:20], "requests": client.request_count}


def _fetch_and_store_api(conn, client: HttpClient, cfg, tender_id: str, url: str | None,
                         download: bool, _p, recheck_budget: int) -> dict:
    """fetch_and_store_detail for tntenders.gov.in since its 2026-12-06 rebuild.

    The tender is read from the portal's JSON service (gepnic.py) and adapted
    to the old page's labels, so everything from _apply_fields on is the same
    code the HTML path runs. A failure leaves a detailed tender detailed: the
    stored page is still the last one the portal gave us, and flipping 6,596
    of them to 'failed' over an outage (2026-12-06) said otherwise.
    """
    api = Api(client)

    def unanswered(why: str) -> dict:
        # The portal did not answer (error page, maintenance, refused
        # session): that says nothing about the tender, so it is left exactly
        # as it was and stays in every queue. Marking it read would hold a new
        # tender back 12 hours, and a tender can close in less.
        log.warning("tender %s: portal did not answer: %s", tender_id, why)
        return {"tender_id": tender_id, "ok": False, "error": why}

    def failed(why: str, http: int | None = None) -> dict:
        conn.execute(
            "UPDATE tenders SET status = CASE WHEN status='detailed' THEN status ELSE 'failed' END,"
            " last_updated_at=?, detail_read_at=? WHERE tender_id=?",
            (now_iso(), now_iso(), tender_id))
        conn.commit()
        log.warning("tender %s not read from the portal API: %s", tender_id, why)
        out = {"tender_id": tender_id, "ok": False, "rejected": why}
        if http is not None:
            out["http"] = http
        return out

    try:
        wid = resolve(conn, api, tender_id, url)
    except PortalError as exc:
        return unanswered(f"lookup: {exc}")
    if not wid:
        # Not an answer about the tender (gepnic.resolve); held back a week.
        return unanswered("not found by the portal's tender search")
    try:
        data = api.details(wid)
    except PortalError as exc:
        if "no tender in the answer" in str(exc):
            return failed(str(exc))
        return unanswered(str(exc))
    text = json.dumps(data, ensure_ascii=False)
    html_path = archive_html(cfg, tender_id, text, suffix="json")
    conn.execute(
        "INSERT INTO fetch_log (url, tender_id, http_status, kind, html_path, fetched_at)"
        " VALUES (?, ?, 200, 'detail', ?, ?)",
        (tender_url(cfg.host, wid), tender_id, html_path, now_iso()))
    parsed = parsed_detail(data, cfg.host)
    bad = _rejection_reason(parsed["fields"], tender_id)
    if bad:
        conn.commit()
        return failed(bad)
    # A section's zip is only worth fetching while one of its files is not yet
    # held: tenders captured before the rebuild got these files out of the old
    # page's bundle, and re-downloading every such zip would be ~4,700 wasted
    # fetches with nothing new in them.
    docs = []
    for d in parsed["documents"]:
        if d.get("document_type") == "zip-bundle":
            members = [m["filename"] for m in parsed["documents"]
                       if m["section"] == d["section"] and m is not d]
            held = {r[0] for r in conn.execute(
                "SELECT filename FROM documents WHERE tender_id=? AND status='captured'",
                (tender_id,))}
            prior = conn.execute(
                "SELECT status FROM documents WHERE tender_id=? AND filename=? AND section=?",
                (tender_id, d["filename"], d["section"])).fetchone()
            if members and all(m in held for m in members) and prior is None:
                continue
        docs.append(d)
    parsed["documents"] = docs
    _apply_fields(conn, tender_id, parsed, html_path)
    _apply_documents(conn, tender_id, parsed["documents"])
    remember(conn, tender_id, wid)
    # A tender first seen through the API has no page address; give it its
    # identifier one so the queues that require detail_url carry it.
    conn.execute("UPDATE tenders SET detail_url = COALESCE(detail_url, ?),"
                 " sp_token = COALESCE(sp_token, ?) WHERE tender_id = ?",
                 (tender_url(cfg.host, wid), wid, tender_id))
    conn.commit()

    n_live = sum(1 for d in parsed["documents"] if d.get("download_url"))
    result = {"tender_id": tender_id, "ok": True, "documents": len(parsed["documents"]),
              "live_documents": n_live, "corrigenda": len(parsed["corrigenda"])}
    if download and n_live:
        from .download_docs import download_for_tender
        result["downloaded"] = download_for_tender(
            conn, client, cfg, tender_id, detail_url=url, progress=_p,
            recheck_budget=recheck_budget)
    return result
