"""The public JSON API, version 1: /api/v1/*.

For developers and for AI agents. Every response is JSON with stable field
names, every list is paginated with an explicit ``next`` link, and every
object links to its page on the site (``page_url``) and to itself
(``api_url``), so a client never has to build a URL from parts.

Deep pagination is capped (``MAX_OFFSET``): a client that wants every tender
should take the bulk files (``/api/v1/bulk``), which are the whole archive in
a few downloads, rather than 30,000 page requests.

Field names here are the public contract. The database's own column names
(``tender_value_num``, ``organisation_chain``) are crawler internals and are
renamed once, in ``tender_json``; the bulk files use the same names.
"""
from __future__ import annotations

import json
import sqlite3
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.openapi.utils import get_openapi
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, StreamingResponse
from starlette.background import BackgroundTask

from .. import bulk_export, objstore
from ..packages import group_for, summary as pkg_summary
from ..shortnames import headline
from .dashboard import tender_state
from .search import (STATUS_FILTERS, SORTS, build_match, identifier_filter, parse_terms,
                     search_documents, search_tenders_advanced)

SITE = "https://tenders.reclaimchennai.city"
# The API's canonical address: every reclaim.city API lives under
# api.reclaim.city/<dataset>/ (the gateway on raw proxies /tenders/v1/* to this
# app's /api/v1/*). The site's own /api/v1 keeps working; links point here.
API = "https://api.reclaim.city/tenders/v1"
MAX_LIMIT = 100
MAX_OFFSET = 10_000

router = APIRouter(prefix="/api/v1", tags=["tenders"])
_reader = None  # set by install()


def install(app, reader) -> None:
    global _reader
    _reader = reader
    app.include_router(router)
    app.include_router(bulk_router)


# tender_state's pills, in the vocabulary of the `status` filter, so a value
# read from a result can be passed straight back as a filter.
_STATE = {"st-cancelled": "cancelled", "st-awarded": "awarded", "st-unknown": "undated",
          "st-closed": "closed", "st-pending": "upcoming", "st-soon": "live", "st-live": "live"}


def _state(t: dict) -> str:
    st = tender_state(t.get("closing_date"), t.get("published_date"),
                      t.get("cancelled_at"), t.get("awarded_at"))
    return _STATE.get(st["css"], st["label"].lower())


def tender_json(t: dict) -> dict:
    """One tender in the API's public shape."""
    tid = t["tender_id"]
    org = t.get("organisation_chain") or ""
    return {
        "tender_id": tid,
        "reference_number": t.get("reference_number"),
        "title": t.get("title"),
        "short_name": t.get("short_name") or headline(t),
        "organisation": org.split("||")[0] if org else None,
        "organisation_path": [p for p in org.split("||") if p] if org else [],
        "category": t.get("tender_category"),
        "tender_type": t.get("tender_type"),
        "product_category": t.get("product_category"),
        "location": t.get("location"),
        "pincode": t.get("pincode"),
        "value_inr": t.get("tender_value_num"),
        "value_raw": t.get("tender_value_raw"),
        "published_at": t.get("published_date"),
        "closing_at": t.get("closing_date"),
        "opening_at": t.get("opening_date"),
        "status": _state(t),
        "cancelled_at": t.get("cancelled_at"),
        "awarded_at": t.get("awarded_at"),
        "awarded_to": t.get("awarded_to"),
        "award_value_inr": t.get("award_value_num"),
        "corrigendum_count": t.get("corrigendum_count") or 0,
        "portal": t.get("source") if t.get("source") == "cppp" else "tntenders",
        "page_url": f"{SITE}/tender/{tid}",
        "api_url": f"{API}/tenders/{tid}",
    }


def _doc_json(d: dict) -> dict:
    held = d.get("status") == "captured" and d.get("stored_path") and not d.get("discarded_at")
    return {
        "document_id": d["id"], "tender_id": d["tender_id"], "filename": d["filename"],
        "section": d.get("section"), "description": d.get("description"),
        "status": "released" if d.get("discarded_at") else d.get("status"),
        "byte_size": d.get("byte_size"), "sha256": d.get("sha256"),
        "content_type": d.get("content_type"), "downloaded_at": d.get("downloaded_at"),
        "download_url": f"{SITE}/doc/{d['id']}" if held else None,
        "text_url": f"{API}/documents/{d['id']}/text",
        "view_url": f"{SITE}/view/{d['id']}",
    }


