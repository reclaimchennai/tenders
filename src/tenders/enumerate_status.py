"""Enumerate historical tenders via the "Tenders Status" search.

Every other listing surface on this GePNIC deployment is forward-looking:
the organisation tree and "Tenders by Closing Date" only ever show tenders that
have not closed yet (the latter refuses a past date outright, server-side), and
"Cancelled/Retendered" and "Results of Tenders" are capped at 100 rows with no
pager. ``WebTenderStatusLists`` is the one surface that reaches backwards: its
"Search Criteria I" takes a *tender status* plus a ``fromDate``/``toDate``
range, and its result table pages without limit. That makes it the only way to
recover tenders that opened and closed while the archive was offline.

Shape of the search:
* Criteria I (status + date range + keyword/category filters) takes precedence
  over criteria II and III, so we must leave those blank or they are ignored
  anyway. ``tenderStatus`` is mandatory; the date range narrows what is
  otherwise a 780k-row corpus down to a walkable slice.
* ``fromDate``/``toDate`` filter on **bid submission closing date**, not
  publication date — verified by matching a month's results against tenders we
  already hold dates for. Coverage must therefore be planned along the closing
  axis: a tender published just before an outage but closing during it is found
  in the *closing* month's window, and nothing is missed as long as closing
  windows are contiguous. (Criteria II's ``publishedFromDate``/
  ``publishedToDate`` are silently ignored whenever a status is set.)
* Results are 10 rows per page, advanced by a session-bound ``loadNext`` GET —
  an offset cursor held in the session, not an addressable page number. So a
  window must be walked start-to-finish inside one session; there is no way to
  jump to page N.
* The listing carries Tender ID, title, reference number, organisation chain
  and stage — but **no dates**. Its row links point at a stage-summary page
  rather than at ``FrontEndViewTender``, which is why this surface was read as
  recovering only the *record* that a tender existed.

  That turns out to be half true. The row link's ``sp`` token is an opaque
  tender key, not a session key: rewritten to ``page=FrontEndViewTender`` and
  stripped of ``session=T`` it resolves, in a fresh session, to the tender's
  ordinary detail page — verified against a closed 2025 tender, dates and all.
  So the walk now stores a permalink per row at **zero extra requests**, and
  dating a register entry afterwards costs one ordinary detail fetch instead of
  being impossible. The documents themselves are still gone; what comes back is
  the full metadata record (dates, value, EMD, category, work description,
  document names and sizes, corrigenda).

Because the cursor cannot be addressed, an interrupted window restarts from its
first page on the next run rather than resuming mid-walk. Re-reading rows is
free of consequence (inserts are ON CONFLICT) and costs only the requests it
would have cost to fast-forward the cursor anyway.
"""

from __future__ import annotations

import calendar
import html as htmllib
import logging
import re
from datetime import date

from bs4 import BeautifulSoup

from .captcha import solve_image
from .config import load_config
from .db import init_db
from .index_fts import begin_immediate, commit, open_writer
from .http_client import HttpClient, RequestCapExceeded
from .jsf import extract_form
from .parse_listing import permalink, sp_token
from .util import now_iso

log = logging.getLogger("status")

_PAGE = "WebTenderStatusLists"
_FORM = "frmSearchFilter"
_TENDER_ID = re.compile(r"\d{4}_[A-Za-z]+_\d+_\d+")
_TOTAL = re.compile(r"Total records:\s*(\d+)")
_LOAD_NEXT = re.compile(r'id="loadNext"[^>]*href="([^"]+)"')
# "[Title][Reference number]" packed into one cell.
_TITLE_REF = re.compile(r"^\[(.*)\]\s*\[([^\]]*)\]\s*$", re.DOTALL)

# Portal's tenderStatus dropdown. Every tender sits in exactly one of these, so
# walking all nine over a date range covers that range completely.
STATUSES = {
    "1": "To Be Opened",
    "2": "Technical Bid Opening",
    "3": "Technical Evaluation",
    "4": "Financial Bid Opening",
    "5": "Financial Evaluation",
    "6": "AOC",
    "7": "Retender",
    "8": "Cancelled",
    "9": "Concluded",
}

# The rebuilt portal's name where it differs from the label above (read from
# home/tender-status-search-criteria on 2026-12-09). Matching only: the stage
# stored on a tender keeps the label above, so old and new rows agree.
PORTAL_NAMES = {"To Be Opened": "To Be Opened Tenders"}

# Stages that say something about the tender beyond "it exists", and that the
# schema has somewhere to put.
_CANCELLED_STAGES = {"Cancelled", "Retender"}


