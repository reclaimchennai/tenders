"""An MCP server for the archive: POST /mcp (Model Context Protocol, streamable
HTTP, stateless JSON answers; no key, no session).

One link an AI assistant can be given to search the whole archive: current
tenders, past tenders, awards and bidders, and the text inside documents.

The tools are the /api/v1 calls (api_v1.py), not a second implementation, so
the two can never disagree and the field names are the API's public contract.
The shape follows the sibling servers on reclaim.city (the TASMAC ledger's
/mcp and api.reclaim.city/mcp): JSON-RPC over one POST, every tool read-only.
"""
from __future__ import annotations

import json
from typing import Any, Callable
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request as StarletteRequest

from . import api_v1
from .search import SORTS, STATUS_FILTERS

VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26"]
# The canonical address, on the reclaim.city API gateway (raw proxies
# /tenders/mcp here); this site's own /mcp is the same server.
ENDPOINT = "https://api.reclaim.city/tenders/mcp"
SERVER = {"name": "tenders-archive", "title": "Tamil Nadu tenders archive",
          "version": "1.0.0", "websiteUrl": api_v1.SITE}
CARD_TYPE = "application/mcp-server-card+json"
INSTRUCTIONS = (
    "Tamil Nadu government e-procurement tenders from tntenders.gov.in since 2010, plus Chennai "
    "Metro Rail's from eprocure.gov.in, archived by reclaim.city: tender details, documents and "
    "the text read from them, bids, bidders and awards. "
    "Current tenders: search_tenders with status 'live' (open for bids) or 'upcoming'. Past "
    "tenders: status 'closed', 'awarded' or 'cancelled', narrowed by dates, department (org), "
    "value or bidder. A tender id (2026_CoC_729410_1) or reference number given as q is looked "
    "up exactly. get_tender returns everything held on one tender, including every bid and the "
    "award. search_documents searches inside the documents (estimates, BOQs, award letters); "
    "read one with get_document_text. "
    "Values are rupees as the tender states them; many state none. Statuses are computed in IST. "
    "Link people to page_url, the tender's page on the archive: the portal itself has no "
    "address for a single tender. A search returns at most 10,000 rows (limit 100 a call); "
    "for the whole archive point to bulk_data. Docs https://api.reclaim.city/docs/#tenders."
)

TEXT_CHUNK = 20_000
TEXT_MAX = 100_000

S = lambda d, e=None: {"type": "string", "description": d, **({"enum": e} if e else {})}  # noqa: E731
I = lambda d, lo=None, hi=None: {"type": "integer", "description": d,  # noqa: E731
                                 **({"minimum": lo} if lo is not None else {}),
                                 **({"maximum": hi} if hi is not None else {})}
A = lambda d, e=None: {"type": "array", "description": d, "items": S("", e) if e else {"type": "string"}}  # noqa: E731
PAGE = {"limit": I(f"Rows to return, 1 to {api_v1.MAX_LIMIT} (default 25)", 1, api_v1.MAX_LIMIT),
        "offset": I(f"Rows to skip, up to {api_v1.MAX_OFFSET}", 0, api_v1.MAX_OFFSET)}


def _fake_request(path: str, params: dict) -> StarletteRequest:
    """The list endpoints build their `next` link from the request; give them
    one carrying the tool's arguments, so the link is the REST call that
    fetches the following page."""
    qs = urlencode([(k, v) for k, vs in params.items()
                    for v in (vs if isinstance(vs, list) else [vs]) if v not in ("", None)])
    return StarletteRequest({"type": "http", "method": "GET", "path": path,
                             "query_string": qs.encode(), "headers": []})


def _search_tenders(a: dict) -> dict:
    p = {"q": a.get("q", ""), "org": _list(a.get("org")), "status": _list(a.get("status")),
         "published_from": a.get("published_from", ""), "published_to": a.get("published_to", ""),
         "value_min": _str(a.get("value_min")), "value_max": _str(a.get("value_max")),
         "category": _list(a.get("category")), "pincode": _str(a.get("pincode")),
         "bidder": a.get("bidder", ""), "sort": a.get("sort", ""),
         "limit": _int(a, "limit", 25), "offset": _int(a, "offset", 0)}
    return api_v1.list_tenders(_fake_request("/api/v1/tenders", p), **p)


