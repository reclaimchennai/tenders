# tntenders.gov.in's JSON service (GePNIC 2.x)

How the Tamil Nadu e-procurement portal answers since its rebuild on
**2026-12-06**, and which of its calls need a captcha. This is the browser app's
own back end: every call below is one the public site at
`https://tntenders.gov.in` makes from a visitor's browser. Nothing here needs a
login. The crawler's client is `src/tenders/gepnic.py`; facts are as measured on
2026-12-07 and re-checked on 2026-12-09.

The old Tapestry pages (`/nicgep/app?page=…`) now all answer "Your session in
the client area has expired". The central portal, `eprocure.gov.in` (Chennai
Metro Rail), still runs the old software and is read the old way (`cppp.py`).

## Base and session

- Base URL: `https://tntenders.gov.in/nggepnic_home_service`
- Requests are `POST` with a JSON body and `Accept: application/json`, except
  the three `GET`s noted below.
- `GET /home/getToken` answers `Server is up` and opens the service's session
  cookie (`JSESSIONID`, path `/nggepnic_home_service`). Only captchas need the
  session: without it `/captcha/generate` answers 401. It is also the cheapest
  health check.

## Calls that need no captcha

All take `{"workItemId": "<id>"}` and need no session, cookie or captcha.

| Call | What it returns | Top-level keys |
| --- | --- | --- |
| `POST /home/tender-details` | The tender: every field of the old detail page, organisation, dates, fees, EMD, work item, corrigenda and the list of documents | `tenderDetails`, `tenderOtherInfo` |
| `POST /home/tender-details-view-more` | The extra fields behind the page's "view more" | |
| `POST /home/get-tender-summary-list` | The tender's stages: bids, technical and financial evaluation, evaluation committees, award, and their documents | `tenderDetailListDTO`, `tenderProcessList`, `isSingleCover`, `isEnableDocuments`, `tenderSummaryOtherDetails` |
| `POST /home/get-aoc-summary` | The award of contract: who won, for how much, and the bids | `tenderDetails`, `bidsAocList`, `bidsList` |
| `POST /home/tender-status-search-criteria` (body `{}`) | The status search's options, including the tender statuses | `tenderStatus`, … |

The statuses offered (2026-12-09): To Be Opened Tenders, Technical Bid Opening,
Technical Evaluation, Financial Bid Opening, Financial Evaluation, AOC,
Retender, Cancelled, Concluded.

An ID the portal does not know answers **HTTP 500** with an `error-details`
body, not 404.

## Calls that need a captcha

### Listings: the first page only

| Call | What it lists |
| --- | --- |
| `POST /activesearch/active-tender-list` | Every tender open for bids |
| `POST /activesearch/active-corrigendum-list` | Recent corrigenda |
| `POST /rightmenu/tender-status-list` | The status search: any tender, open or years closed, by ID, reference, status and date range (back to 2010) |

- Body for the active lists:
  `{"tenderId": null, "tenderTitle": null, "sortingOptionValue": "Published Date", "limit": 50, "offset": 0, "isCountRequest": true, "captcha": "<answer>"}`.
- The status search takes `tenderId`, `tenderRefNo`, `tenderStatusValue` (a
  status name above), `fromDate` and `toDate` (YYYY-MM-DD), the organisation
  and category fields as `null` when unused, plus the same paging fields.
- `limit` must be 10 to 50. `sortingOptionValue` is the option's label or
  `null`; anything else answers "search criteria is not valid".
- The first page needs the captcha and `isCountRequest: true`, and returns the
  total as `tendersCount`. Later pages of the same search, in the same session,
  need neither: send `offset` + 50 and `isCountRequest: false`.
- Rows are in `tenderDetailListDto` (active lists) or `tenderDetailsDto`
  (status search). Each row's `id` is the tender's `workItemId`.
- Without a captcha the first page answers 400 `VALIDATION FAILED`.
- The status search does not return every open tender: on 2026-12-07 it
  missed one the active list had. Look in both before concluding a tender is
  unknown.

### Documents: one captcha per file

1. `POST /download/document/validate` with
   `{"downloadId": "<workItemId>", "docCode": "<code>", "fileName": "<name>", "packetType": "", "captcha": "<answer>"}`
2. then, in the same session, `GET /download/document`, which returns the file.

Work-item and NDA files come only as their section's zip:
`POST /download/downloadZipDocuments/validate` (same body, `fileName` empty),
then `GET /download/document/ZipDocuments`. A document's `docCode` and name come
from `tender-details`.

### The captcha

- `GET /captcha/generate`, in the session opened by `getToken`, returns a PNG of
  6 characters, case-sensitive.
- The answer goes in the request body as `"captcha"`. A wrong answer is a 400
  whose error mentions the captcha, so the client knows to fetch a fresh image
  and retry (up to 8 times per request).
- The archive's solver, a small CNN trained on answers the portal accepted,
  reads 2,000 of 2,000 on a held-out sample. The model and its training set are
  a [release](https://github.com/reclaimchennai/tenders/releases/tag/captcha-model-2026-12-07).

## Identifiers

- A tender is addressed by its **`workItemId`**: 22 characters of base64url
  (for example `z4moxzCgHn9rjsyAut2Yjw`). It is stable and needs no session.
  The archive keeps it in `tenders.work_item_id`.
- The old site's `sp=` token does **not** convert to it. A tender known only by
  its old token is found by Tender ID through the status search (captcha).
- There is no public URL for a single tender on the rebuilt site. The archive's
  pages send readers to the portal's Tender Status search with the ID to enter.

## How this archive uses it

- **Captchas are solved, not bypassed.** The archive answers the same captcha
  a visitor sees, one per listing search and one per document, and keeps every
  answer the portal accepted as training data. It does not look for ways
  around the gate.
- **Load.** Every client spaces its requests (`config.toml [scrape]`). Live
  capture of open tenders runs a few sessions. Backfills share
  `[portal] backfill_sessions` (6) across every process on the host, and all of
  them pause for 10 minutes whenever any session sees the portal struggling: a
  dropped connection, a 5xx or 429, or an answer slower than 10 s
  (`portal_guard.py`). How hard you ask decides whether you get blocked, not
  which address you ask: the portal fell over on 2026-12-07 under a morning's
  catch-up traffic, ours among it.
- **Not found is not "nothing".** A tender the search cannot find is retried a
  week later, never recorded as having no bids or no award.

If you build on this service, please do the same: one request at a time per
session, back off on any error, and prefer this archive's
[API, MCP server and bulk files](https://api.reclaim.city/docs/#tenders) for
anything already captured. That data is the same, and asking us costs the
portal nothing.