def parse_status_rows(html_text: str, host: str = "") -> list[dict]:
    """Return [{tender_id, title, reference_number, organisation_chain, stage,
    detail_url}]."""
    soup = BeautifulSoup(html_text, "lxml")
    table = soup.find("table", id="tabList")
    if table is None:
        return []
    out: list[dict] = []
    seen: set[str] = set()
    for tr in table.find_all("tr"):
        tds = tr.find_all("td")
        if len(tds) < 5:
            continue
        tid = re.sub(r"\s+", "", tds[1].get_text())
        if not _TENDER_ID.fullmatch(tid) or tid in seen:
            continue
        seen.add(tid)
        cell = re.sub(r"\s+", " ", tds[2].get_text(" ", strip=True)).strip()
        m = _TITLE_REF.match(cell)
        title, ref = (m.group(1).strip(), m.group(2).strip()) if m else (cell, None)
        a = tr.find("a", href=True)
        out.append({
            "tender_id": tid,
            "title": htmllib.unescape(title) or None,
            "reference_number": htmllib.unescape(ref) if ref else None,
            "organisation_chain": re.sub(
                r"\s+", " ", tds[3].get_text(" ", strip=True)).strip() or None,
            "stage": re.sub(r"\s+", " ", tds[4].get_text(" ", strip=True)).strip() or None,
            "detail_url": permalink(a["href"], host) if a else None,
        })
    return out


def _search(client: HttpClient, cfg, status: str, from_date: str, to_date: str,
            *, attempts: int = 6, progress=None) -> str | None:
    """Solve the captcha and POST criteria I; return the first result page.

    A rejected captcha re-renders the bare search form, which never contains
    the ``tabList`` result table — so the table's presence is the success test.
    Looking for "Invalid Captcha!" would not work: the page carries that string
    in a JS validation template whatever the outcome.
    """
    _p = progress or (lambda m: log.info(m))
    url = cfg.host + f"/nicgep/app?page={_PAGE}&service=page"
    for i in range(1, attempts + 1):
        resp = client.get(url)
        form = extract_form(resp.text, _FORM)
        if not form or not form.get("captcha_src"):
            log.debug("no captcha form on status search attempt %d", i)
            continue
        # tracked=False: this walk never tells the solver whether an answer was
        # accepted, so every solve it makes would look "unconfirmed" forever and
        # a long backfill would trip the solver's circuit breaker on its own —
        # demoting the document downloads, which are the thing that breaker is
        # actually meant to protect.
        solution = solve_image(form["captcha_src"], tracked=False)
        if not solution:
            continue
        fields = dict(form["fields"])
        fields.update({
            "tenderStatus": status,
            "fromDate": from_date,
            "toDate": to_date,
            "captchaText": solution,
            "Search": "Search",
            "submitmode": "S",
            "submitname": "Search",
        })
        page = client.post(cfg.host + form["action"], data=fields)
        if 'id="tabList"' in page.text:
            return page.text
        _p(f"    status search attempt {i}: captcha rejected, retrying")
    _p(f"    status search failed after {attempts} attempts")
    return None


def _record(conn, rows: list[dict], stage_label: str) -> int:
    """Insert discovered tenders; return the count of genuinely new rows.

    Deliberately never writes ``tender_type`` — the portal's genuine type
    ("Open Tender", "Limited", …) comes from the detail page and a stage label
    is not a substitute for it.
    """
    ts = now_iso()
    new = 0
    for r in rows:
        stage = r.get("stage") or stage_label
        cancelled = ts if stage in _CANCELLED_STAGES else None
        # total_changes counts the ON CONFLICT update too, so it cannot tell a
        # genuinely new tender from a re-listed one — and "how many did this
        # surface add" is the whole point of running the backfill.
        if conn.execute("SELECT 1 FROM tenders WHERE tender_id = ?",
                        (r["tender_id"],)).fetchone() is None:
            new += 1
        conn.execute(
            """
            INSERT INTO tenders (tender_id, title, reference_number,
                organisation_chain, cancelled_at, cancellation_note,
                detail_url, sp_token,
                source, status, first_seen_at, last_updated_at)
            VALUES (:tid, :title, :ref, :org, :cancelled, :note, :url, :sp,
                    'scraped', 'discovered', :ts, :ts)
            ON CONFLICT(tender_id) DO UPDATE SET
                title = COALESCE(tenders.title, excluded.title),
                reference_number = COALESCE(tenders.reference_number, excluded.reference_number),
                organisation_chain = COALESCE(tenders.organisation_chain, excluded.organisation_chain),
                cancelled_at = COALESCE(tenders.cancelled_at, excluded.cancelled_at),
                cancellation_note = COALESCE(tenders.cancellation_note, excluded.cancellation_note),
                detail_url = COALESCE(tenders.detail_url, excluded.detail_url),
                sp_token = COALESCE(tenders.sp_token, excluded.sp_token),
                last_updated_at = excluded.last_updated_at
            """,
            {"tid": r["tender_id"], "title": r["title"], "ref": r["reference_number"],
             "org": r["organisation_chain"], "cancelled": cancelled,
             "note": stage if cancelled else None,
             "url": r.get("detail_url"),
             # A tender found through the JSON service carries its workItemId
             # as its handle, as gepnic-discovered tenders do everywhere.
             "sp": r.get("work_item_id") or sp_token(r.get("detail_url")),
             "ts": ts},
        )
    return new


