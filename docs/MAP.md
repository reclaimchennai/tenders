# The tender map (`/db/map`)

`geo.py` places each tender in scope (a work pincode in the CMA, or issued by
GCC, Tambaram, Avadi or a municipality in the ward layer) at the finest level
its own record supports, and records which (`tender_geo.precision`) and the
words it read (`evidence`). `web/mapdata.py` serves counts; `static/tendermap.js`
draws them. Run daily by `tenders-geo.timer`; layers in `data/geo`, fetched by
`scripts/geo_fetch.sh` (provenance there).

| precision | rule |
|---|---|
| street | a street in the title, found on the road layers *inside the ward or zone the title gives*. Chennai street layer first, OSM for a name it lacks. Fuzzy only word by word, numbers exact. |
| ward | "Div-64", "Ward No 63", "dn-112" for the corporation that issued it; GCC: trusted only if a printed zone agrees (zone ranges in `zones.geojson`). Municipal wards only from 2022 (the 2022 delimitation). |
| zone | GCC zone printed with no ward. A zone contradicting the ward beside it places to neither. |
| local_body | the corporation, municipality (`ulb:<name>` when the layer has its wards but no outline) or village panchayat (the name before "Panchayat", not "Panchayat Union"). Tambaram/Avadi *Municipality* tenders always here: their ward numbers are the old scheme's. |
| pincode | the work pincode entered on the portal. Often the office's. Off by default on the map. |

Baseline on the first run (2026-11-09): 160,037 in scope; street 13%, ward
23%, zone 4%, local body 19%, pincode only 41%.

GCC wards are drawn on the 2022 delimitation for every year; the page says so.

Traps:
- `data/geo` is not in git (it is under `data/`). Tests (`tests/test_geo.py`)
  use synthetic layers.
- Road geometries can carry a third coordinate; a few ward outlines are
  invalid and are repaired with `buffer(0)` at load.
- The outline file is versioned by its own mtime (`geo_v`), not `js_v`.

## Features on top of the placements

- **Tender page "Where"** (`web/mapthumb.py`): the placement in words, the
  evidence, and an inline SVG drawn from `cma_units.json` (whole pixels, 2px
  decimation; 15–50 KB). Links to the selection on `/db/map` that holds the
  tender, with how many others it holds. A pincode placement says it is often
  the office's. Failure is logged and the section dropped, never a 500.
- **Address = state** on `/db/map`: `from`, `to`, `org`, `cat`, `firm`,
  `metric`, and one of `unit` / `road` / `zone` / `pin`. A selection from the
  address is listed and zoomed to.
- **Find a place**: every outline, GCC zone, outline-less municipality and each
  street in the current selection (one entry per street name per ward).
- **Play year by year**: fetches every year in the chosen range first and colours
  all of them on one scale set by the busiest year; restores the range after.
- **Bidder** (`firm`): tenders the firm *bid on* per `tender_bids.bidder`
  (NOCASE, the same match as `/browse?bidder=`), linked from that browse page.
  Spelling variants of one firm are not merged (data rules).