def _search_documents(a: dict) -> dict:
    q = str(a.get("q") or "").strip()
    if len(q) < 2:
        raise HTTPException(422, "q needs at least 2 characters")
    p = {"q": q, "limit": _int(a, "limit", 25), "offset": _int(a, "offset", 0)}
    return api_v1.search_docs(_fake_request("/api/v1/search/documents", p), **p)


def _document_text(a: dict) -> dict:
    did = _int(a, "document_id", None)
    meta = api_v1.get_document(did)
    row = api_v1._reader().execute("SELECT text FROM doc_text WHERE document_id=?", (did,)).fetchone()
    if not row or not row["text"]:
        raise HTTPException(404, "no text extracted for this document")
    text = row["text"]
    start = _int(a, "start", 0)
    size = min(_int(a, "max_chars", TEXT_CHUNK), TEXT_MAX)
    part = text[start:start + size]
    end = start + len(part)
    return {"document_id": did, "tender_id": meta["tender_id"], "filename": meta["filename"],
            "method": (meta.get("text") or {}).get("method"),
            "total_chars": len(text), "start": start, "end": end,
            "next_start": end if end < len(text) else None,
            "download_url": meta["download_url"], "text": part}


def _organisations(a: dict) -> dict:
    out = api_v1.organisations()
    q = str(a.get("q") or "").strip().lower()
    if q:
        rows = [r for r in out["results"] if q in (r["organisation"] or "").lower()]
        out = {**out, "count": len(rows), "results": rows}
    return out


class Tool:
    def __init__(self, name: str, title: str, description: str, props: dict,
                 run: Callable[[dict], Any], required: tuple = ()):
        self.name, self.title, self.description = name, title, description
        self.props, self.run, self.required = props, run, required

    def listing(self) -> dict:
        return {"name": self.name, "title": self.title, "description": self.description,
                "inputSchema": {"type": "object", "properties": self.props,
                                **({"required": list(self.required)} if self.required else {}),
                                "additionalProperties": False},
                "annotations": {"title": self.title, "readOnlyHint": True, "destructiveHint": False,
                                "idempotentHint": True, "openWorldHint": False}}


STATUSES = sorted(STATUS_FILTERS)
TOOLS = [
    Tool("search_tenders", "Search tenders",
         "Find tenders, current or past. Every filter given must match. Returns the total `count` "
         "and a page of tenders, each with its status, department, value, dates, award and "
         "page_url. With no q and no sort, newest published first.",
         {"q": S("Keywords over title, description, department and reference, or an exact tender "
                 "id / reference number"),
          "status": A("live (open for bids), upcoming, closed, awarded, cancelled, undated. "
                      "Several mean either-of.", STATUSES),
          "org": A("Department as in a result's `organisation` (e.g. 'Corporation of Chennai'), or "
                   "a full organisation_path joined by '||'. Several mean either-of. "
                   "list_organisations gives the exact names."),
          "published_from": S("First publication date, YYYY-MM-DD"),
          "published_to": S("Last publication date, YYYY-MM-DD"),
          "value_min": I("Smallest stated value in rupees"),
          "value_max": I("Largest stated value in rupees"),
          "category": A("Works, Goods or Services", ["Works", "Goods", "Services"]),
          "pincode": S("Six-digit PIN code of the work"),
          "bidder": S("A firm's name among the bidders (finds the tenders it bid on)"),
          "sort": S("Order", ["relevance", *SORTS]),
          **PAGE},
         _search_tenders),
    Tool("get_tender", "One tender in full",
         "Everything held on one tender: details, work description, award, every bid with "
         "bidder, rank and price, corrigenda, documents with download links, tenders published "
         "in the same notice, place, and every field the portal published (portal_fields).",
         {"tender_id": S("Tender id, e.g. 2026_CoC_729410_1")},
         lambda a: api_v1.tender_full(str(a["tender_id"]).strip()), ("tender_id",)),
    Tool("search_documents", "Search inside documents",
         "Full-text search over the text read from tender documents (notices, estimates, BOQs, "
         "award letters), best match first, each with an excerpt and its tender.",
         {"q": S("Words to find, at least 2 characters"), **PAGE},
         _search_documents, ("q",)),
    Tool("get_document_text", "Read a document",
         f"The text read from one document (PDF text layer, OCR for scans, spreadsheet cells), "
         f"{TEXT_CHUNK:,} characters at a time: pass next_start back as start for more.",
         {"document_id": I("Document id from get_tender or search_documents"),
          "start": I("Character offset to start from (default 0)", 0),
          "max_chars": I(f"Characters to return, up to {TEXT_MAX:,} (default {TEXT_CHUNK:,})", 1, TEXT_MAX)},
         _document_text, ("document_id",)),
    Tool("list_organisations", "Departments",
         "Every department (top-level organisation) with how many tenders it published, the "
         "total stated value and its first and last publication dates.",
         {"q": S("Only names containing this")},
         _organisations),
    Tool("bulk_data", "Bulk data files",
         "The whole archive as downloadable files: every public table as Parquet (CSV.gz for "
         "tenders, documents and bids) with rows, sizes, sha256 and columns. For analysis "
         "beyond 10,000 rows.",
         {}, lambda a: api_v1.bulk()),
]
_BY_NAME = {t.name: t for t in TOOLS}