def _window_key(status: str, from_date: str, to_date: str) -> str:
    return f"status:{status}:{from_date}:{to_date}"


def enumerate_window(conn, client: HttpClient, cfg, status: str,
                     from_date: str, to_date: str, *, max_pages: int = 0,
                     progress=None) -> dict:
    """Walk one (status, date range) slice to exhaustion or ``max_pages``."""
    _p = progress or (lambda m: log.info(m))
    label = STATUSES.get(status, status)
    key = _window_key(status, from_date, to_date)

    done = conn.execute(
        "SELECT complete FROM crawl_state WHERE listing = ?", (key,)).fetchone()
    if done and done["complete"]:
        return {"status": label, "skipped": True, "rows": 0, "new": 0, "pages": 0}

    from .gepnic import is_tntenders
    if is_tntenders(cfg):
        return _enumerate_window_api(conn, client, cfg, label, key, from_date, to_date,
                                     max_pages=max_pages, progress=_p)

    html_text = _search(client, cfg, status, from_date, to_date, progress=_p)
    if html_text is None:
        return {"status": label, "rows": 0, "new": 0, "pages": 0, "complete": False}

    m = _TOTAL.search(BeautifulSoup(html_text, "lxml").get_text(" ", strip=True))
    total = int(m.group(1)) if m else None
    _p(f"  {label} {from_date}..{to_date}: {total if total is not None else '?'} records")

    rows_seen = 0
    new_total = 0
    pages = 0
    complete = True
    while True:
        rows = parse_status_rows(html_text, cfg.host)
        pages += 1
        rows_seen += len(rows)
        begin_immediate(conn)
        new_total += _record(conn, rows, label)
        conn.execute(
            "INSERT INTO crawl_state (listing, page, complete, updated_at) "
            "VALUES (?, ?, 0, ?) ON CONFLICT(listing) DO UPDATE SET "
            "page = excluded.page, updated_at = excluded.updated_at",
            (key, pages, now_iso()),
        )
        commit(conn)
        if max_pages and pages >= max_pages:
            complete = False
            _p(f"    page cap ({max_pages}) reached for {label} {from_date}")
            break
        nxt = _LOAD_NEXT.search(html_text)
        if not nxt:
            break
        try:
            resp = client.get(cfg.host + htmllib.unescape(nxt.group(1)))
        except RequestCapExceeded:
            complete = False
            _p("    request cap reached mid-window")
            break
        if resp.status_code != 200:
            complete = False
            break
        html_text = resp.text

    if complete:
        begin_immediate(conn)
        conn.execute(
            "UPDATE crawl_state SET complete = 1, updated_at = ? WHERE listing = ?",
            (now_iso(), key),
        )
        commit(conn)
    _p(f"    {label} {from_date}: {rows_seen} rows over {pages} pages, {new_total} new")
    return {"status": label, "rows": rows_seen, "new": new_total, "pages": pages,
            "total": total, "complete": complete}


def _iso(d: str) -> str:
    """dd/MM/yyyy -> yyyy-MM-dd."""
    day, month, year = d.split("/")
    return f"{year}-{month}-{day}"


