"""Resumable, captcha-free enumeration of tenders via the organisation tree.

"Tenders by Organisation" exposes a tree of organisations (each with a tender
count) whose drill-down links are plain session-bound GET links — no captcha,
unlike the keyword search. Walking the tree to its leaves yields every currently
listed tender's stable permalink and Tender ID, which we store as 'discovered'
for the detail pipeline to enrich.

Discovery is idempotent (ON CONFLICT DO NOTHING on Tender ID), so re-runs only
add genuinely new tenders. Drill links are session-bound, so the whole walk runs
inside one HttpClient session.
"""

from __future__ import annotations

import logging

from .config import load_config
from .db import connect, init_db, retry_locked
from .http_client import HttpClient, RequestCapExceeded
from .parse_listing import parse_org_tree, parse_tender_list
from .util import now_iso

log = logging.getLogger("enumerate")

MAX_DEPTH = 6


def _record_tenders(conn, tenders: list[dict]) -> int:
    """Insert newly discovered tenders. Returns the count of genuinely new rows.

    Shares the upsert with the newest-first poll (latest_active.record_row)
    because the two surfaces return identical rows and both carry the dates a
    short-bid-window flag needs. Discovery used to store only id/title/url here,
    which is why a tender sat undateable — and so unflaggable — until the detail
    queue eventually reached it, hours or days later.
    """
    from .latest_active import record_row

    new = 0
    for t in tenders:
        outcome, _ = record_row(conn, t)
        new += 1 if outcome == "new" else 0
    return new


def safe_tick(tick, conn, client, **kw) -> None:
    """Run the short-window poll and capture retry without letting their
    failure end the pass that lent them its session."""
    try:
        tick(conn, client, **kw)
    except RequestCapExceeded:
        raise
    except Exception as exc:  # noqa: BLE001
        log.warning("tick failed (pass continues): %s", exc)
        try:
            conn.rollback()
        except Exception:  # noqa: BLE001
            pass


def _walk(conn, client: HttpClient, cfg, start_url: str, *, tick=None) -> dict:
    """Depth-first drill of the organisation tree.

    ``tick`` is called once per fetched page. The walk is hundreds of requests
    long, which is long enough for a short-window tender to be published and
    closed inside it, so the newest-first poll needs a chance to run in here
    rather than waiting for the walk to end (see latest_active.LatestWatch).
    """
    from .gepnic import is_tntenders
    if is_tntenders(cfg):
        return _walk_api(conn, client, cfg, tick=tick)
    from tqdm import tqdm

    host = cfg.host
    stack = [(start_url, 0)]
    visited: set[str] = set()
    orgs_seen = 0
    tenders_seen = 0

    # Unknown depth upfront — use a spinner bar that tracks requests made.
    bar = tqdm(desc="Walking org tree", unit="req", ncols=90)
    try:
        while stack:
            url, depth = stack.pop()
            if url in visited or depth > MAX_DEPTH:
                continue
            visited.add(url)
            bar.update(1)
            bar.set_postfix(orgs=orgs_seen, tenders=tenders_seen, refresh=False)
            try:
                resp = client.get(url)
            except RequestCapExceeded:
                tqdm.write("request cap reached; stopping walk")
                break
            html_text = resp.text if resp.status_code == 200 else ""
            tenders = parse_tender_list(html_text, host) if html_text else []

            # Logged and recorded in one short transaction, committed before
            # the next request. The log row used to wait for a page that
            # listed tenders, so on an org-only page it held the write lock
            # through the next portal request, up to two minutes. A lock
            # error retries this page's rows instead of ending the walk: the
            # walk is the only full listing of what is open, and one error
            # used to abort the whole forward pass (2026-11-07..13).
            def _save(url=url, status=resp.status_code, tenders=tenders):
                conn.execute(
                    "INSERT INTO fetch_log (url, http_status, kind, fetched_at) "
                    "VALUES (?, ?, 'listing', ?)",
                    (url, status, now_iso()),
                )
                if tenders:
                    _record_tenders(conn, tenders)
            try:
                retry_locked(conn, _save, what=f"listing page {len(visited)}")
            except Exception as exc:  # noqa: BLE001
                log.warning("listing page not recorded (%s); the next walk"
                            " or the newest-first poll will list it again", exc)
                conn.rollback()
            if resp.status_code != 200:
                continue
            if tenders:
                tenders_seen += len(tenders)
                tqdm.write(f"  +{len(tenders)} tenders  (total {tenders_seen})")

            # Recurse into sub-organisations (skip the root self-link).
            orgs = parse_org_tree(html_text, host)
            for org in orgs:
                if org["drill_url"] not in visited:
                    orgs_seen += 1
                    stack.append((org["drill_url"], depth + 1))

            if tick is not None:
                safe_tick(tick, conn, client)
    finally:
        bar.close()

    return {"orgs_visited": orgs_seen, "tenders_discovered": tenders_seen,
            "requests": client.request_count}