def _next(request: Request, offset: int, limit: int, total: int) -> str | None:
    if offset + limit >= total or offset + limit > MAX_OFFSET:
        return None
    q = [(k, v) for k, v in request.query_params.multi_items() if k != "offset"]
    path = request.url.path
    path = API + path[len("/api/v1"):] if path.startswith("/api/v1") else SITE + path
    return f"{path}?{urlencode(q + [('offset', offset + limit)])}"


@router.get("", summary="API index")
def index():
    """What this API offers, with links. Start here."""
    return {
        "name": "Tamil Nadu e-procurement tenders archive API",
        "version": "1",
        "docs": "https://api.reclaim.city/docs/#tenders",
        "openapi": f"{API}/openapi.json",
        "interactive_docs": f"{API}/docs",
        "llms_txt": f"{SITE}/llms.txt",
        "mcp": "https://api.reclaim.city/tenders/mcp",
        "api_catalog": "https://api.reclaim.city/.well-known/api-catalog",
        "endpoints": {
            "tenders": f"{API}/tenders?q=road&status=live",
            "tender": f"{API}/tenders/{{tender_id}}",
            "tender_documents": f"{API}/tenders/{{tender_id}}/documents",
            "document": f"{API}/documents/{{document_id}}",
            "document_text": f"{API}/documents/{{document_id}}/text",
            "search_documents": f"{API}/search/documents?q=bitumen",
            "organisations": f"{API}/organisations",
            "bulk": f"{API}/bulk",
        },
        "limits": {"max_limit": MAX_LIMIT, "max_offset": MAX_OFFSET,
                   "note": "For more than 10,000 rows use the bulk files."},
    }


@router.get("/tenders", summary="Search and list tenders")
def list_tenders(request: Request,
                 q: str = Query("", description="Keywords (full-text over title, description, "
                                "department, reference). A tender id or reference number is looked up exactly."),
                 org: list[str] = Query([], description="Organisation, as in `organisation` or a full "
                                        "`organisation_path` joined by '||'. Repeat for either-of."),
                 status: list[str] = Query([], description="live, upcoming, closed, awarded, cancelled, undated. Repeatable."),
                 published_from: str = Query("", description="YYYY-MM-DD, inclusive"),
                 published_to: str = Query("", description="YYYY-MM-DD, inclusive"),
                 value_min: str = Query("", description="Rupees"),
                 value_max: str = Query("", description="Rupees"),
                 category: list[str] = Query([], description="Works, Goods, Services. Repeatable."),
                 pincode: str = "",
                 bidder: str = Query("", description="Firm name appearing among the bidders"),
                 sort: str = Query("", description="relevance (with q), " + ", ".join(SORTS)),
                 limit: int = Query(25, ge=1, le=MAX_LIMIT),
                 offset: int = Query(0, ge=0, le=MAX_OFFSET)):
    """Tenders matching every filter given. `count` is the total match count;
    follow `next` for the following page."""
    ident = identifier_filter(q)
    match = None if ident else build_match(q)
    bad = [s for s in status if s not in STATUS_FILTERS]
    if bad:
        raise HTTPException(422, f"unknown status {bad}; one of {sorted(STATUS_FILTERS)}")
    if sort and sort != "relevance" and sort not in SORTS:
        raise HTTPException(422, f"unknown sort {sort!r}; one of relevance, {', '.join(SORTS)}")
    rows, total = search_tenders_advanced(
        _reader(), match, org=org, date_from=published_from, date_to=published_to,
        category=category, pincode=pincode, bidder=bidder,
        tender_id=ident[1] if ident and ident[0] == "tender_id" else "",
        ref_number=ident[1] if ident and ident[0] == "ref_number" else "",
        value_min=value_min, value_max=value_max, status=status,
        sort="" if sort == "relevance" else sort, limit=limit, offset=offset)
    # The search returns the columns its cards need, not the whole row (no
    # reference number, no parsed value): re-read the page by primary key so
    # a missing field here always means the portal did not publish it.
    ids = [r["tender_id"] for r in rows]
    full = {r["tender_id"]: dict(r) for r in _reader().execute(
        f"SELECT * FROM tenders WHERE tender_id IN ({','.join('?' * len(ids))})", ids)} if ids else {}
    return {"count": total, "limit": limit, "offset": offset,
            "next": _next(request, offset, limit, total),
            "results": [tender_json(full.get(i) or dict(r)) for i, r in zip(ids, rows)]}


