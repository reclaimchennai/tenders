"""Chennai Metro Rail Limited's tenders on the central portal, eprocure.gov.in.

The central portal runs the same GePNIC software as tntenders.gov.in, so its
pages parse with the same parsers (``parse_listing``, ``parse_detail``), and a
detail page is captured by the same ``pipeline.fetch_and_store_detail`` given
a configuration whose host is eprocure.gov.in.

**Fenced off from every tntenders job.** No work queue in this repository
filters on ``source``; each one selects rows with ``detail_url`` or
``sp_token`` set and rebuilds a tntenders URL. So a CPPP tender is stored with
``source='cppp'`` and both left NULL, and its portal link lives here in
``cppp_tenders``. Nothing written for tntenders can then fetch it from the
wrong host. A new job that queues on ``tenders`` must keep it that way.

**Everything the tntenders capture takes, by the same modules**, each given
this portal's configuration and session:

- detail page, corrigendum history and documents
  (``pipeline.fetch_and_store_detail`` with ``download=True``; the portal's
  document captcha is solved once per session by ``download_docs``, as on
  tntenders);
- after closing, the stage summary with its documents and comparative chart
  (``stage_summary._fetch_one`` / ``_store_result``);
- the award (AOC) document (``enrich_awards.probe_tender``).

Documents stop at the backfill disk floor (``site_guard``), which a single
tender's drawings (150 MB and more) can approach.

Only one organisation is followed: ``ORGANISATION``. The organisation tree's
links are session-bound tokens, so the row is found by name each run.
"""

from __future__ import annotations

import copy
import logging
import time

from .config import Config, load_config
from .db import connect
from .http_client import HttpClient
from .parse_listing import parse_org_tree, parse_tender_list, sp_token
from .util import now_iso

log = logging.getLogger("cppp")

HOST = "https://eprocure.gov.in"
APP = HOST + "/eprocure/app"
ORG_PAGE = APP + "?page=FrontEndTendersByOrganisation&service=page"
ORGANISATION = "Chennai Metro Rail Limited"
# The portal lists CMRL twice: its own tenders, and those under its Asian
# Development Bank loan.
ORGANISATIONS = (ORGANISATION, "Chennai Metro Rail Limited - ADB Tenders")
STATUS_PAGE = APP + "?page=WebTenderStatusLists&service=page"
HISTORY_EVERY_H = 24
SOURCE = "cppp"

SCHEMA = """
CREATE TABLE IF NOT EXISTS cppp_tenders (
    tender_id      TEXT PRIMARY KEY,
    organisation   TEXT,
    detail_url     TEXT,          -- the portal's permalink (eprocure.gov.in)
    listed_at      TEXT,          -- last seen in the organisation's active list
    stage          TEXT,          -- the stage the status search last gave
    first_seen_at  TEXT,
    sp_token       TEXT,          -- the portal's token, for status and award pages
    detailed_at    TEXT,          -- last detail capture
    detail_error   TEXT
);
"""


def ensure(conn) -> None:
    conn.executescript(SCHEMA)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(cppp_tenders)")}
    for col in ("sp_token", "stage"):
        if col not in cols:
            conn.execute(f"ALTER TABLE cppp_tenders ADD COLUMN {col} TEXT")


def config(cfg: Config | None = None) -> Config:
    """The archive's configuration with the central portal as its host."""
    cfg = cfg or load_config()
    raw = copy.deepcopy(cfg.raw)
    raw["site"]["host"] = HOST
    raw["site"]["base_url"] = APP
    return Config(raw=raw)


def client(cfg: Config) -> HttpClient:
    c = HttpClient(cfg, min_interval=3.0, jitter=1.5)
    # bootstrap() opens /nicgep/app, tntenders' path; open this portal's.
    c._bootstrapped = True
    c.get(APP)
    return c


def listed(c: HttpClient) -> list[dict]:
    """The organisations' currently listed tenders, every page of them."""
    orgs = {o["name"]: o for o in parse_org_tree(c.get(ORG_PAGE).text, HOST)}
    if ORGANISATION not in orgs:
        raise RuntimeError(f"{ORGANISATION!r} not in the central portal's organisation list")
    seen, out = set(), []
    for name in ORGANISATIONS:
        org = orgs.get(name)
        if org is None:      # an organisation with nothing open is not in the tree
            continue
        url, pages = org["drill_url"], 0
        while url and pages < 20:
            html = c.get(url).text
            for r in parse_tender_list(html, HOST):
                if r["tender_id"] not in seen:
                    seen.add(r["tender_id"])
                    out.append(dict(r, organisation=name))
            pages += 1
            url = _next_page(html)
        log.info("%s: listed (portal count %s)", name, org["count"])
    return out