def _enumerate_window_api(conn, client: HttpClient, cfg, label: str, key: str,
                          from_date: str, to_date: str, *, max_pages: int = 0,
                          progress=None) -> dict:
    """enumerate_window for tntenders' JSON service (since 2026-12-06).

    A window is marked complete only when the rows collected reach the total
    the portal itself reported for it. The HTML walk ended a window wherever
    the "next" link stopped, so a session-expired page (no rows, no link) would
    have marked the window searched and empty — and the window this tool is
    for, a month the archive was offline, would have been skipped for good.
    """
    from .gepnic import Api, PortalError, remember, tender_url
    _p = progress or (lambda m: log.info(m))
    api = Api(client)
    try:
        offered = api.status_labels()
    except PortalError as exc:
        _p(f"  {label} {from_date}: status list unavailable ({exc}); window left open")
        return {"status": label, "rows": 0, "new": 0, "pages": 0, "complete": False}
    # Our labels are the old page's; the rebuilt portal's may be spelled
    # differently. An unmatched status is skipped, never guessed at.
    norm = {" ".join(o.lower().replace("_", " ").split()): o for o in offered}
    wanted = PORTAL_NAMES.get(label, label)
    portal_label = norm.get(" ".join(wanted.lower().split()))
    if portal_label is None:
        _p(f"  {label}: not among the portal's statuses {offered}; window left open")
        return {"status": label, "rows": 0, "new": 0, "pages": 0, "complete": False,
                "unmatched": True}

    rows_seen = new_total = pages = 0
    total = None
    complete = False
    try:
        for items, total in api.status_pages(portal_label, _iso(from_date), _iso(to_date),
                                             max_pages=max_pages or None):
            pages += 1
            rows = [{"tender_id": i["tenderId"], "title": i.get("tenderTitle"),
                     "reference_number": i.get("tenderRefNo"),
                     "organisation_chain": i.get("orgChain"),
                     "detail_url": tender_url(cfg.host, i["id"]) if i.get("id") else None,
                     "work_item_id": i.get("id")}
                    for i in items if i.get("tenderId")]
            rows_seen += len(rows)
            begin_immediate(conn)
            new_total += _record(conn, rows, label)
            for r in rows:
                remember(conn, r["tender_id"], r["work_item_id"])
            conn.execute(
                "INSERT INTO crawl_state (listing, page, complete, updated_at) "
                "VALUES (?, ?, 0, ?) ON CONFLICT(listing) DO UPDATE SET "
                "page = excluded.page, updated_at = excluded.updated_at",
                (key, pages, now_iso()))
            commit(conn)
        complete = total is not None and rows_seen >= total
    except PortalError as exc:
        _p(f"    {label} {from_date}: status search failed after {pages} pages: {exc}")
    except RequestCapExceeded:
        _p("    request cap reached mid-window")
    if complete:
        begin_immediate(conn)
        conn.execute("UPDATE crawl_state SET complete = 1, updated_at = ? WHERE listing = ?",
                     (now_iso(), key))
        commit(conn)
    _p(f"    {label} {from_date}: {rows_seen} of {total} rows over {pages} pages,"
       f" {new_total} new{'' if complete else ' — window left open'}")
    return {"status": label, "rows": rows_seen, "new": new_total, "pages": pages,
            "total": total, "complete": complete}


def month_windows(start: str, end: str) -> list[tuple[str, str]]:
    """Calendar-month closing-date (from, to) pairs in the portal's dd/MM/yyyy.

    Months are the natural slice: small enough that a single interrupted window
    is cheap to redo, and contiguous months leave no closing date uncovered.
    """
    sy, sm = (int(x) for x in start.split("-"))
    ey, em = (int(x) for x in end.split("-"))
    out = []
    y, mth = sy, sm
    while (y, mth) <= (ey, em):
        last = calendar.monthrange(y, mth)[1]
        out.append((f"01/{mth:02d}/{y}", f"{last:02d}/{mth:02d}/{y}"))
        mth += 1
        if mth == 13:
            y, mth = y + 1, 1
    return out


def run_status(db_path=None, *, statuses: list[str] | None = None,
               start: str | None = None, end: str | None = None,
               max_pages_per_window: int = 0, progress=None) -> dict:
    """Backfill discovered tenders for every (status, month) in the range."""
    _p = progress or (lambda m: log.info(m))
    cfg = load_config()
    db_path = db_path or cfg.db_path
    cfg.ensure_dirs()
    init_db(db_path)
    # open_writer, not connect: this runs for hours beside the live scraper,
    # and a plain connection's deferred transaction cannot upgrade to a write
    # under contention — busy_timeout does not cover that case, so a single
    # passing scraper commit killed a whole month's walk after the rows had
    # already been fetched (5,051 AOC records for June 2025, discarded).
    conn = open_writer(db_path)
    client = HttpClient(cfg, backfill=True)
    statuses = statuses or list(STATUSES)
    today = date.today()
    start = start or f"{today.year - 1}-{today.month:02d}"
    end = end or f"{today.year}-{today.month:02d}"

    summary = {"windows": 0, "rows": 0, "new": 0, "incomplete": []}
    try:
        for from_date, to_date in month_windows(start, end):
            for status in statuses:
                try:
                    res = enumerate_window(conn, client, cfg, status, from_date,
                                           to_date, max_pages=max_pages_per_window,
                                           progress=_p)
                except RequestCapExceeded:
                    _p("request cap reached; stopping status backfill")
                    return summary
                if res.get("skipped"):
                    continue
                summary["windows"] += 1
                summary["rows"] += res["rows"]
                summary["new"] += res["new"]
                if not res.get("complete"):
                    summary["incomplete"].append(
                        f"{STATUSES.get(status, status)} {from_date}")
    finally:
        conn.close()
    summary["requests"] = client.request_count
    return summary