def _tender_row(tender_id: str) -> dict:
    row = _reader().execute("SELECT * FROM tenders WHERE tender_id=?", (tender_id,)).fetchone()
    if not row:
        raise HTTPException(404, "tender not found")
    return dict(row)


def tender_full(tender_id: str) -> dict:
    """A tender with everything the archive holds about it."""
    conn = _reader()
    t = _tender_row(tender_id)
    out = tender_json(t)
    out["work_description"] = t.get("work_description")
    out["emd_raw"] = t.get("emd_raw")
    out["fee_raw"] = t.get("tender_fee_raw")
    out["cancellation_note"] = t.get("cancellation_note")
    out["award"] = {"stage": t.get("award_stage"), "awarded_at": t.get("awarded_at"),
                    "awarded_to": t.get("awarded_to"), "value_inr": t.get("award_value_num"),
                    "value_raw": t.get("award_value_raw"), "reference": t.get("award_ref")} \
        if t.get("awarded_at") or t.get("awarded_to") else None
    out["value_estimate"] = {"value_inr": t.get("value_estimated_num"),
                             "source": t.get("value_estimated_source"),
                             "confidence": t.get("value_estimated_confidence"),
                             "note": "Derived by this archive from the tender's own documents; "
                                     "not a figure the portal published."} \
        if t.get("value_estimated_num") and not t.get("tender_value_num") else None
    try:
        corr = json.loads(t.get("corrigenda_json") or "[]")
    except json.JSONDecodeError:
        corr = []
    out["corrigenda"] = [{"title": (e.get("title") or "").strip(), "type": (e.get("type") or "").strip()}
                         for e in corr if isinstance(e, dict)] if isinstance(corr, list) else []
    out["bids"] = [{k: b[k] for k in ("bid_number", "bidder", "submitted_at", "status", "remarks",
                                       "rank", "value_raw", "awarded_value_raw")}
                   | {"value_inr": b["value_num"], "awarded_value_inr": b["awarded_value_num"]}
                   for b in conn.execute(
                       "SELECT * FROM tender_bids WHERE tender_id=? ORDER BY (rank IS NULL),"
                       " CAST(replace(upper(rank),'L','') AS INTEGER), bid_number", (tender_id,))]
    out["documents"] = [_doc_json(dict(d)) for d in conn.execute(
        "SELECT * FROM documents WHERE tender_id=? ORDER BY section, filename", (tender_id,))]
    members = group_for(conn, tender_id)
    if members:
        g = pkg_summary(members)
        out["published_together"] = {
            "note": "Tenders of the same notice: same department, day, closing time and file number.",
            "count": g["count"], "total_value_inr": g["total"],
            "tenders": [{"tender_id": m["tender_id"], "title": m.get("short_name") or m.get("title"),
                         "value_inr": m.get("tender_value_num"),
                         "api_url": f"{API}/tenders/{m['tender_id']}"} for m in members]}
    else:
        out["published_together"] = None
    try:
        geo = conn.execute("SELECT precision, body, ward, zone, pincode, lat, lng, evidence"
                           " FROM tender_geo WHERE tender_id=?", (tender_id,)).fetchone()
    except sqlite3.OperationalError:
        geo = None
    out["place"] = dict(geo) if geo else None
    try:
        out["portal_fields"] = json.loads(t.get("raw_json") or "{}")
    except json.JSONDecodeError:
        out["portal_fields"] = {}
    out["first_seen_at"] = t.get("first_seen_at")
    out["last_updated_at"] = t.get("last_updated_at")
    return out


@router.get("/tenders/{tender_id}", summary="One tender, in full")
def get_tender(tender_id: str):
    """Everything held about one tender: details, award, bids, corrigenda,
    documents with download links, tenders of the same notice, place, and
    `portal_fields` — every field the portal published, as published."""
    return tender_full(tender_id)


@router.get("/tenders/{tender_id}/documents", summary="A tender's documents")
def tender_documents(tender_id: str):
    _tender_row(tender_id)
    return {"tender_id": tender_id, "results": [_doc_json(dict(d)) for d in _reader().execute(
        "SELECT * FROM documents WHERE tender_id=? ORDER BY section, filename", (tender_id,))]}


