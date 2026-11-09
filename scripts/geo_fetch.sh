#!/usr/bin/env bash
# Copy the map layers from raw into data/geo (geo.py reads them there).
#
#   zones.geojson           raw:~/projects/chennai-eo/zones/zones.geojson
#                           2022 CMA, GCC/Tambaram/Avadi and their 318 wards,
#                           251 municipal wards, 1,275 village panchayats.
#                           Built by chennai-eo/build_zones.py; sources in its
#                           README (the-shapefile-project, TNGIS PM Gati Shakti).
#   chennai_roads.geojson   raw:~/projects/geo-api/data/roads.geojson
#                           the police locator's Chennai street layer, 100,064
#                           named segments, GCC only.
#   cma_roads.geojsons      raw:~/projects/transitday/raw/cma_roads.geojsons
#                           OpenStreetMap roads across the CMA, one per line.
#   Chennai_streets.csv     raw:~/projects/covid19/repo/chennai_data/
#                           GCC's street list (zone, ward, area, locality).
#   pincodes_chennai.geojson  India Post outlines (raw:~/projects/tds/data/
#                           india_pincode_boundaries.geojson), 600-603 and 631.
#
# Then: python -c "from tenders import geo; geo.export_units(); geo.run()"
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p data/geo
R=parag@raw:projects
scp -q -o BatchMode=yes "$R/chennai-eo/zones/zones.geojson" "$R/geo-api/data/roads.geojson" \
    "$R/transitday/raw/cma_roads.geojsons" "$R/covid19/repo/chennai_data/Chennai_streets.csv" data/geo/
mv data/geo/roads.geojson data/geo/chennai_roads.geojson
ssh -o BatchMode=yes parag@raw 'python3 - <<PY
import json
d=json.load(open("projects/tds/data/india_pincode_boundaries.geojson"))
keep=[f for f in d["features"] if str(f["properties"].get("pincode","")).startswith(("600","601","602","603","631"))]
json.dump({"type":"FeatureCollection","features":keep}, open("/tmp/pincodes_chennai.geojson","w"))
PY'
scp -q -o BatchMode=yes parag@raw:/tmp/pincodes_chennai.geojson data/geo/
ls -la data/geo
