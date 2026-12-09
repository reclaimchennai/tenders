"""FastAPI mirror site: search, browse, tender detail, and document download.

Read-only against the SQLite DB (WAL allows concurrent reads while the scraper
writes). Server-rendered with Jinja2 — no client framework, for longevity.
"""

from __future__ import annotations

from datetime import datetime, timezone

import logging
import sqlite3

import json
from pathlib import Path
from urllib.parse import urlencode

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.background import BackgroundTask

from .. import objstore
from ..config import load_config
from ..util import now_iso
from ..db import ThreadLocalReader, init_db
from ..redflags import limited_tender, short_window
from ..shortnames import headline, main_place, pretty_name
from ..stats import gather_stats
from .progress import snapshot as progress_snapshot
from .procurement_org import build as procurement_orgs
from .blog_scams import build as blog_scams
from ..firm_names import display as firm_display
from .procurement import (
    TTL as PROCUREMENT_TTL,
    dashboard as procurement_dashboard,
)
from .dashboard import (
    _fmt_inr as _format_inr_short,
    _inr_exact,
    award_panel,
    dashboard_data,
    live_tenders,
    suspicious_history,
    tender_state,
)
from .cache import DASHBOARD_TTL, OPTIONS_TTL, STATS_TTL, cached
from .cache import persist as _cache_persist
from .dates import closing_line, critical_dates, fmt_date, fmt_datetime, relative_close
from .docview import INLINE_MEDIA, build_preview, preview_kind
from .sharecard import is_fresh, og_meta, og_path, og_token, render_og
from .search import (
    identifier_filter,
    CRITERIA,
    DEFAULT_SORT,
    SORTS,
    SORT_LABELS,
    STATUS_FILTERS,
    STATUS_LABELS,
    build_match,
    distinct_values,
    organisation_options,
    parse_terms,
    raw_json_options,
    search_documents,
    search_tenders_advanced,
)

cfg = load_config()
PROJECT_ROOT = cfg.db_path.parent.parent
log = logging.getLogger("web")
# Which documents the bucket holds. Unbounded on purpose: one boolean per
# document path, and the whole archive is 279k entries — a few MB — against a
# process that already holds a 2.9 GB database open.
_OBJ_PRESENT: dict[str, bool] = {}
HERE = Path(__file__).parent


def _format_filesize(byte_size: int | None, declared_kb: str | None = None) -> str:
    """Human file size from the bytes we actually captured.

    The portal's own ``declared_size`` is an unreliable KB string (and absent for
    zip bundles), so it is only a fallback for documents we never captured."""
    kb = byte_size / 1024 if byte_size else None
    if kb is None and declared_kb:
        try:
            kb = float(declared_kb)
        except ValueError:
            # The portal writes literal "NA" here for documents it never sized;
            # echoing it back as "NA KB" states a size that does not exist.
            return "" if declared_kb.strip().upper() in ("NA", "NIL", "-") \
                else f"{declared_kb} KB"
    if kb is None:
        return ""
    return f"{kb / 1024:.1f} MB" if kb >= 1024 else f"{kb:.0f} KB"


app = FastAPI(title="TN Tenders Mirror")
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
templates = Jinja2Templates(directory=HERE / "templates")
# Cache-bust CSS by its mtime so style changes always reach the browser.
try:
    templates.env.globals["css_v"] = int((HERE / "static" / "style.css").stat().st_mtime)
    # Same treatment for the scripts. orgcharts.js shipped without one and
    # browsers held the previous build indefinitely — the page looked unchanged
    # after a deploy, which reads as "the fix did not work" rather than "you are
    # running last week's file".
    templates.env.globals["js_v"] = max(
        int(f.stat().st_mtime) for f in (HERE / "static").glob("*.js"))
except OSError:
    templates.env.globals["css_v"] = 1
    templates.env.globals["js_v"] = 1
templates.env.filters["firm"] = firm_display
templates.env.filters["inr"] = _format_inr_short
templates.env.filters["filesize"] = _format_filesize
templates.env.filters["inr_exact"] = _inr_exact
# Whole rupees and plain counts, in the same Indian grouping (16,47,629): the
# blog printed "1,647,629" beside the portal's "1,00,227.32".
templates.env.filters["inr_whole"] = lambda n: _inr_exact(round(n or 0)).removesuffix(".00")
templates.env.filters["num_in"] = lambda n: _inr_exact(int(n or 0)).removesuffix(".00")
# Dates are formatted for display only — never parsed back, sorted or compared.
templates.env.filters["day"] = fmt_date
templates.env.filters["daytime"] = fmt_datetime
# Display only. The stored string stays the filter value and the link target —
# a chip that reads "Greater Chennai Corporation Zone 14" must still search for
# the key the database actually holds.
templates.env.filters["pretty"] = pretty_name
# Ticker variant: organisation without the zone/ward tail. Same display-only
# rule — the subdivision is the join key for the planned ward maps, so it is
# dropped from a flap, never from the record.
templates.env.filters["place"] = main_place
templates.env.globals["tender_state"] = tender_state
templates.env.globals["closing_line"] = closing_line
templates.env.globals["relative_close"] = relative_close
# A whole row, not a title: ~5% of tenders are named by a filing reference and
# the only way to label those is from their other columns (see headline).
templates.env.globals["headline"] = headline


@app.middleware("http")
async def _cache_policy(request, call_next):
    """HTML must revalidate so versioned CSS/JS updates always reach the browser."""
    resp = await call_next(request)
    if resp.headers.get("content-type", "").startswith("text/html"):
        resp.headers["Cache-Control"] = "no-cache"
    elif request.url.path.startswith("/static/") and "v" in request.query_params:
        # Only the ?v=-stamped URLs are immutable, and they genuinely are: the
        # stamp is style.css's mtime, so a deploy changes every asset URL. The
        # unstamped ones (pdf.worker.min.js, which pdf.js requests by a fixed
        # path of its own) must keep revalidating or a stale worker outlives its
        # library. Upstream this route only had Cloudflare's 4-hour default.
        resp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return resp

# Ensure schema/migrations (e.g. short_name column) before the read-only handle.
init_db(cfg.db_path)

# Subscriptions, watches and tender alerts. Imported after init_db because the
# router opens its own write connection against the tables it creates.
from .watch_api import _vapid as _push_identity, router as watch_router  # noqa: E402

app.include_router(watch_router)

# The public JSON API and the bulk files (api_v1.py).
from . import api_v1  # noqa: E402

api_v1.install(app, lambda: _reader())

# The MCP server (mcp.py): the same calls as tools, for AI assistants.
from .mcp import router as mcp_router  # noqa: E402

app.include_router(mcp_router)