def history(conn, c: HttpClient, organisation: str, *, attempts: int = 15,
            max_pages: int = 300) -> dict:
    """Every tender the portal still holds for ``organisation``, closed ones
    included, from the Tender Status search.

    The organisation tree shows only what is open. The status search reaches
    back, and its Search Criteria II needs nothing but an organisation (on
    tntenders the walk is by status and month because Criteria I has no
    organisation field). One captcha per search; the results then page by a
    session-bound loadNext link, so the walk runs start to finish in this
    session. Rows carry id, title, reference, organisation chain and stage,
    and a link that resolves to the tender's detail page."""
    from bs4 import BeautifulSoup
    import html as h
    from .captcha import solve_image
    from .enumerate_status import _LOAD_NEXT, _TOTAL, parse_status_rows
    from .jsf import extract_form
    page = None
    for i in range(1, attempts + 1):
        resp = c.get(STATUS_PAGE)
        form = extract_form(resp.text, "frmSearchFilter")
        if not form or not form.get("captcha_src"):
            continue
        sel = BeautifulSoup(resp.text, "lxml").find("select", {"name": "OrganName"})
        value = next((o.get("value") for o in (sel.find_all("option") if sel else [])
                      if o.get_text(strip=True) == organisation), None)
        if value is None:
            raise RuntimeError(f"{organisation!r} not in the status search's organisations")
        # tracked=False, as in enumerate_status: this walk does not report back
        # to the solver, so its solves must not count against the breaker that
        # protects document downloads.
        solution = solve_image(form["captcha_src"], tracked=False)
        if not solution:
            continue
        fields = dict(form["fields"])
        fields.update({"OrganName": value, "captchaText": solution, "Search": "Search",
                       "submitmode": "S", "submitname": "Search"})
        page = c.post(HOST + form["action"], data=fields).text
        if 'id="tabList"' in page:
            break
        page = None
    if page is None:
        return {"organisation": organisation, "ok": False}
    m = _TOTAL.search(BeautifulSoup(page, "lxml").get_text(" ", strip=True))
    total = int(m.group(1)) if m else None
    rows, pages = [], 0
    while page and pages < max_pages:
        rows += parse_status_rows(page, HOST)
        pages += 1
        nxt = _LOAD_NEXT.search(page)
        page = c.get(HOST + h.unescape(nxt.group(1))).text if nxt else None
    now = now_iso()
    new = record(conn, [dict(r, organisation=organisation) for r in rows], now=now, listed=False)
    for r in rows:
        conn.execute("UPDATE cppp_tenders SET stage=? WHERE tender_id=?", (r.get("stage"), r["tender_id"]))
    conn.execute("INSERT INTO crawl_state (listing, page, complete, updated_at) VALUES (?,?,?,?)"
                 " ON CONFLICT(listing) DO UPDATE SET page=excluded.page,"
                 " complete=excluded.complete, updated_at=excluded.updated_at",
                 (f"cppp:history:{organisation}", pages, int(page is None), now))
    conn.commit()
    out = {"organisation": organisation, "ok": True, "total": total, "rows": len(rows),
           "pages": pages, "new": len(new), "complete": page is None}
    log.info("history: %s", out)
    return out


def history_due(conn, organisation: str) -> bool:
    row = conn.execute("SELECT updated_at, complete FROM crawl_state WHERE listing=?",
                       (f"cppp:history:{organisation}",)).fetchone()
    return row is None or not row[1] or row[0] < now_iso_hours_ago(HISTORY_EVERY_H)


def now_iso_hours_ago(h: float) -> str:
    import datetime as dt
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=h)).isoformat(timespec="seconds")


def _next_page(html: str) -> str | None:
    import re
    import html as h
    m = re.search(r'<a[^>]+id="linkFwd"[^>]+href="([^"]+)"', html)
    return HOST + h.unescape(m.group(1)) if m else None


def record(conn, rows: list[dict], *, now: str, listed: bool = True) -> list[str]:
    """Insert or refresh listing or status-search rows. Returns ids that are
    new. ``listed`` is whether they came from the open-tenders list."""
    ensure(conn)
    new = []
    for r in rows:
        tid = r["tender_id"]
        have = conn.execute("SELECT source FROM tenders WHERE tender_id=?", (tid,)).fetchone()
        if have is None:
            conn.execute(
                "INSERT INTO tenders (tender_id, title, reference_number, organisation_chain,"
                " published_date_raw, closing_date_raw, opening_date_raw,"
                " source, status, first_seen_at, last_updated_at)"
                " VALUES (?,?,?,?,?,?,?,?, 'discovered', ?, ?)",
                (tid, r["title"], r["reference_number"], r["organisation_chain"],
                 r.get("published_raw"), r.get("closing_raw"), r.get("opening_raw"),
                 SOURCE, now, now))
            new.append(tid)
        elif have[0] != SOURCE:
            # A tntenders id never has the CMRL code, so this is not expected;
            # if it happens, the existing row is not this module's to change.
            log.warning("%s already stored with source %s; left alone", tid, have[0])
            continue
        if not r.get("detail_url"):
            continue
        conn.execute(
            "INSERT INTO cppp_tenders (tender_id, organisation, detail_url, sp_token, listed_at,"
            " first_seen_at) VALUES (?,?,?,?,?,?) ON CONFLICT(tender_id) DO UPDATE SET"
            " detail_url=excluded.detail_url, sp_token=excluded.sp_token,"
            " listed_at=coalesce(excluded.listed_at, cppp_tenders.listed_at)",
            (tid, r.get("organisation") or ORGANISATION, r["detail_url"],
             sp_token(r["detail_url"]), now if listed else None, now))
    conn.commit()
    return new