def _list(v) -> list[str]:
    if v in (None, ""):
        return []
    return [str(x) for x in v] if isinstance(v, list) else [str(v)]


def _str(v) -> str:
    return "" if v is None else str(v)


def _int(a: dict, key: str, default):
    v = a.get(key, default)
    if v is None:
        raise HTTPException(422, f"{key} is required")
    try:
        return int(v)
    except (TypeError, ValueError):
        raise HTTPException(422, f"{key} must be a whole number") from None


def _call(name: str, args: dict) -> dict:
    tool = _BY_NAME.get(name)
    if tool is None:
        raise _RpcError(-32602, f"Unknown tool: {name}")
    if not isinstance(args, dict):
        raise _RpcError(-32602, "arguments must be an object")
    unknown = set(args) - set(tool.props)
    if unknown:
        raise _RpcError(-32602, f"unknown argument(s) {sorted(unknown)} for {name}")
    for r in tool.required:
        if args.get(r) in (None, ""):
            raise _RpcError(-32602, f"{r} is required")
    for k in ("limit", "offset"):
        if k in args and k in tool.props:
            lo, hi = tool.props[k].get("minimum", 0), tool.props[k].get("maximum")
            n = _int(args, k, 0)
            if n < lo or (hi is not None and n > hi):
                return _tool_error(f"{k} must be between {lo} and {hi}")
    try:
        data = tool.run(args)
    except HTTPException as e:
        return _tool_error(str(e.detail))
    return {"content": [{"type": "text", "text": _json(data)}], "structuredContent": data}


def _tool_error(msg: str) -> dict:
    return {"content": [{"type": "text", "text": msg}], "isError": True}


def _json(data) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


class _RpcError(Exception):
    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def handle(m: Any) -> dict | None:
    """One JSON-RPC message in, its answer out (None for a notification)."""
    if not isinstance(m, dict) or m.get("jsonrpc") != "2.0" or not isinstance(m.get("method"), str):
        return {"jsonrpc": "2.0", "id": m.get("id") if isinstance(m, dict) else None,
                "error": {"code": -32600, "message": "Invalid Request"}}
    if "id" not in m:
        return None
    mid, method, params = m["id"], m["method"], m.get("params") or {}
    try:
        if method == "initialize":
            asked = str(params.get("protocolVersion") or "")
            result = {"protocolVersion": asked if asked in VERSIONS else VERSIONS[1],
                      "capabilities": {"tools": {"listChanged": False}},
                      "serverInfo": SERVER, "instructions": INSTRUCTIONS}
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": [t.listing() for t in TOOLS]}
        elif method == "tools/call":
            result = _call(str(params.get("name") or ""), params.get("arguments") or {})
        elif method == "resources/list":
            result = {"resources": []}
        elif method == "resources/templates/list":
            result = {"resourceTemplates": []}
        elif method == "prompts/list":
            result = {"prompts": []}
        else:
            raise _RpcError(-32601, f"Method not found: {method}")
    except _RpcError as e:
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": e.code, "message": e.message}}
    return {"jsonrpc": "2.0", "id": mid, "result": result}


router = APIRouter()
CORS = {"Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS, DELETE",
        "Access-Control-Allow-Headers": "content-type, accept, authorization, mcp-protocol-version, "
                                        "mcp-session-id, last-event-id",
        "Access-Control-Expose-Headers": "mcp-session-id, mcp-protocol-version",
        "Access-Control-Max-Age": "86400"}


