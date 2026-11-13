# The tender map (`/db/map`)

`geo.py` places each tender in scope (a work pincode in the CMA, or issued by
GCC, Tambaram, Avadi or a municipality in the ward layer) at the finest level
its own record supports, and records which (`tender_geo.precision`) and the
words it read (`evidence`). `web/mapdata.py` serves counts; `static/tendermap.js`
draws them. Run daily by `tenders-geo.timer`; layers in `data/geo`, fetched by
`scripts/geo_fetch.sh` (provenance there).

| precision | rule |
|---|---|
| building | a facility named in the record, inside the area the record gives (`geo_poi.py`): by its own name beside its kind, numbers agreeing, a locality-only name touching its kind; or by its kind on a street the record names when exactly one such building is within 60 m of it. Same name at two sites > 300 m apart: not used. "to X Hospital Jn": not used. TNGIS layers first (`data/geo/tngis`), then OSM. |
| street | a street in the title (or the documents, below), found on the road layers *inside the area the record gives*. Chennai street layer first, OSM for a name it lacks. Exact, then `loose_key` (spaces, aspirates, doubled letters, kovil/koil), then fuzzy word by word with numbers exact, then the one road whose name is the tender's with a locality in front. A leading locality may be dropped ("Sembium Redhills Road"); nothing else is. A bare "2nd Main Road"/"North Mada Street" only from a title, only inside one ward. A name that is two streets in the area (pieces > 350 m apart, > 1.5 km for a Salai/High/Main Road) is not used. Across a whole body or pincode only a name that is one street in the whole CMA. |
| ward | "Div-64", "Ward No 63", "dn-112" for the corporation that issued it; GCC: trusted only if a printed zone agrees (zone ranges in `zones.geojson`). Municipal wards only from 2022 (the 2022 delimitation). |
| zone | GCC zone printed with no ward. A zone contradicting the ward beside it places to neither. |
| local_body | the corporation, municipality (`ulb:<name>` when the layer has its wards but no outline) or village panchayat (the name before "Panchayat", not "Panchayat Union"). Tambaram/Avadi *Municipality* tenders from before 2022 always here: their ward numbers are the old scheme's (0 of 58 agree with the council's street list); from 2022 the label lingered on the portal but the numbers are the corporation's (157 of 229 agree, as for corporation-labelled tenders, 326 of 493). Avadi's tenders all carry "Municipality": 158 of 334 agree from 2022, 51 of 183 before. The list is not used to overrule a stated ward: it files a trunk road (CTH Road) under the wards its properties are in, and one of several same-name colony streets (TNHB 17th Street). |
| pincode | the work pincode entered on the portal. Often the office's. Off by default on the map. |

Baseline on the first run (2026-11-09): 160,037 in scope; street 13%, ward
23%, zone 4%, local body 19%, pincode only 41%.

GCC wards are drawn on the 2022 delimitation for every year; the page says so.

Documents (`geo_text.py`), read when the title gives no street or building,
and never for a pincode-only tender (its documents name the office's street):
work statements after "Name of the work", "Sub:", "Estimate for"..., and road
lists ("List of roads" with a Dn/Zone column, which narrows the wards). Rows say
`source='document'`, `source_doc`, `quote`. Filters, each from a real miss:
a descriptive title's statement must share two words with it (a polling-booth
file held a drain slab's statement); a statement naming other wards is another
work's; a road a list puts in the wrong ward (2026_CoC_722008_1's Rangarajapuram
Main Road is ward 132 on the 2022 outlines, "134" in the list) is looked for
again in the title's area. `geo_doc_passages` caches each document's passages;
`refresh_passages` reads new text within a budget each run.

Street lists (`geo_streetlist.py`, `scripts/tnurban_streets.py` →
`data/geo/tnurban/<org>.json`): every ward's streets for all ~170 corporations
and municipalities on TN Urban e-Pay (not GCC, not town panchayats). Used where a
Tambaram/Avadi/municipality tender names a street but no usable ward: the wards
the list gives (≤ 2 per street, ≤ 3 in all) become the area, `source =
'street_list'`. Road codes `\d{3}(\d{3})R\d{3,4}` ("009004R0265") give the ward
directly. For a council that has a list, a street is *not* looked for across the
whole council: `scripts/validate_streetlists.py` found that one in five
road-layer names that looked unique in Tambaram was a same-name street wards
away from where the council lists it. The same script compares ward counts with
the outline layer and reports how many listed streets lie in their listed ward.

Validation on 2026-11-13 (the ten councils with wards in the outline layer):
ward counts agree for all ten (Tambaram 70, Avadi 48, Kancheepuram 51,
Chengalpattu 33, Kundrathur 30, Mangadu 27, Ponneri 27, Poonamallee 21,
Maraimalai Nagar 21, Thiruthani 21; the lists also carry "WARD-OOB", "WAY
SIDE", "GOVT", which are not wards). Of 576 listed streets the road layer has
under a name unique in the council, 402 (70%) lie in or within 100 m of their
listed ward; 22 more within 500 m (boundary); 152 are farther, mostly same-name
streets in other wards (Avadi 41%, where OSM names few streets; Kancheepuram
94%). The numbering is consistent; whole-council name matching is what is not.
Ward names vary by council: "WARD-01", "WD-01", "WARD 1".

A street or building found inside a whole body, zone or pincode sets `unit_id`
to the ward it stands in (2022 outlines), so the ward shown can differ from an
old-scheme ward number in the title.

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