# ---------------------------------------------------------------------------
# Parallel window walking
# ---------------------------------------------------------------------------
#
# A single window cannot be parallelised: the pager is an offset cursor held in
# the session, so a window has to be walked start-to-finish by one worker. But
# windows are independent of each other, and there are nine statuses across
# every month of the archive's history — hundreds of them. That is the axis.
#
# Each worker owns its HttpClient (own session, own captcha unlock, own cursor)
# and its own database connection. Writes are not funnelled through one thread
# here, unlike the stage sweep: enumerate_window commits once per page of ~50
# rows, so contention is occasional rather than constant, and begin_immediate
# with its retry already handles it. Restructuring for a writer thread would
# mean threading a queue through a function that also has to stay usable
# serially.


def run_status_parallel(db_path=None, *, statuses: list[str] | None = None,
                        start: str | None = None, end: str | None = None,
                        workers: int = 4, interval: float = 1.0,
                        jitter: float = 0.5, max_pages_per_window: int = 0,
                        progress=None) -> dict:
    """Walk every (status, month) window in the range, several at a time.

    Windows already marked complete are skipped by ``enumerate_window`` itself,
    so this is resumable: re-running after an interruption costs only the
    windows that were mid-flight.
    """
    import queue
    import threading

    _p = progress or (lambda m: log.info(m))
    cfg = load_config()
    db_path = db_path or cfg.db_path
    cfg.ensure_dirs()
    init_db(db_path)
    statuses = statuses or list(STATUSES)
    today = date.today()
    start = start or f"{today.year - 1}-{today.month:02d}"
    end = end or f"{today.year}-{today.month:02d}"

    jobs: queue.Queue = queue.Queue()
    for from_date, to_date in month_windows(start, end):
        for status in statuses:
            jobs.put((status, from_date, to_date))
    total = jobs.qsize()
    _p(f"status backfill: {total} window(s) over {workers} worker(s)")

    lock = threading.Lock()
    summary = {"windows": 0, "rows": 0, "new": 0, "skipped": 0,
               "incomplete": [], "errors": 0, "aborted": False}
    stop = threading.Event()

    def walk() -> None:
        from .site_guard import BACKFILL_MIN_FREE_MB, disk_ok

        conn = open_writer(db_path)
        client = HttpClient(cfg, min_interval=interval, jitter=jitter, backfill=True)
        try:
            while not stop.is_set():
                if not disk_ok(min_free_mb=BACKFILL_MIN_FREE_MB):
                    with lock:
                        if not summary["aborted"]:
                            summary["aborted"] = True
                            _p("  disk below the safety floor; stopping the"
                               " backfill cleanly (resume when space frees up)")
                    stop.set()
                    return
                try:
                    status, from_date, to_date = jobs.get_nowait()
                except queue.Empty:
                    return
                try:
                    res = enumerate_window(conn, client, cfg, status, from_date,
                                           to_date, max_pages=max_pages_per_window,
                                           progress=_p)
                except RequestCapExceeded:
                    _p("  request cap reached; worker stopping")
                    return
                except Exception as exc:  # noqa: BLE001 - one window, not the run
                    log.warning("window %s %s failed: %s", status, from_date, exc)
                    with lock:
                        summary["errors"] += 1
                    continue
                # Same courtesy the stage sweep pays: a window is thousands
                # of pages, and the readers come first.
                from .site_guard import checkpoint_if_large, wait_until_healthy
                wait_until_healthy(progress=_p)
                checkpoint_if_large(db_path, progress=_p)
                with lock:
                    if res.get("skipped"):
                        summary["skipped"] += 1
                        continue
                    summary["windows"] += 1
                    summary["rows"] += res["rows"]
                    summary["new"] += res["new"]
                    if not res.get("complete"):
                        summary["incomplete"].append(
                            f"{STATUSES.get(status, status)} {from_date}")
                    done = summary["windows"] + summary["skipped"]
                    _p(f"  [{done}/{total}] {STATUSES.get(status, status)}"
                       f" {from_date}: +{res['new']} new"
                       f" (running total {summary['new']:,})")
        finally:
            conn.close()

    threads = [threading.Thread(target=walk, daemon=True, name=f"status-{i}")
               for i in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return summary
