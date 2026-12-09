# Public API and bulk data

**Canonical addresses are on the reclaim.city API gateway** (Caddy on raw, `api.reclaim.city`):
`/tenders/v1/*` is proxied to this app's `/api/v1/*` and `/tenders/mcp` to `/mcp`. Every link the
API emits (`api_url`, `next`, the index, OpenAPI `servers`) uses `api_v1.API`
(`https://api.reclaim.city/tenders/v1`); this site's own `/api/v1` and `/mcp` keep answering.
Discovery for every reclaim.city API lives on the gateway (`/`, `/.well-known/api-catalog`,
`/.well-known/ai-catalog.json`, `/llms.txt`; source in `~/projects/api-docs` on raw). This host
publishes its own RFC 9727 catalog at `/.well-known/api-catalog`, and every `/api/v1` answer
carries `Link: rel="api-catalog"`, `rel="service-desc"` and `rel="service-doc"`.

Public guide: https://api.reclaim.city/docs/#tenders (source: `deploy/api_docs_tenders.html`,
published by `deploy/api_docs_tenders.sh` into `~/projects/api-docs` on raw).

* **`/api/v1/*`** (`src/tenders/web/api_v1.py`): read-only JSON, CORS open, OpenAPI at
  `/api/v1/openapi.json`. Field names are the public contract and are set once, in
  `tender_json`; the bulk files use the same names. Never rename a field in place: add a
  new one, or start `/api/v2`.
* **`/tender/<id>.json`** is `api_v1.tender_full`, the same object as `/api/v1/tenders/<id>`.
* **`/mcp`** (`src/tenders/web/mcp.py`): the MCP server, the same calls as tools for AI
  assistants (Streamable HTTP, stateless JSON, no key; card at
  `/mcp/server-card`, the SEP-2127 Server Card; the older `/.well-known/mcp/server-card.json`
  stays for directories that still read it). Each tool calls the `api_v1` function behind its
  endpoint, so the answers are the API's, field for field. Built like the sibling servers
  (tasmac.reclaimchennai.city/mcp, api.reclaim.city/mcp): one POST, no SDK. A new endpoint
  gets a tool here too, and a line in `llms.txt` and the docs.
* **`/llms.txt`** (`LLMS_TXT` in `app.py`) and `<link rel=alternate|service-desc|help>` in
  `base.html` are how an agent finds the above. Keep `llms.txt` in step with the endpoints.
* **Bulk files** (`src/tenders/bulk_export.py`, `tenders-bulk-export.timer`, daily 08:05):
  every public table to Parquet (CSV.gz for tenders, documents, bids) in R2 under
  `bulk/v1/`, plus `manifest.json`. Served by `/bulk/v1/<path>` (streamed from R2, Range
  passes through) and listed by `/api/v1/bulk` from the local copy `data/exports/manifest.json`.
  Only paths named in the manifest are served.

What is never exported or served: `sp_token`, `detail_html_path`, crawler scheduling columns,
`bid_tax_ids` (a proprietor's PAN is a person's), subscriptions/watches/alerts.

`document_text` is partitioned by document id (1M ids per file) and bounded at 3 partitions
per run; a partition is rewritten only when its count or newest `extracted_at` changes.

If the bucket gets a public domain, set `TENDERS_BULK_BASE` (e.g.
`https://data.example/bulk/v1`) for the export job and the manifest URLs move there.