@app.middleware("http")
async def _open_reads(request, call_next):
    """The API and bulk files are for anyone, including a page on another
    origin: reads carry CORS, and the API says which version answered."""
    resp = await call_next(request)
    path = request.url.path
    if path.startswith(("/api/", "/bulk/", "/llms", "/mcp", "/.well-known/")) or path.endswith(".json"):
        resp.headers["Access-Control-Allow-Origin"] = "*"
        resp.headers["Access-Control-Expose-Headers"] = "Content-Length, Content-Range, ETag"
    if path.startswith("/api/v1"):
        resp.headers.setdefault("Cache-Control", "public, max-age=300")
        resp.headers["X-API-Version"] = "1"
        # RFC 9727 / RFC 8631: where this API is described, from any answer.
        resp.headers.setdefault("Link", f'<{api_v1.CATALOG}>; rel="api-catalog", '
                                        f'<{api_v1.API}/openapi.json>; rel="service-desc", '
                                        '<https://api.reclaim.city/docs/#tenders>; rel="service-doc"')
    return resp
# Drives whether the UI offers to notify at all: a mirror without a VAPID key
# must not show a button that can only ever fail.
templates.env.globals["push_enabled"] = _push_identity is not None
# FastAPI runs these sync endpoints in a threadpool, so every handler needs its
# own reader — see ThreadLocalReader for what sharing one costs in correctness.
_reader = ThreadLocalReader(cfg.db_path)
PAGE_SIZE = int(cfg.web["page_size"])
# The slow whole-corpus values survive a restart (cache.persist explains).
_cache_persist(cfg.db_path.parent / "web_cache", "stats", "options")


def _stats() -> dict:
    """Corpus counts for the header strip.

    Eleven aggregates over the two biggest tables, on a page whose own query is
    now ~1 ms; recomputing them per request made them the page.
    """
    return cached("stats", STATS_TTL, lambda: gather_stats(cfg.db_path))