def _walk_api(conn, client: HttpClient, cfg, *, tick=None) -> dict:
    """The full active listing from tntenders' JSON service (since 2026-12-06).

    The organisation tree was the old portal's only captcha-free full listing;
    the new one has no tree, but its active-tender search pages through every
    open tender, 50 a page, after one captcha. Rows are recorded exactly as the
    newest-first poll records them (latest_active.record_row), so a tender's
    work_item_id and dates come from whichever surface saw it last.
    """
    from .gepnic import Api, PortalError, list_row, remember
    from .latest_active import record_row

    api = Api(client)
    seen = pages = 0
    total = None
    try:
        for items, total in api.pages("/activesearch/active-tender-list"):
            rows = [list_row(i, cfg.host) for i in items if i.get("tenderId")]

            def _save(rows=rows):
                conn.execute("INSERT INTO fetch_log (url, http_status, kind, fetched_at)"
                             " VALUES (?, 200, 'listing', ?)",
                             (cfg.host + "/nggepnic_home_service/activesearch/active-tender-list",
                              now_iso()))
                for r in rows:
                    record_row(conn, r)
                    remember(conn, r["tender_id"], r.get("work_item_id"))
            try:
                retry_locked(conn, _save, what=f"listing page {pages + 1}")
            except Exception as exc:  # noqa: BLE001
                log.warning("listing page not recorded (%s)", exc)
                conn.rollback()
            pages += 1
            seen += len(rows)
            if tick is not None:
                safe_tick(tick, conn, client)
    except RequestCapExceeded:
        log.warning("request cap reached; stopping walk")
    except PortalError as exc:
        log.warning("active listing stopped after %d pages: %s", pages, exc)
    log.info("active listing: %d tenders over %d pages (portal count %s)", seen, pages, total)
    return {"orgs_visited": 0, "tenders_discovered": seen, "pages": pages,
            "portal_count": total, "requests": client.request_count}


def run_backfill(db_path=None, *, listing: str = "both", max_pages: int = 0) -> dict:
    cfg = load_config()
    db_path = db_path or cfg.db_path
    cfg.ensure_dirs()
    init_db(db_path)
    conn = connect(db_path)
    client = HttpClient(cfg)
    results: dict = {}
    try:
        if listing in ("active", "both"):
            log.info("enumerating ACTIVE tenders via organisation tree")
            results["active"] = _walk(conn, client, cfg, cfg.active_org_url)
        from .gepnic import is_tntenders
        if listing in ("archive", "both") and is_tntenders(cfg):
            # The rebuilt portal (2026-12-06) has no archive listing; _walk
            # would walk the active list again under the wrong name. Closed
            # tenders come from the status search: tenders-status-backfill.
            log.info("no archive listing on the rebuilt portal; use tenders-status-backfill")
            results["archive"] = {"skipped": "use tenders-status-backfill"}
        elif listing in ("archive", "both"):
            log.info("enumerating ARCHIVE tenders")
            results["archive"] = _walk(conn, client, cfg, cfg.archive_page)
        # Mark crawl state.
        conn.execute(
            "INSERT INTO crawl_state (listing, complete, updated_at) VALUES (?, 1, ?) "
            "ON CONFLICT(listing) DO UPDATE SET complete=1, updated_at=excluded.updated_at",
            (listing, now_iso()),
        )
        conn.commit()
    finally:
        conn.close()
    return results