def _doc(document_id: int) -> dict:
    row = _reader().execute("SELECT * FROM documents WHERE id=?", (document_id,)).fetchone()
    if not row:
        raise HTTPException(404, "document not found")
    return dict(row)


@router.get("/documents/{document_id}", summary="One document's metadata")
def get_document(document_id: int):
    d = _doc(document_id)
    out = _doc_json(d)
    t = _reader().execute("SELECT char_count, method, extracted_at FROM doc_text WHERE document_id=?",
                          (document_id,)).fetchone()
    out["text"] = dict(t) if t else None
    return out


@router.get("/documents/{document_id}/text", summary="A document's extracted text",
            response_class=PlainTextResponse)
def document_text(document_id: int, format: str = Query("text", pattern="^(text|json)$")):
    """The text read from the document: its PDF text layer, OCR for scans, or
    spreadsheet cells. Plain text by default; `format=json` adds how it was read."""
    d = _doc(document_id)
    t = _reader().execute("SELECT text, method, char_count, extracted_at FROM doc_text WHERE document_id=?",
                          (document_id,)).fetchone()
    if not t or not t["text"]:
        raise HTTPException(404, "no text extracted for this document")
    if format == "json":
        return JSONResponse({"document_id": document_id, "tender_id": d["tender_id"],
                             "filename": d["filename"], "method": t["method"],
                             "char_count": t["char_count"], "extracted_at": t["extracted_at"],
                             "text": t["text"]})
    return PlainTextResponse(t["text"])


@router.get("/search/documents", summary="Full-text search inside documents")
def search_docs(request: Request, q: str = Query(..., min_length=2),
                limit: int = Query(25, ge=1, le=MAX_LIMIT),
                offset: int = Query(0, ge=0, le=MAX_OFFSET)):
    """Documents whose text or filename matches, best first, each with an
    excerpt showing the match."""
    match = build_match(q)
    if not match:
        raise HTTPException(422, "query has no searchable words")
    rows, total = search_documents(_reader(), match, limit, offset, parse_terms(q))
    return {"count": total, "limit": limit, "offset": offset,
            "next": _next(request, offset, limit, total),
            "results": [{"document_id": r["document_id"], "tender_id": r["tender_id"],
                         "filename": r["filename"], "section": r["section"],
                         "tender_title": r["title"],
                         "organisation": (r["organisation_chain"] or "").split("||")[0] or None,
                         "excerpt": r.get("snip"), "excerpt_kind": r.get("snip_kind"),
                         "api_url": f"{API}/documents/{r['document_id']}",
                         "tender_api_url": f"{API}/tenders/{r['tender_id']}"}
                        for r in rows]}


@router.get("/organisations", summary="Departments and their tender counts")
def organisations():
    """Every top-level organisation with how many tenders it published.
    Recomputed at most hourly (a 10 s scan of every tender)."""
    from .cache import cached
    return cached("api_v1_orgs", 3600, _organisations)


def _organisations() -> dict:
    rows = _reader().execute(
        "SELECT CASE WHEN instr(organisation_chain,'||') > 0"
        " THEN substr(organisation_chain, 1, instr(organisation_chain,'||') - 1)"
        " ELSE organisation_chain END AS org, count(*) AS n, sum(tender_value_num) AS v,"
        " count(tender_value_num) AS nv,"
        " min(published_date) AS first, max(published_date) AS last"
        " FROM tenders WHERE organisation_chain IS NOT NULL GROUP BY 1 ORDER BY n DESC").fetchall()
    return {"count": len(rows), "results": [
        {"organisation": r["org"], "tenders": r["n"], "tenders_stating_value": r["nv"],
         "stated_value_inr": r["v"], "first_published_at": r["first"], "last_published_at": r["last"],
         "tenders_url": f"{API}/tenders?{urlencode({'org': r['org']})}"} for r in rows],
        "note": "stated_value_inr sums the values of the tenders_stating_value tenders that state one."}


@router.get("/bulk", summary="Bulk data files (the whole archive)")
def bulk():
    """The manifest of bulk files: every public table as Parquet (and CSV for
    tenders, documents and bids), with row counts, sizes and sha256, plus a
    download list of every captured document."""
    m = bulk_export.manifest()
    if not m:
        raise HTTPException(503, "bulk export not generated yet")
    return m


_schema: dict | None = None