def due(conn, *, hours: int = 20) -> list[tuple[str, str]]:
    """Tenders whose detail page is older than ``hours`` and that are still
    listed or closed within 60 days: dates, corrigenda and documents move
    while a tender is open, and tntenders' stale-page sweep keeps the same
    60 days."""
    return [tuple(r) for r in conn.execute(
        "SELECT c.tender_id, c.detail_url FROM cppp_tenders c JOIN tenders t USING (tender_id)"
        " WHERE c.detail_url IS NOT NULL AND (c.detailed_at IS NULL OR c.detailed_at < ?)"
        " AND (c.listed_at >= ? OR t.closing_date IS NULL OR t.closing_date >= ?)"
        " ORDER BY c.detailed_at IS NOT NULL, c.detailed_at",
        (_hours_ago(hours), _hours_ago(hours * 2), _ist_days_ago(60)))]


def _ist_now():
    import datetime as dt
    # Stored dates are the portal's, India time; this box keeps UTC.
    return dt.datetime.utcnow() + dt.timedelta(hours=5, minutes=30)


def _ist_days_ago(days: float) -> str:
    import datetime as dt
    return (_ist_now() - dt.timedelta(days=days)).isoformat(timespec="seconds")


def stage_due(conn) -> list[tuple[str, str]]:
    """Closed, not cancelled, no award recorded yet: the stage summary fills
    in at opening and through evaluation. Every 2 days for 120 days after
    closing, then fortnightly up to two years; older tenders (the history
    walk's) are read once."""
    now = _ist_now().isoformat(timespec="seconds")
    return [tuple(r) for r in conn.execute(
        "SELECT t.tender_id, c.sp_token FROM cppp_tenders c JOIN tenders t USING (tender_id)"
        " WHERE c.sp_token IS NOT NULL AND t.cancelled_at IS NULL AND t.awarded_at IS NULL"
        " AND t.closing_date IS NOT NULL AND t.closing_date < ?"
        " AND (t.stage_probed_at IS NULL"
        "      OR (t.closing_date >= ? AND t.stage_probed_at < ?)"
        "      OR (t.closing_date >= ? AND t.stage_probed_at < ?))"
        " ORDER BY t.stage_probed_at IS NOT NULL, t.stage_probed_at",
        (now, _ist_days_ago(120), _hours_ago(48), _ist_days_ago(730), _hours_ago(14 * 24)))]


def award_due(conn) -> list[tuple[str, str]]:
    """Closed, not cancelled, no award yet: weekly up to two years after
    closing, once for anything older."""
    return [tuple(r) for r in conn.execute(
        "SELECT t.tender_id, c.sp_token FROM cppp_tenders c JOIN tenders t USING (tender_id)"
        " WHERE c.sp_token IS NOT NULL AND t.cancelled_at IS NULL AND t.awarded_at IS NULL"
        " AND t.closing_date IS NOT NULL AND t.closing_date < ?"
        " AND (t.award_probed_at IS NULL OR (t.closing_date >= ? AND t.award_probed_at < ?))",
        (_ist_now().isoformat(timespec="seconds"), _ist_days_ago(730), _hours_ago(7 * 24)))]


def _hours_ago(h: int) -> str:
    import datetime as dt
    return (dt.datetime.now() - dt.timedelta(hours=h)).isoformat(timespec="seconds")


def _docs_ok(cfg) -> bool:
    from .site_guard import BACKFILL_MIN_FREE_MB, disk_ok
    return disk_ok(cfg.docs_dir, min_free_mb=BACKFILL_MIN_FREE_MB)


def capture(conn, c: HttpClient, cfg: Config, tender_id: str, url: str) -> dict:
    from .pipeline import fetch_and_store_detail
    download = _docs_ok(cfg)
    if not download:
        log.warning("disk under the backfill floor: %s detail only, documents wait", tender_id)
    res = fetch_and_store_detail(conn, c, cfg, tender_id, url, download=download,
                                 recheck_budget=5 if download else 0)
    conn.execute("UPDATE cppp_tenders SET detailed_at=?, detail_error=? WHERE tender_id=?",
                 (now_iso(), None if res.get("ok") else str(res.get("rejected") or res.get("http")),
                  tender_id))
    _fence(conn, tender_id)
    conn.commit()
    if download:
        res["unpacked"] = unpack_stranded(conn, cfg, tender_id)
    return res


