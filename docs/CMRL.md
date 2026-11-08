# Chennai Metro Rail (CMRL)

CMRL does not publish on tntenders.gov.in. Two sources cover it, read by the
`tenders-cmrl` timer every six hours.

## The central portal (`cppp.py`)

eprocure.gov.in/eprocure/app runs the same GePNIC software as tntenders, and
the same modules capture it, given a configuration whose host is
eprocure.gov.in (`cppp.config`):

| Stage | Module | When |
|---|---|---|
| Listing | `parse_listing.parse_org_tree` / `parse_tender_list` | every run; the organisation is found by name, its link is session-bound |
| Detail page, corrigendum history, documents | `pipeline.fetch_and_store_detail(download=True)` | every 20 h while listed or closed within 60 days |
| Stage summary, its documents, comparative chart | `stage_summary._fetch_one` / `_store_result` | after closing: 2-daily for 120 days, then fortnightly, until an award |
| Award (AOC) | `enrich_awards.probe_tender` | after closing, weekly until found |

The document captcha is solved once per session by `download_docs`, as on
tntenders. Documents stop at the backfill disk floor: one tender's drawings
are 150 MB and more.

**The fence.** No tntenders work queue filters on `source`. Each selects rows
with `tenders.detail_url` or `tenders.sp_token` set and rebuilds a
tntenders.gov.in URL from them. A CPPP row therefore keeps both NULL, and
`source='cppp'`; its links live in `cppp_tenders` (`detail_url`,
`sp_token`). `cppp._fence` re-applies this after every step, and
`pipeline._apply_fields` keeps `source='cppp'` (it turns CSV rows into
`scraped`). **A new job that queues on `tenders` must keep CPPP rows out** —
by requiring one of those two columns, or `source <> 'cppp'`.

URLs built for a portal use `cfg.app_path` (`/nicgep/app` or
`/eprocure/app`), never a literal path. The web app reads the portal from
`source` (`app._portal`).

**Closed tenders** come from the Tender Status search (`cppp.history`): its
Search Criteria II needs only an organisation, so one search (one captcha) per
organisation lists every tender the portal still holds, paged in-session. Both
of CMRL's portal organisations are walked ("Chennai Metro Rail Limited" and
"... - ADB Tenders"), once a day. Rows are recorded through the same fenced
`record`, not as listed, so each gets one detail read; stages and awards are
re-read for two years after closing and once for anything older. The
documents of long-closed tenders are mostly gone from the portal; the detail
page still gives dates, value, EMD and the document list, and the stage and
award pages their own files.

## chennaimetrorail.org (`cmrl.py`)

- **Notices** (`cmrl_nit`, `cmrl_nit_docs`): a WordPress post type `nit` in two
  department trees, Project and O & M. The REST API (`/wp-json/wp/v2/nit`)
  lists the posts with their department and no body; each department's listing
  page has the dates and PDFs, one card per post whose collapse id is the post
  id, grouped under headings (NIT Tender, Corrigendum, Addendum, Pre Bid, ...).
  PDFs are kept under `data/docs/cmrl/<post id>/` (so R2 has them) and served at
  `/cmrl/doc/<post id>/<seq>`. A post the website takes down is kept and marked
  `gone_at`.
- **Awards** (`cmrl_awards`): /awarded-tenders/ (one table) and
  /archive-awarded-tenders/ (five, in three layouts). Each table's date order
  is read from its own rows (2023's are month first, `1/25/2023`; the rest day
  first). "Rs. 152 Crores" is scaled. Rows keep their cells as printed
  (`raw_json`); a row without a date on the page has none here.
- **Matching**: a notice or award is tied to a CPPP tender by reference number,
  compared with spaces and case set aside; a CPPP tender id printed in the row
  wins. Shown on the tender page under "On chennaimetrorail.org".