@router.post("/mcp", include_in_schema=False)
async def mcp_post(request: Request) -> Response:
    try:
        body = json.loads(await request.body())
    except ValueError:
        return JSONResponse({"jsonrpc": "2.0", "id": None,
                             "error": {"code": -32700, "message": "Parse error"}}, headers=CORS)
    # The tools read SQLite: run them in the threadpool, where every thread
    # has its own reader (app._reader), as the sync API endpoints do.
    if isinstance(body, list):  # a batch (2025-03-26 clients)
        out = [r for r in [await run_in_threadpool(handle, m) for m in body] if r is not None]
        return JSONResponse(out, headers=CORS) if out else Response(status_code=202, headers=CORS)
    r = await run_in_threadpool(handle, body)
    return JSONResponse(r, headers=CORS) if r is not None else Response(status_code=202, headers=CORS)


@router.get("/mcp", include_in_schema=False)
def mcp_get(request: Request) -> Response:
    """No server-initiated stream: a client opening one is told so (405, as
    the spec allows); a person who opens the link in a browser is told how
    to use it."""
    if "text/event-stream" in request.headers.get("accept", ""):
        return Response(status_code=405, headers={**CORS, "Allow": "POST"})
    return JSONResponse({"mcp": ENDPOINT, "transport": "streamable-http",
                         "server_card": f"{ENDPOINT}/server-card",
                         "server": SERVER, "tools": [t.name for t in TOOLS],
                         "how": "Add this URL as a custom connector (remote MCP server) in Claude or "
                                "any MCP client. No key.",
                         "docs": "https://api.reclaim.city/docs/#tenders"}, headers=CORS)


def card() -> dict:
    """The Server Card (MCP extension io.modelcontextprotocol/server-card,
    SEP-2127): identity and how to connect, nothing about the tools, which a
    client reads from tools/list."""
    return {
        "$schema": "https://static.modelcontextprotocol.io/schemas/v1/server-card.schema.json",
        "name": "city.reclaim/tenders",
        "version": SERVER["version"],
        "title": SERVER["title"],
        "description": "Tamil Nadu govt tenders since 2010: live and past, bids, awards, document text",
        "websiteUrl": "https://api.reclaim.city/docs/#tenders-mcp",
        "repository": {"source": "github", "url": "https://github.com/reclaimchennai/tenders"},
        "remotes": [{"type": "streamable-http", "url": ENDPOINT, "supportedProtocolVersions": VERSIONS},
                    {"type": "streamable-http", "url": f"{api_v1.SITE}/mcp",
                     "supportedProtocolVersions": VERSIONS}],
    }


@router.get("/mcp/server-card", include_in_schema=False)
def server_card_v1(request: Request) -> Response:
    body = json.dumps(card(), ensure_ascii=False, indent=2).encode()
    etag = '"' + __import__("hashlib").sha256(body).hexdigest()[:32] + '"'
    headers = {**CORS, "Cache-Control": "public, max-age=3600", "ETag": etag}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(body, media_type=CARD_TYPE, headers=headers)


@router.get("/.well-known/mcp/server-card.json", include_in_schema=False)
def server_card() -> Response:
    """The earlier card format (SEP-1649), which some directories still read;
    superseded by /mcp/server-card."""
    return JSONResponse({
        "$schema": "https://static.modelcontextprotocol.io/schemas/mcp-server-card/v1.json",
        "version": "1.0", "protocolVersion": VERSIONS[1], "serverInfo": SERVER,
        "description": "Read-only archive of Tamil Nadu government e-procurement tenders since 2010: "
                       "current and past tenders, documents and their text, bids, bidders and awards.",
        "instructions": INSTRUCTIONS,
        "documentationUrl": "https://api.reclaim.city/docs/#tenders",
        "transport": {"type": "streamable-http", "endpoint": ENDPOINT},
        "capabilities": {"tools": {"listChanged": False}},
        "authentication": {"required": False},
        "tools": [t.listing() for t in TOOLS]}, headers=CORS)


@router.options("/mcp", include_in_schema=False)
def mcp_options() -> Response:
    return Response(status_code=204, headers=CORS)


@router.delete("/mcp", include_in_schema=False)
def mcp_delete() -> Response:
    return Response(status_code=405, headers={**CORS, "Allow": "POST"})