def unpack_stranded(conn, cfg: Config, tender_id: str) -> int:
    """Unpack again a captured bundle whose members are still 'lost'.

    The work-item files (drawings, BOQ, bid volumes) have no links of their
    own; they arrive inside the zip. When recording a member fails (a busy
    database: 2026_CMRL_932823_1 lost 11 of its 12 drawings that way on its
    first capture), the member is marked lost while the bundle is captured
    and unchanged, and download_docs never unpacks an unchanged bundle again.
    This is local work, no request: a member that keeps failing costs one
    unzip a run."""
    from pathlib import Path
    from .download_docs import explode_bundle
    if not conn.execute(
            "SELECT 1 FROM documents WHERE tender_id=? AND status='lost' AND download_url IS NULL"
            " LIMIT 1", (tender_id,)).fetchone():
        return 0
    n = 0
    for path, in conn.execute(
            "SELECT stored_path FROM documents WHERE tender_id=? AND status='captured'"
            " AND stored_path IS NOT NULL AND (lower(filename) LIKE '%.zip'"
            " OR lower(filename) LIKE '%.rar')", (tender_id,)).fetchall():
        # Stored relative to the project root, as store_document writes it.
        from .config import PROJECT_ROOT
        p = Path(path) if Path(path).is_absolute() else PROJECT_ROOT / path
        if p.is_file():
            try:
                n += explode_bundle(conn, cfg, tender_id, p, p.parent, progress=lambda *_: None)
                conn.commit()
            except Exception as exc:  # noqa: BLE001 - next run tries again
                conn.rollback()
                log.warning("unpacking %s for %s: %s", p.name, tender_id, exc)
    return n


def _fence(conn, tender_id: str) -> None:
    """No tntenders job may queue this row (see the module docstring)."""
    conn.execute("UPDATE tenders SET detail_url=NULL, sp_token=NULL, source=? WHERE tender_id=?",
                 (SOURCE, tender_id))


def stages(conn, c: HttpClient, cfg: Config, tender_id: str, token: str) -> dict:
    from .stage_summary import _fetch_one, _store_result
    result = _fetch_one(c, cfg, tender_id, token, documents=_docs_ok(cfg))
    counts = _store_result(conn, cfg, result, now=now_iso(), progress=None)
    _fence(conn, tender_id)
    conn.commit()
    return counts


def award(conn, c: HttpClient, cfg: Config, tender_id: str, token: str) -> dict:
    from .enrich_awards import probe_tender
    res = probe_tender(conn, c, cfg, tender_id, token)
    _fence(conn, tender_id)
    conn.commit()
    return res


def run(*, budget_s: float = 1800) -> dict:
    """List, record, then capture what is due, within ``budget_s``: detail
    pages and documents first (they vanish), then stages, then awards."""
    base = load_config()
    cfg = config(base)
    conn = connect(base.db_path)
    ensure(conn)
    c = client(cfg)
    rows = listed(c)
    new = record(conn, rows, now=now_iso())
    started = time.monotonic()
    out = {"listed": len(rows), "new": len(new)}
    # Closed tenders too: a status search a day per organisation.
    out["history"] = [history(conn, c, org) for org in ORGANISATIONS if history_due(conn, org)]
    for name, queue, step in (("detail", due(conn), lambda t, u: capture(conn, c, cfg, t, u).get("ok")),
                              ("stages", stage_due(conn), lambda t, s: stages(conn, c, cfg, t, s) is not None),
                              ("award", award_due(conn), lambda t, s: award(conn, c, cfg, t, s) is not None)):
        done = failed = 0
        for tid, arg in queue:
            if time.monotonic() - started > budget_s:
                break
            try:
                ok = step(tid, arg)
            except Exception as exc:  # noqa: BLE001 - one tender, not the run
                log.warning("%s for %s: %s", name, tid, exc)
                conn.rollback()
                if name == "detail":
                    # Retried: a busy moment here ended the whole run (01:19, 9 Nov).
                    from .series import _retry
                    msg = str(exc)[:200]
                    _retry(conn, lambda: conn.execute(
                        "UPDATE cppp_tenders SET detailed_at=?, detail_error=? WHERE tender_id=?",
                        (now_iso(), msg, tid)))
                ok = False
            done += bool(ok)
            failed += not ok
        out[name] = {"queued": len(queue), "done": done, "failed": failed}
    log.info("cppp: %s", out)
    return out