@router.get("/openapi.json", include_in_schema=False)
def openapi():
    global _schema
    if _schema is None:
        _schema = get_openapi(
            title="Tamil Nadu tenders archive API", version="1",
            description=("Read-only JSON over every tender on tntenders.gov.in since 2010, "
                         "their documents and extracted text, bids and awards. No key; CORS open. "
                         "Bulk files: /api/v1/bulk. Guide: https://api.reclaim.city/docs/#tenders"),
            routes=router.routes, servers=[{"url": API}, {"url": f"{SITE}/api/v1"}])
        # Paths relative to the server URL, so both bases above work.
        _schema["paths"] = {k[len("/api/v1"):] or "/": v for k, v in _schema["paths"].items()}
    return _schema


@router.get("/docs", include_in_schema=False, response_class=HTMLResponse)
def swagger():
    return get_swagger_ui_html(openapi_url="openapi.json",  # beside docs, on either base
                               title="Tenders archive API")


# --------------------------------------------------------------------------
# The bulk files themselves, streamed from R2.
# --------------------------------------------------------------------------
bulk_router = APIRouter()

CATALOG = "https://api.reclaim.city/.well-known/api-catalog"
LINKSET = 'application/linkset+json; profile="https://www.rfc-editor.org/info/rfc9727"'


def linkset() -> dict:
    """This host's API catalog (RFC 9727): the tenders API at both its
    addresses and the MCP server, each with its description and docs. The
    catalog of every reclaim.city API is CATALOG."""
    doc = [{"href": "https://api.reclaim.city/docs/#tenders", "type": "text/html"}]
    api = lambda base: {"anchor": base,  # noqa: E731
                        "service-desc": [{"href": f"{base}/openapi.json",
                                          "type": "application/vnd.oai.openapi+json"}],
                        "service-doc": doc,
                        "status": [{"href": base, "type": "application/json"}]}
    mcp = lambda ep: {"anchor": ep,  # noqa: E731
                      "service-desc": [{"href": f"{ep}/server-card",
                                        "type": "application/mcp-server-card+json"}],
                      "service-doc": [{"href": "https://api.reclaim.city/docs/#tenders-mcp",
                                       "type": "text/html"}]}
    return {"linkset": [api(API), api(f"{SITE}/api/v1"),
                        mcp("https://api.reclaim.city/tenders/mcp"), mcp(f"{SITE}/mcp"),
                        {"anchor": f"{SITE}/.well-known/api-catalog",
                         "item": [{"href": API}, {"href": f"{SITE}/api/v1"},
                                  {"href": "https://api.reclaim.city/tenders/mcp"}],
                         "api-catalog": [{"href": CATALOG}]}]}


@bulk_router.get("/.well-known/api-catalog", include_in_schema=False)
def api_catalog():
    return JSONResponse(linkset(), media_type=LINKSET,
                        headers={"Cache-Control": "public, max-age=3600",
                                 "Link": f'<{CATALOG}>; rel="api-catalog"'})


@bulk_router.get("/bulk/v1/{path:path}", include_in_schema=False)
def bulk_file(request: Request, path: str):
    """A file named in the manifest, from R2. Range requests pass through, so
    a dropped download resumes (`curl -C -`, `wget -c`)."""
    m = bulk_export.manifest() or {}
    known = {"manifest.json"} | {f["path"] for t in m.get("tables", []) for f in t["files"]}
    if path not in known:
        raise HTTPException(404, "not a bulk file; see /api/v1/bulk")
    remote = objstore.open_stream(f"{bulk_export.PREFIX}/{path}",
                                  range_header=request.headers.get("range"), timeout=60)
    if remote is None:
        raise HTTPException(503, "bulk file temporarily unavailable")
    media = ("application/json" if path.endswith(".json") else
             "application/gzip" if path.endswith(".gz") else
             "application/vnd.apache.parquet")
    headers = {"Accept-Ranges": "bytes", "Cache-Control": "public, max-age=3600",
               "Content-Disposition": f'attachment; filename="{path.rsplit("/", 1)[-1]}"'}
    for h in ("Content-Length", "Content-Range", "ETag", "Last-Modified"):
        if remote.headers.get(h):
            headers[h] = remote.headers[h]

    def body():
        try:
            yield from remote.iter_content(chunk_size=1 << 16)
        finally:
            remote.close()

    return StreamingResponse(body(), media_type=media, headers=headers,
                             status_code=206 if remote.status_code == 206 else 200,
                             background=BackgroundTask(remote.close))