def _pagination(total: int, page: int, size: int) -> dict:
    pages = max(1, (total + size - 1) // size)
    return {"page": page, "pages": pages, "total": total,
            "has_prev": page > 1, "has_next": page < pages}


def _dash() -> dict:
    return cached("dash", DASHBOARD_TTL, lambda: dashboard_data(_reader()))


@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    """Home = procurement dashboard (summary, charts, live ticker, watchlist)."""
    return templates.TemplateResponse(
        request, "dashboard.html",
        {"stats": _stats(), "dash": _dash(),
         "ticker": cached("ticker", DASHBOARD_TTL, lambda: live_tenders(_reader(), 28))},
    )


@app.get("/api/dashboard")
def api_dashboard():
    return JSONResponse(_dash())


@app.get("/db", response_class=HTMLResponse)
def procurement_db(request: Request):
    """Competition, savings and repeat bidders across the whole archive.

    _reader() is resolved *inside* the lambda so the background refresh gets
    its own connection — see procurement.dashboard for why that matters here.
    """
    return templates.TemplateResponse(
        request, "procurement.html",
        {"stats": _stats(),
         "db": cached("procurement_db", PROCUREMENT_TTL,
                      lambda: procurement_dashboard(_reader())),
         # Cached separately: this half takes ~46s to build against 725k
         # tenders and 1.24M bids, and is handed to the page as JSON so year
         # and department switching happens in the browser rather than as a
         # round trip per click.
         "orgdb": cached("procurement_orgs", PROCUREMENT_TTL,
                         lambda: procurement_orgs(_reader()))},
    )


def _blog_scams() -> dict:
    orgdb = cached("procurement_orgs", PROCUREMENT_TTL,
                   lambda: procurement_orgs(_reader()))
    return cached("blog_scams", PROCUREMENT_TTL,
                  lambda: blog_scams(_reader(), orgdb["collusion"]))


@app.get("/db/blog/1", response_class=HTMLResponse)
def blog_tender_scams(request: Request):
    """Anatomy of a tender scam: one road cut followed through the process,
    then the city. Built from the same cached analysis as /db."""
    from .blogcard import TITLE, DEK, token as card_token
    blog = _blog_scams()
    m = blog.get("metrics", {})
    og = {
        "title": f"{TITLE}: how Chennai's road-cut tenders are decided",
        # What a search result or a share preview shows: the finding, in numbers
        # the page itself computes, not a teaser.
        "description": (
            f"One Metrowater road cut in Ward 181, followed from trench to award. "
            f"{m.get('thresholds', {}).get('value', '')} of the Corporation's contested tenders "
            f"had firms quoting the identical amount, against "
            f"{m.get('thresholds', {}).get('base', '').split(' ')[0]} elsewhere; bids pile up "
            f"at exactly 4.99% and 14.99% below the estimate; "
            f"{m.get('lowrej', {}).get('value', '')} tenders rejected a cheaper bid."),
        "image": "https://tenders.reclaimchennai.city/og/blog/1.png?v=" + card_token(blog),
        "alt": f"{TITLE}. {DEK}",
        "type": "article",
    }
    return templates.TemplateResponse(request, "blog_1.html",
                                      {"blog": blog, "stats": _stats(), "og": og,
                                       # The figures are rebuilt every cache period, so
                                       # the article honestly says when it last changed.
                                       "modified": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                       # ?embed=1: no site header or footer, for an
                                       # iframe in the Ghost blog post.
                                       "embed": request.query_params.get("embed") == "1"})


@app.get("/db/blog/1/patterns.json")
def blog_tender_scams_patterns():
    """The catalogue of schemes with their live figures, as data."""
    b = _blog_scams()
    return JSONResponse({"patterns": b["patterns"], "metrics": b["metrics"]})


@app.get("/history", response_class=HTMLResponse)
def history(request: Request):
    """Archive of closed tenders carrying any suspicion signal."""
    return templates.TemplateResponse(
        request, "history.html",
        {"rows": cached("history", DASHBOARD_TTL,
                        lambda: suspicious_history(_reader(), 150))},
    )


# The Advanced panel's dropdowns are whole-table DISTINCTs — the two raw_json
# ones scan and JSON-parse every tender. They were 137 ms of an unfiltered
# /browse (541 ms each at 10x corpus) to render option lists that change only
# when the scraper finds a department or contract form it has never seen.
def _options() -> dict:
    def build():
        conn = _reader()
        return {
            "orgs": organisation_options(conn),
            "categories": [r[0] for r in conn.execute(
                "SELECT DISTINCT tender_category FROM tenders "
                "WHERE tender_category IS NOT NULL AND tender_category<>'' "
                "ORDER BY tender_category")],
            "tender_types": distinct_values(conn, "tender_type"),
            "product_categories": distinct_values(conn, "product_category"),
            "forms_of_contract": raw_json_options(conn, "form_of_contract"),
            "payment_modes": raw_json_options(conn, "payment_mode"),
        }
    return cached("options", OPTIONS_TTL, build)


@app.on_event("startup")
def _warm_slow_caches() -> None:
    """Fill the search page's slow values off the request path as the server
    starts, so the first visitor after a restart is not the one who waits."""
    import threading

    def warm():
        for f in (_options, _stats):
            try:
                f()
            except Exception:  # noqa: BLE001 - warming is best effort
                log.warning("cache warm-up failed for %s", f.__name__, exc_info=True)
    threading.Thread(target=warm, name="cache-warm", daemon=True).start()


@app.get("/browse", response_class=HTMLResponse)
def browse(request: Request, q: str = "", scope: str = "all",
           org: list[str] = Query(default=[]),
           date_from: str = "", date_to: str = "",
           category: list[str] = Query(default=[]),
           captured: str = "",
           tender_type: list[str] = Query(default=[]),
           product_category: list[str] = Query(default=[]),
           tender_id: str = "", ref_number: str = "", pincode: str = "",
           bidder: str = "",
           value_min: str = "", value_max: str = "",
           form_of_contract: list[str] = Query(default=[]),
           payment_mode: list[str] = Query(default=[]),
           criteria: list[str] = Query(default=[]),
           status: list[str] = Query(default=[]),
           sort: str = "",
           page: int = Query(1, ge=1), partial: int = 0):
    """Search & browse: a keyword search with an expandable Advanced panel.

    The six dropdown filters are repeatable: ``?org=X&org=Y`` means either. A
    single ``?org=X`` — every link this site has ever emitted, and every one
    anybody has bookmarked — is the one-element case and behaves as before.

    ``partial=1`` returns only the tender-card fragment for one page (used by the
    infinite-scroll loader)."""
    # An id or reference number pasted into the keyword box is a lookup, not a
    # phrase: tenders_fts declares tender_id UNINDEXED, so a MATCH can never
    # find it and the page said "0 found" about a tender it holds. Route it to
    # the field that can answer.
    ident = identifier_filter(q)
    match = None if ident else build_match(q)
    offset = (page - 1) * PAGE_SIZE
    # An empty string arrives from a dropdown left on "Any"; carrying it through
    # would put `org=` in every share link and make `advanced_open` true forever.
    def picked(values: list[str]) -> list[str]:
        return [v for v in values if v.strip()]

    filt = dict(org=picked(org), date_from=date_from, date_to=date_to,
                category=picked(category),
                captured=captured, tender_type=picked(tender_type),
                product_category=picked(product_category),
                tender_id=ident[1] if ident and ident[0] == "tender_id" else tender_id,
                ref_number=ident[1] if ident and ident[0] == "ref_number" else ref_number,
                pincode=pincode, bidder=bidder, value_min=value_min,
                value_max=value_max, form_of_contract=picked(form_of_contract),
                payment_mode=picked(payment_mode),
                status=[v for v in picked(status) if v in STATUS_FILTERS])
    criteria = [c for c in criteria if c in CRITERIA]
    # Unrecognised values are dropped rather than 400-ed: these arrive from
    # shared links and bookmarks, and a stale sort key should degrade to the
    # default ordering, not to an error page.
    sort = sort if sort in SORTS or sort == "relevance" else ""
    advanced_open = bool(any(filt.values()) or criteria or scope != "all")
    conn = _reader()
    tenders, total_t = search_tenders_advanced(
        conn, match, limit=PAGE_SIZE, offset=offset, criteria=tuple(criteria),
        # "relevance" is the absence of an explicit order, not a SORTS key —
        # only a keyword search can rank, so it has to fall back on its own.
        sort="" if sort == "relevance" else sort, **filt)

    # One notice split into packages lists as one card with the packages as a
    # table (packages.py); later packages on the same page fold into it.
    from ..packages import attach as attach_packages
    attach_packages(conn, tenders)

    if partial:
        return templates.TemplateResponse(
            request, "_tender_cards.html", {"tenders": tenders})

    pag_t = _pagination(total_t, page, PAGE_SIZE)
    # doseq: the list-valued filters expand to repeated params, which is what
    # every link on the page (pager, infinite scroll, share) has to round-trip.
    qs = urlencode([("q", q), ("scope", scope), *filt.items(),
                    *[("criteria", c) for c in criteria],
                    *([("sort", sort)] if sort else [])], doseq=True)
    docs = None
    pag_d = None
    docs_src = None
    if scope == "docs" and match:
        docs, total_d = search_documents(conn, match, PAGE_SIZE, offset,
                                         parse_terms(q))
        pag_d = _pagination(total_d, page, PAGE_SIZE)
    elif scope == "all" and match:
        # Fetched after the page: see _doc_results.html.
        docs_src = f"/browse/docs?{qs}&page={page}"
    ctx = {"q": q, "scope": scope, "match": match,
           "criteria_defs": CRITERIA, "criteria": set(criteria),
           "advanced_open": advanced_open,
           # Drives autofocus: a page that already carries an answer must not
           # steal focus back to the question.
           "searched": bool(q or advanced_open),
           "tenders": tenders, "docs": docs, "pag_t": pag_t, "pag_d": pag_d,
           "docs_src": docs_src,
           "qs": qs, "page_size": PAGE_SIZE, "total_t": total_t,
           # The effective sort, so the button can name the order on screen
           # rather than showing a default the results are not actually in.
           "sort": sort or ("relevance" if match else DEFAULT_SORT),
           "sort_labels": SORT_LABELS, "status_labels": STATUS_LABELS,
           "can_rank": bool(match),
           "stats": _stats()}
    ctx.update(_options())
    ctx.update(filt)
    return templates.TemplateResponse(request, "browse.html", ctx)


@app.get("/browse/docs", response_class=HTMLResponse)
def browse_docs(request: Request, q: str = "", page: int = Query(1, ge=1)):
    """The "Inside documents" section of a keyword search, on its own."""
    match = None if identifier_filter(q) else build_match(q)
    params = [(k, v) for k, v in request.query_params.multi_items() if k != "page"]
    qs = urlencode([(k, v) for k, v in params if k != "scope"] + [("scope", "all")])
    docs, pag_d = [], None
    if match:
        docs, total_d = search_documents(_reader(), match, PAGE_SIZE,
                                         (page - 1) * PAGE_SIZE, parse_terms(q))
        pag_d = _pagination(total_d, page, PAGE_SIZE)
    return templates.TemplateResponse(
        request, "_doc_results.html",
        {"docs": docs, "pag_d": pag_d, "qs": qs, "scope": "all"})


@app.get("/search")
def search_redirect(request: Request):
    """Back-compat: old /search links now live under /browse."""
    qs = request.url.query
    return RedirectResponse("/browse" + (f"?{qs}" if qs else ""), status_code=307)


def _bids(conn, tender_id: str) -> list[dict]:
    """Every firm that bid, best rank first.

    Ordered by rank with the unranked last: a bid thrown out at the technical
    stage never gets one, and it still belongs on the page — how many firms
    were excluded before the money was compared is the question a reader is
    usually asking.
    """
    rows = conn.execute(
        "SELECT * FROM tender_bids WHERE tender_id=? ORDER BY"
        " (rank IS NULL), CAST(replace(upper(rank),'L','') AS INTEGER),"
        " bid_number", (tender_id,)).fetchall()
    return [dict(r) for r in rows]


def _stages(tender: dict) -> list[dict]:
    """The evaluation record, in the order it happened.

    Rendered from the stored summary rather than columns because these are the
    department's own free-text fields — committee names, the reason a bid was
    refused — and the next department will phrase them differently.
    """
    import json as _json

    raw = tender.get("stage_summary_json")
    if not raw:
        return []
    try:
        data = _json.loads(raw)
    except (TypeError, ValueError):
        return []
    order = [("bid_opening", "Bid opening"),
             ("technical_evaluation", "Technical evaluation"),
             ("finance_evaluation", "Financial evaluation"),
             ("aoc", "Award of contract")]
    out = []
    for key, label in order:
        fields = (data.get("stages") or {}).get(key)
        if fields:
            out.append({"key": key, "label": label,
                        "fields": [(k, v) for k, v in fields.items() if v]})
    return out


def _corrigenda(tender: dict) -> list[dict]:
    """The tender's amendment history, newest last, as the portal listed it.

    Only entries carrying a type are kept: the ``title`` is the department's own
    free text and is often uninformative on its own ("Corrigendum 9"), while the
    type is the portal's own classification and is what makes the row mean
    something.
    """
    try:
        entries = json.loads(tender.get("corrigenda_json") or "[]")
    except json.JSONDecodeError:
        return []
    if not isinstance(entries, list):
        return []
    return [{"title": (e.get("title") or "").strip(),
             "type": (e.get("type") or "").strip()}
            for e in entries if isinstance(e, dict) and (e.get("type") or e.get("title"))]


# A corrigendum type mapped to the document it plausibly amends. Only entries
# where the portal's own naming makes the link unambiguous.
_CORRIGENDUM_DOC_HINTS = {
    "boq": ("boq",),
    "pre bid": ("prebid", "pre_bid", "pre-bid"),
    "prebid": ("prebid", "pre_bid", "pre-bid"),
}


def _statutory(conn, tender: dict, bids: list[dict], corr_history: dict | None) -> list[dict]:
    """Findings against the Act and Rules (statutory.py), each with links to
    the provisions on /law and how common the same finding is."""
    from .. import law, statutory
    out = []
    for f in statutory.checks(tender, tender.get("raw") or {}, bids=bids,
                              corr_history=corr_history):
        f["links"] = [(label, law.url(doc, num)) for doc, num, label in f["cites"]]
        f["base"] = statutory.baseline(conn, f["id"], tender.get("organisation_chain"))
        f["org_short"] = (tender.get("organisation_chain") or "").split("||")[0]
        out.append(f)
    return out


def _corr_history(conn, tender_id: str) -> dict | None:
    """The full corrigendum history (corrigenda.py), with how far each one
    moved the bid deadline. The detail page's own list shows at most the
    latest of each type, so this is the only place thirteen extensions show
    up as thirteen."""
    from datetime import datetime as _dt

    from ..corrigenda import history
    rows = history(conn, tender_id)
    if not rows:
        return None

    def when(raw):
        try:
            return _dt.strptime(raw, "%d-%b-%Y %I:%M %p")
        except (TypeError, ValueError):
            return None
    END, OPEN = "Bid Submission End Date", "Bid Opening Date"
    entries = sorted((r for r in rows if r["num"] > 0),
                     key=lambda r: r["published_at"] or "")
    first = next((r for r in rows if r["num"] == 0), None)
    moved = [r for r in entries if END in r["changes"]]
    out = {"entries": entries, "original_end": first["dates"].get(END) if first else None,
           "moves": len(moved), "days": None}
    if first and entries:
        a = when(first["dates"].get(END))
        b = when(next((r["dates"][END] for r in reversed(entries) if r["dates"].get(END)), None))
        if a and b:
            out["days"] = (b - a).days
            out["latest_end"] = b
    # The corrigendum's own file, where we captured it (corrigenda.py stores
    # one document per corrigendum, while the tender is open).
    from ..corrigenda import doc_section
    held = {r[0]: r[1] for r in conn.execute(
        "SELECT section, id FROM documents INDEXED BY idx_docs_tender"
        " WHERE tender_id=? AND section LIKE 'Corrigendum: %'"
        " AND status='captured'", (tender_id,))}
    for r in entries:
        r["end"], r["open"] = r["dates"].get(END), r["dates"].get(OPEN)
        r["end_moved"] = END in r["changes"]
        r["doc_id"] = held.get(doc_section(r["kind"], r["num"]))

    # What happened after a deadline had passed, in the order the portal
    # published it. Closed tenders do get reopened: 2026_MTC_671364_1 closed on
    # 13 Oct, was cancelled on 14 Oct, the cancellation was revoked on 15 Oct
    # and the deadline moved to 3 Nov the same day.
    events = []
    end = when(first["dates"].get(END)) if first else None
    for r in entries:
        pub = when(r["published_raw"])
        kind = str(r["kind"]).lower()
        if "revoc" in kind:
            events.append({"what": "revoked", "at": r["published_raw"], "c": r})
        elif "cancel" in kind:
            events.append({"what": "cancelled", "at": r["published_raw"], "c": r})
        new_end = when(r["dates"].get(END))
        if new_end:
            if pub and end and pub > end and new_end > pub:
                events.append({"what": "reopened", "at": r["published_raw"], "c": r,
                               "closed": end.strftime("%d-%b-%Y %I:%M %p"),
                               "until": r["dates"].get(END)})
            end = new_end
    out["events"] = events
    out["reopened"] = any(e["what"] == "reopened" for e in events)
    return out


def _link_corrigenda(corrigenda: list[dict], docs: list[dict]) -> None:
    """Attach ``doc_id`` to each corrigendum whose document we can identify.

    The portal does not say which document a corrigendum produced — the
    amendment list carries a title and a type and nothing else. Across the
    whole archive there is no corrigendum document *section* at all, and 132
    filenames out of more than 650,000 contain "corrig". So most amendments
    genuinely have no document to point at, and the honest result is a card
    that simply is not a link.

    Two signals are trusted, both of them the department's own naming rather
    than our inference:

      * a filename that says "corrigendum", matched in order so the first
        amendment takes the first such document;
      * a type the portal also uses as a filename convention — a BOQ
        corrigendum against BOQ_*.xls, a pre-bid one against the pre-bid
        papers.

    Anything less certain is left unlinked. A card that scrolls the reader to
    the wrong document is worse than one that does not move: this archive is
    read by people who quote it.
    """
    named = [d for d in docs if "corrig" in (d.get("filename") or "").lower()]
    used: set[int] = set()
    for entry in corrigenda:
        entry["doc_id"] = None
        # 1. An explicitly named corrigendum document, in order.
        for doc in named:
            if doc["id"] not in used:
                entry["doc_id"] = doc["id"]
                used.add(doc["id"])
                break
        if entry["doc_id"] is not None:
            continue
        # 2. The type — or the title — as a filename convention. The type is
        # the portal's own dropdown and is often just "Other" while the
        # department's free-text title says exactly what was amended ("Pre Bid
        # Queries Corrigendum"), so both are consulted.
        kind = f"{entry.get('type') or ''} {entry.get('title') or ''}".strip().lower()
        needles = next((v for k, v in _CORRIGENDUM_DOC_HINTS.items() if k in kind), ())
        for doc in docs:
            name = (doc.get("filename") or "").lower()
            if doc["id"] not in used and any(n in name for n in needles):
                entry["doc_id"] = doc["id"]
                used.add(doc["id"])
                break


def _estimate_doc(tender: dict, docs: list[dict]) -> dict | None:
    """The document a derived value was read from, for the reader to check.

    ``value_estimated_source`` is stored as ``"<method>:<filename>"`` by
    value_estimate.py. The filename is resolved against this tender's own
    documents rather than trusted as a path: the estimate may predate a
    re-capture that renamed or replaced the file, and a link to a document
    that is no longer here would be worse than no link — this archive's whole
    claim is that a reader can check the paperwork for themselves.
    """
    source = tender.get("value_estimated_source") or ""
    if ":" not in source:
        return None
    filename = source.split(":", 1)[1]
    return next((d for d in docs
                 if d.get("filename") == filename and d.get("status") == "captured"),
                None)




@app.get("/tender/{tender_id}", response_class=HTMLResponse)
def tender_detail(request: Request, tender_id: str):
    # /tender/<id>.json is the same tender as the API gives it: the page's own
    # address plus a suffix, which is the first thing an agent tries.
    if tender_id.endswith(".json"):
        return JSONResponse(api_v1.tender_full(tender_id[:-5]))
    conn = _reader()
    row = conn.execute("SELECT * FROM tenders WHERE tender_id=?", (tender_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Tender not found")
    tender = dict(row)
    try:
        tender["raw"] = json.loads(tender.get("raw_json") or "{}")
    except json.JSONDecodeError:
        tender["raw"] = {}
    docs = [dict(d) for d in conn.execute(
        "SELECT * FROM documents WHERE tender_id=? ORDER BY section, filename",
        (tender_id,))]
    # One query for the whole tender rather than db.document_versions per row:
    # superseded copies are rare, and a page with 17 documents should not cost 17
    # round trips to discover that 16 of them have never changed.
    versions: dict[int, list[dict]] = {}
    for v in conn.execute(
            "SELECT * FROM document_versions WHERE tender_id=?"
            " ORDER BY superseded_at DESC, id DESC", (tender_id,)):
        versions.setdefault(v["document_id"], []).append(dict(v))
    for d in docs:
        d["kind"] = preview_kind(d["filename"])
        d["versions"] = versions.get(d["id"], [])
    flag_hours = short_window(tender.get("published_date"), tender.get("closing_date"),
                              tender.get("raw"))
    # Computed live for the same reason flag_hours is: a tender re-typed on the
    # portal should stop or start carrying the mark on its next page load, not
    # wait for a backfill.
    limited_kind = limited_tender(tender.get("tender_type"))
    corrigenda = _corrigenda(tender)
    _link_corrigenda(corrigenda, docs)
    corr_history = _corr_history(conn, tender_id)
    bids = _bids(conn, tender_id)
    statutory_findings = _statutory(conn, tender, bids, corr_history)
    from ..series import series_for
    series_id = series_for(conn, tender_id)
    from ..packages import group_for, summary as pkg_summary
    pkg_members = group_for(conn, tender_id)
    portal = _portal(conn, tender)
    award = award_panel(tender, docs)
    if portal["aoc"] and award:
        award["portal_url"] = portal["aoc"]
    return templates.TemplateResponse(
        request, "tender.html",
        {"t": tender, "docs": docs, "flag_hours": flag_hours,
         "limited_kind": limited_kind,
         # A derived value is only publishable with the document it was read
         # from — see the "derived" block in tender.html. None when the source
         # document has since been removed, and the block then states the
         # method without linking evidence it can no longer show.
         "estimate_doc": _estimate_doc(tender, docs),
         "corrigenda": corrigenda, "corr_history": corr_history,
         "award": award, "portal": portal, "cmrl": _cmrl_site(conn, tender_id),
         "place": _place(conn, tender_id),
         "bids": bids, "stages": _stages(tender),
         "statutory": statutory_findings, "series_id": series_id,
         # The other tenders of the same notice (packages.py), as one table.
         "pkg": pkg_summary(pkg_members) if pkg_members else None,
         # Computed here and not in the template: it reads raw_json, which this
         # handler has already parsed, and no list page may ever import it.
         "crit_dates": critical_dates(tender),
         "og": og_meta(tender, flag_hours, len(docs))},
    )


def _place(conn, tender_id: str) -> dict | None:
    from .mapthumb import place
    try:
        return place(conn, tender_id)
    except Exception:  # noqa: BLE001 - a map fault must not take the tender page down
        log.exception("map placement for %s", tender_id)
        return None


CPPP = "https://eprocure.gov.in"
TN_STATUS_SEARCH = "https://tntenders.gov.in/#/TenderStatus"


def _portal(conn, tender: dict) -> dict:
    """Which portal published the tender, and its links there. Chennai Metro
    Rail's tenders come from the central portal (cppp.py), whose links are
    kept in cppp_tenders, never in tenders.detail_url: that column queues
    tntenders jobs."""
    if tender.get("source") == "cppp":
        row = None
        try:
            row = conn.execute("SELECT detail_url, sp_token FROM cppp_tenders WHERE tender_id=?",
                               (tender["tender_id"],)).fetchone()
        except sqlite3.OperationalError:
            pass
        from urllib.parse import quote
        sp = row["sp_token"] if row else None
        return {"name": "eprocure.gov.in", "url": row["detail_url"] if row else None,
                "aoc": (f"{CPPP}/eprocure/app?component=%24DirectLink_1&page=ResultOfTenders"
                        f"&service=direct&sp={quote(sp, safe='')}") if sp else None}
    # Since its 2026-12-06 rebuild the state portal has no public address for
    # one tender (its deep link answers "Unauthorized access"), and every old
    # /nicgep/app link now says the session has expired. The reader is sent to
    # its Tender Status search, told which ID to enter.
    return {"name": "tntenders.gov.in", "url": TN_STATUS_SEARCH, "aoc": None,
            "search_id": tender.get("tender_id")}


def _cmrl_site(conn, tender_id: str) -> dict | None:
    """What chennaimetrorail.org published for this tender (cmrl.py)."""
    try:
        nits = [dict(r) for r in conn.execute(
            "SELECT * FROM cmrl_nit WHERE tender_id=? ORDER BY published_date DESC", (tender_id,))]
        awards = [dict(r) for r in conn.execute(
            "SELECT * FROM cmrl_awards WHERE tender_id=? ORDER BY awarded_date", (tender_id,))]
    except sqlite3.OperationalError:
        return None
    for n in nits:
        n["docs"] = [dict(d) for d in conn.execute(
            "SELECT * FROM cmrl_nit_docs WHERE post_id=? ORDER BY seq", (n["post_id"],))]
    return {"nits": nits, "awards": awards} if nits or awards else None


@app.get("/cmrl/doc/{post_id}/{seq}")
def cmrl_doc(post_id: int, seq: int):
    """The archive's copy of a PDF from chennaimetrorail.org."""
    row = _reader().execute(
        "SELECT stored_path FROM cmrl_nit_docs WHERE post_id=? AND seq=?", (post_id, seq)).fetchone()
    if not row or not row["stored_path"] or not Path(row["stored_path"]).is_file():
        raise HTTPException(404, "Not held")
    path = Path(row["stored_path"])
    return FileResponse(path, filename=path.name,
                        media_type="application/pdf" if path.suffix.lower() == ".pdf" else None)


def _doc_row(document_id: int):
    row = _reader().execute(
        "SELECT id, tender_id, filename, stored_path, status, content_type,"
        " discarded_at FROM documents WHERE id=?", (document_id,)).fetchone()
    if not row:
        raise HTTPException(404, "Document not found")
    return row


@app.get("/doc/{document_id}")
def download_doc(request: Request, document_id: int, inline: int = 0,
                 version: int = 0):
    """The captured file, or with ``version`` a superseded copy of it.

    Serving old versions is the point of keeping them: an archive that can only
    hand over the newest specification cannot show that the specification
    changed.
    """
    row = _doc_row(document_id)
    if version:
        old = _reader().execute(
            "SELECT filename, stored_path, content_type FROM document_versions"
            " WHERE id=? AND document_id=?", (version, document_id)).fetchone()
        if not old or not old["stored_path"]:
            raise HTTPException(404, "Version not found")
        row = old
    elif row["discarded_at"]:
        # Deliberately released, not lost — see retention.py. Award and stage
        # documents stay on the portal for over a decade, so this archive keeps
        # what they *say* (text, parsed winner, value, bidders) and lets the
        # source keep the file. 410 rather than 404: the document is real, we
        # simply no longer hold it, and the message has to say where it went or
        # the reader is left thinking the archive lost it.
        raise HTTPException(
            410, "This archive no longer stores this file. Its contents were "
                 "extracted and are kept permanently on the tender page; the "
                 "document itself remains available from tntenders.gov.in, "
                 "which publishes award and stage documents for years.")
    elif row["status"] != "captured" or not row["stored_path"]:
        raise HTTPException(410, "Document was deleted by the source before it could be captured")
    path = PROJECT_ROOT / row["stored_path"]
    ext = Path(row["filename"]).suffix.lower()
    media = (row["content_type"] if not inline else None) or INLINE_MEDIA.get(ext) \
        or row["content_type"] or "application/octet-stream"
    disposition = "inline" if inline else "attachment"
    if path.exists():
        return FileResponse(path, filename=row["filename"], media_type=media,
                            content_disposition_type=disposition)
    # Local first, object store second. The archive outgrew its disk, so
    # documents are migrating to R2 and the local copy of any one of them may
    # already be gone. Falling through rather than 410-ing is what lets the
    # migration proceed a file at a time with no window in which a document is
    # unreachable.
    # Range is forwarded, not dropped. FileResponse handles ranges natively, so
    # migrating a document to the bucket silently lost that — and PDF.js asks
    # for ranges: without them it must pull an entire file before drawing page
    # one, which on the 39 MB drawing sets in this archive is the difference
    # between a preview and a timeout. R2 serves ranges, so this is only a
    # matter of passing the header along and relaying what comes back.
    rng = request.headers.get("range")
    remote = objstore.open_stream(row["stored_path"], range_header=rng)
    if remote is None:
        raise HTTPException(410, "File missing on disk")
    # Streamed, not buffered: the largest captured document is 39 MB and the
    # web process is already the memory-sensitive one on this box.
    headers = {"Content-Disposition":
               f'{disposition}; filename="{row["filename"]}"',
               # Advertised even on a full response, or a client has no reason
               # to try a range next time.
               "Accept-Ranges": "bytes"}
    for h in ("Content-Length", "Content-Range"):
        if remote.headers.get(h):
            headers[h] = remote.headers[h]
    return StreamingResponse(
        _stream(remote), media_type=media, headers=headers,
        status_code=206 if remote.status_code == 206 else 200,
        background=BackgroundTask(remote.close))


def _stream(response, chunk: int = 65536):
    """Yield an upstream response body, closing it when the client goes away."""
    try:
        yield from response.iter_content(chunk_size=chunk)
    finally:
        response.close()


@app.get("/view/{document_id}", response_class=HTMLResponse)
def view_doc(request: Request, document_id: int, partial: int = 0, version: int = 0):
    """In-app document viewer.

    ``partial=1`` returns just the preview body, which the in-page modal fetches;
    the full page is the no-JavaScript fallback and renders the same fragment.

    ``version`` previews a superseded copy. /doc has accepted it since versions
    were introduced but /view did not, so a reader could download the file that
    was replaced and the one that replaced it but could not *look* at either
    without leaving the site — on the one feature whose entire purpose is
    letting them compare the two.
    """
    row = _doc_row(document_id)
    stored = row["stored_path"]
    if version:
        v = _reader().execute(
            "SELECT filename, stored_path FROM document_versions"
            " WHERE id=? AND document_id=?", (version, document_id)).fetchone()
        if v is None:
            raise HTTPException(404, "no such version of this document")
        stored = v["stored_path"]
        row = dict(row) | {"stored_path": stored, "filename": v["filename"]}
    path = PROJECT_ROOT / stored if stored else None
    kind = preview_kind(row["filename"])
    blank = {"kind": kind, "sheets": [], "text": "", "error": "", "members": []}
    local = path is not None and path.exists()
    captured = row["status"] == "captured" and (local or _in_objstore(stored))
    if not captured:
        view = blank
    elif local:
        view = build_preview(path, row["filename"])
    else:
        # The local copy has been migrated away. A PDF or an image needs no
        # server-side parsing at all — the browser fetches it from /doc, which
        # falls back to the object store — so only the kinds this process must
        # actually read are pulled back, and those are the small ones: a BoQ is
        # a few hundred KB against a 39 MB drawing set.
        view = _preview_from_objstore(stored, row["filename"]) if kind in (
            "sheet", "text", "bundle") else blank
    ctx = {"doc": dict(row), "view": view, "captured": captured,
           "version": version or None}
    return templates.TemplateResponse(
        request, "_docview.html" if partial else "viewer.html", ctx)


def _in_objstore(stored_path: str | None) -> bool:
    """Whether the object store holds this document.

    Cached per path for the process lifetime: /view and /doc ask about the same
    document within milliseconds of each other, and a document does not stop
    existing in the bucket.
    """
    if not stored_path or not objstore.configured():
        return False
    hit = _OBJ_PRESENT.get(stored_path)
    if hit is None:
        hit = objstore.head(stored_path) is not None
        _OBJ_PRESENT[stored_path] = hit
    return hit


def _preview_from_objstore(stored_path: str, filename: str) -> dict:
    """Build a preview for a document that now lives only in the bucket.

    Written to a temporary file rather than handed round as bytes because every
    reader in docview takes a path, and they are the tested code. The file is
    small by construction — see the caller — and is removed immediately, which
    matters on the filesystem that ran out of space and caused this migration.
    """
    import tempfile

    blank = {"kind": preview_kind(filename), "sheets": [], "text": "",
             "error": "", "members": []}
    resp = objstore.open_stream(stored_path)
    if resp is None:
        return blank
    try:
        suffix = Path(filename).suffix
        with tempfile.NamedTemporaryFile(suffix=suffix) as tmp:
            for chunk in resp.iter_content(chunk_size=65536):
                tmp.write(chunk)
            tmp.flush()
            return build_preview(Path(tmp.name), filename)
    except OSError as exc:
        log.warning("preview from object store failed for %s: %s", stored_path, exc)
        return blank
    finally:
        resp.close()


@app.get("/sw.js", include_in_schema=False)
def service_worker():
    """Serve the service worker from root so its scope covers the whole site."""
    sw = (HERE / "static" / "sw.js").read_text()
    return PlainTextResponse(sw, media_type="application/javascript",
                             headers={"Service-Worker-Allowed": "/",
                                      # Every visit checks for a new worker.
                                      "Cache-Control": "no-cache"})


@app.get("/db/map", response_class=HTMLResponse)
def tender_map(request: Request):
    """Tenders across the Chennai Metropolitan Area (geo.py, web/mapdata.py)."""
    # The outline file is versioned by its own mtime: js_v follows the
    # scripts only, and a rebuilt outline must not hide behind a cached copy.
    try:
        geo_v = int((HERE / "static" / "geo" / "cma_units.json").stat().st_mtime)
    except OSError:
        geo_v = 1
    return templates.TemplateResponse(request, "map.html", {"geo_v": geo_v})


def _map_args(year_from, year_to, org, cat, firm=""):
    return (year_from or None, year_to or None, org or None, cat or None, firm.strip() or None)


@app.get("/api/map/meta")
def api_map_meta():
    from .mapdata import meta
    return JSONResponse(cached("map-meta", 600.0, lambda: meta(_reader())))


@app.get("/api/map/units")
def api_map_units(year_from: int = 0, year_to: int = 0, org: str = "", cat: str = "",
                  firm: str = ""):
    from .mapdata import units
    a = _map_args(year_from, year_to, org, cat, firm)
    return JSONResponse(cached(("map-units",) + a, 600.0, lambda: units(_reader(), *a)))


@app.get("/api/map/roads")
def api_map_roads(year_from: int = 0, year_to: int = 0, org: str = "", cat: str = "",
                  firm: str = ""):
    from .mapdata import roads
    a = _map_args(year_from, year_to, org, cat, firm)
    return JSONResponse(cached(("map-roads",) + a, 600.0, lambda: roads(_reader(), *a)))


@app.get("/api/map/buildings")
def api_map_buildings(year_from: int = 0, year_to: int = 0, org: str = "", cat: str = "",
                      firm: str = ""):
    from .mapdata import buildings
    a = _map_args(year_from, year_to, org, cat, firm)
    return JSONResponse(cached(("map-buildings",) + a, 600.0, lambda: buildings(_reader(), *a)))


@app.get("/api/map/list")
def api_map_list(unit: str = "", road: int | None = None, zone: str = "", pin: str = "",
                 poi: int | None = None,
                 year_from: int = 0, year_to: int = 0, org: str = "", cat: str = "",
                 firm: str = "", offset: int = Query(0, ge=0)):
    from .mapdata import tenders
    a = _map_args(year_from, year_to, org, cat, firm)
    return JSONResponse(tenders(_reader(), unit=unit or None, road=road, zone=zone or None,
                                pin=pin or None, poi=poi, year_from=a[0], year_to=a[1], org=a[2],
                                cat=a[3], firm=a[4], offset=offset))


@app.get("/api/series")
def api_series():
    """Recurring purchases for the /db selector (series.py)."""
    from ..series import options
    return JSONResponse(cached("series-options", 3600.0, lambda: options(_reader(), 2000)))


@app.get("/api/series/{series_id}")
def api_series_one(series_id: str):
    from ..series import payload
    d = cached(("series", series_id), 600.0, lambda: payload(_reader(), series_id))
    if d is None:
        raise HTTPException(404, "No such series")
    return JSONResponse(d)


@app.get("/law", response_class=HTMLResponse)
def law_page(request: Request):
    """The Act and Rules, section by section, and the checks run against them."""
    from .. import law, statutory
    conn = _reader()
    checks = [dict(c, href=law.url(c["doc"], c["num"]),
                   base=(statutory.baseline(conn, c["id"], None) or {}).get("all"))
              for c in statutory.CATALOGUE]
    return templates.TemplateResponse(request, "law.html", {
        "law": law.load(), "docs": law.by_doc(), "checks": checks,
        "since": "20 January 2023"})


@app.get("/credits", response_class=HTMLResponse)
def credits(request: Request):
    """Artwork attributions — kept off the footer so it stays a single line."""
    return templates.TemplateResponse(request, "credits.html", {})


@app.get("/bookmarks", response_class=HTMLResponse)
def bookmarks(request: Request):
    """Saved tenders — rendered client-side from localStorage."""
    return templates.TemplateResponse(request, "bookmarks.html", {})


@app.get("/watches")
def watches_redirect():
    """Saved searches live on /bookmarks, which is the header's one Saved entry.

    They were briefly a page of their own. They should not be: a saved search
    and a saved tender are both "things I kept", people look for them in the
    same place, and a second list behind a second icon is a list nobody finds.
    Kept as a redirect because notifications sent before the move point here.
    """
    return RedirectResponse("/bookmarks#searches", status_code=307)


def _doc_count(tender_id: str) -> int:
    return _reader().execute("SELECT count(*) FROM documents WHERE tender_id=?",
                         (tender_id,)).fetchone()[0]


@app.get("/robots.txt", include_in_schema=False)
def robots_txt():
    """Crawlers are welcome everywhere public; the sitemap names the pages
    worth indexing first."""
    from fastapi.responses import PlainTextResponse
    return PlainTextResponse("User-agent: *\nAllow: /\n\n"
                             "# Machine-readable: /llms.txt, /api/v1 (JSON), /api/v1/bulk (whole archive)\n"
                             "Sitemap: https://tenders.reclaimchennai.city/sitemap.xml\n")


@app.get("/llms.txt", include_in_schema=False)
def llms_txt():
    """For language-model agents (llmstxt.org): what the site is and how to
    read it as data rather than by scraping pages."""
    return PlainTextResponse(LLMS_TXT, media_type="text/markdown; charset=utf-8")


LLMS_TXT = """# Tamil Nadu tenders archive (tenders.reclaimchennai.city)

> Independent public-interest archive of every Tamil Nadu government e-procurement tender on
> tntenders.gov.in since 2010 (plus Chennai Metro Rail from eprocure.gov.in): 756,000+ tenders,
> their documents (captured before the portal deletes them at close), the documents' extracted
> text, bids, bidders, awards and amendments. Read-only, no key, CORS open.

MCP server (same data as tools, for AI assistants): https://api.reclaim.city/tenders/mcp
(Streamable HTTP, stateless, no key; tools search_tenders, get_tender, search_documents,
get_document_text, list_organisations, bulk_data). Server card: https://api.reclaim.city/tenders/mcp/server-card
Every reclaim.city API: https://api.reclaim.city/llms.txt and https://api.reclaim.city/.well-known/api-catalog

Prefer the MCP server, the JSON API or the bulk files to scraping HTML. Every tender page has a JSON twin:
append `.json` (https://tenders.reclaimchennai.city/tender/2026_CoC_729410_1.json).

## API (JSON)

- [API index](https://api.reclaim.city/tenders/v1): endpoints and limits
- [OpenAPI spec](https://api.reclaim.city/tenders/v1/openapi.json) / [interactive](https://api.reclaim.city/tenders/v1/docs)
- [Search tenders](https://api.reclaim.city/tenders/v1/tenders?q=storm+water+drain&status=live): q, org, status (live, upcoming, closed, awarded, cancelled, undated), published_from/to, value_min/max, category, pincode, bidder, sort, limit (<=100), offset (<=10000); follow `next`
- [One tender in full](https://api.reclaim.city/tenders/v1/tenders/2026_CoC_729410_1): details, award, bids, corrigenda, documents with download links, tenders of the same notice, place, every field the portal published (`portal_fields`)
- [Search inside documents](https://api.reclaim.city/tenders/v1/search/documents?q=bitumen): full text with excerpts
- Document text: https://api.reclaim.city/tenders/v1/documents/{document_id}/text (plain text; `?format=json` for metadata)
- [Organisations](https://api.reclaim.city/tenders/v1/organisations): departments with tender counts

## Bulk data (the whole archive)

- [Manifest](https://api.reclaim.city/tenders/v1/bulk): every file with rows, bytes, sha256, columns
- Parquet for every table (tenders, documents, bids, corrigenda, item_rates, places, redflags, series, document_text, ...); CSV.gz for tenders, documents and bids
- `document_urls.aria2.txt.gz`: every captured document; `aria2c -i` it to mirror the files as <tender_id>/<filename>
- Range requests work everywhere, so downloads resume

## Facts to keep straight

- Values are rupees as the tender states them (`value_inr`); many tenders state none. `value_estimate` is derived by this archive, labelled as such.
- `status` is computed in IST from the dates, except awarded and cancelled, which come from documents.
- A document with status `lost` was deleted by the portal before capture; `released` means the archive kept its text but not the file.
- Red flags are mechanical patterns, not findings.

## Docs

- [API guide](https://api.reclaim.city/docs/#tenders)
- [Source code](https://github.com/reclaimchennai/tenders)
"""


@app.get("/sitemap.xml", include_in_schema=False)
def sitemap_xml():
    """The analysis pages. Individual tenders are reached from them and from
    search; 700,000 tender URLs in one sitemap would bury these."""
    from fastapi.responses import Response
    today = datetime.now(timezone.utc).date().isoformat()
    urls = [("/", "daily", "0.8"), ("/db", "daily", "1.0"), ("/db/blog/1", "weekly", "1.0"),
            ("/browse", "daily", "0.6")]
    body = "".join(f"<url><loc>https://tenders.reclaimchennai.city{u}</loc><lastmod>{today}</lastmod>"
                   f"<changefreq>{c}</changefreq><priority>{pr}</priority></url>" for u, c, pr in urls)
    return Response('<?xml version="1.0" encoding="UTF-8"?>'
                    '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + body + "</urlset>",
                    media_type="application/xml")


@app.get("/og/blog/1.png", include_in_schema=False)
def og_blog_1():
    """Share card for /db/blog/1, redrawn whenever its headline numbers change."""
    from .blogcard import is_fresh as blog_fresh, render as blog_render
    blog = _blog_scams()
    out = og_path(cfg, "blog-1")
    if not blog_fresh(out, blog):
        blog_render(blog, out)
    return FileResponse(out, media_type="image/png",
                        headers={"Cache-Control": "public, max-age=86400"})


@app.get("/og/{tender_id}.png", include_in_schema=False)
def og_image(tender_id: str):
    """Per-tender Open Graph share card (generated on demand, cached on disk).

    The cached PNG carries the token it was drawn from, so a corrigendum or a
    bumped render version regenerates it without anyone emptying the cache."""
    row = _reader().execute("SELECT * FROM tenders WHERE tender_id=?", (tender_id,)).fetchone()
    if not row:
        return FileResponse(HERE / "static" / "og.png", media_type="image/png")
    tender = dict(row)
    flag_hours = short_window(tender.get("published_date"), tender.get("closing_date"),
                              json.loads(tender.get("raw_json") or "{}"))
    out = og_path(cfg, tender_id)
    token = og_token(tender, flag_hours)
    if not is_fresh(out, token):
        render_og(tender, out, flag_hours, _doc_count(tender_id))
    return FileResponse(out, media_type="image/png",
                        headers={"Cache-Control": "public, max-age=86400"})


@app.get("/healthz")
def healthz():
    """Liveness probe: proves the app and the database are answering.

    Deliberately not _stats() any more. On 2026-08-31 gather_stats() took over
    a minute under backfill write load — a missing index made two of its
    counts full-table scans of 489,530 rows — and because it was cached under
    the same global lock as everything else on the site, the health check that
    is supposed to say "the site is fine" was itself blocked behind the slowest
    query on the whole site. The watchdog polls this every two minutes
    precisely so a stuck site gets restarted; a liveness probe that can itself
    get stuck defeats the one thing it exists to guarantee.

    A trivial round trip to the database is the actual question a liveness
    check needs answered: is the process up and can it still talk to SQLite.
    The summary counts are real information, but they belong on a page a human
    reads, not on the signal an automated watchdog restarts services from.
    """
    try:
        _reader().execute("SELECT 1").fetchone()
        db_ok = True
    except Exception:  # noqa: BLE001 - the probe reports, never raises
        db_ok = False
    # healthcheck.py requires a body of at least 16 bytes so a truncated
    # buffer or a proxy error page cannot pass by being merely non-empty (see
    # its MIN_BODY_BYTES); {"ok": true} alone is 12. A timestamp is real
    # information — when the check last actually ran — rather than padding
    # chosen to clear a floor.
    # Progress is read from stored snapshots, never computed here — see
    # web/progress.py. Two indexed row reads keep this a liveness probe; the
    # counts behind them are taken every 15 minutes by archive_health, which
    # is allowed to be slow because nothing restarts a service based on it.
    #
    # Wrapped and optional on purpose: the probe's job is to say whether the
    # app and the database are answering. A tracker that failed to read must
    # never turn a healthy site into a 503 and get it restarted.
    body = {"ok": db_ok, "at": now_iso()}
    if db_ok:
        try:
            prog = progress_snapshot(_reader())
            if prog:
                body["progress"] = prog
        except Exception:  # noqa: BLE001 - reporting never breaks the probe
            pass
        try:
            # Re-read coverage, as archive_health last measured it: one
            # primary-key row.
            row = _reader().execute(
                "SELECT at, data FROM coverage_snapshots ORDER BY at DESC LIMIT 1").fetchone()
            if row:
                body["coverage"] = {"measured_at": row[0], **json.loads(row[1])}
        except Exception:  # noqa: BLE001
            pass
    return JSONResponse(body, status_code=200 if db_ok else 503)
