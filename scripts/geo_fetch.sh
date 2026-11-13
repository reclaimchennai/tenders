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
#   cma_pois_pt.geojsonl / cma_pois_poly.geojsonl
#                           named OSM facilities in the CMA box, cut on raw by
#                           ogr2ogr from ~/data/osm/southern-zone-latest.osm.pbf.
#   cma_places.geojson      OSM locality names in the CMA box (raw:~/data/osm/
#                           places-south.geojson).
#   tngis/*.geojson         TNGIS facility layers: python scripts/tngis_fetch.py
#   tnurban/*.json          every council's ward street lists from TN Urban e-Pay:
#                           scripts/tnurban_streets.py (~2 h, resumable; delete a
#                           council's file to fetch it again)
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
ssh -o BatchMode=yes parag@raw 'cd /tmp && PBF=~/data/osm/southern-zone-latest.osm.pbf &&
  rm -f cma_pois_pt.geojsonl cma_pois_poly.geojsonl &&
  ogr2ogr -f GeoJSONSeq cma_pois_pt.geojsonl "$PBF" points -spat 79.6 12.45 80.4 13.45 \
    -where "name IS NOT NULL AND other_tags IS NOT NULL AND (other_tags LIKE '"'"'%\"amenity\"%'"'"' OR other_tags LIKE '"'"'%\"leisure\"%'"'"' OR other_tags LIKE '"'"'%\"healthcare\"%'"'"' OR other_tags LIKE '"'"'%\"building\"%'"'"')" &&
  ogr2ogr -f GeoJSONSeq cma_pois_poly.geojsonl "$PBF" multipolygons -spat 79.6 12.45 80.4 13.45 \
    -where "name IS NOT NULL AND (amenity IS NOT NULL OR leisure IS NOT NULL OR building IS NOT NULL OR landuse='"'"'cemetery'"'"')"'
scp -q -o BatchMode=yes parag@raw:/tmp/cma_pois_pt.geojsonl parag@raw:/tmp/cma_pois_poly.geojsonl data/geo/
scp -q -o BatchMode=yes parag@raw:data/osm/places-south.geojson /tmp/places-south.geojson
python3 - <<'PY'
import json
d = json.load(open("/tmp/places-south.geojson"))
keep = [{"type": "Feature", "properties": {"name": f["properties"]["name"], "place": f["properties"].get("place")},
         "geometry": {"type": "Point", "coordinates": [round(c, 5) for c in f["geometry"]["coordinates"][:2]]}}
        for f in d["features"] if f["properties"].get("name")
        and 79.6 <= f["geometry"]["coordinates"][0] <= 80.4 and 12.45 <= f["geometry"]["coordinates"][1] <= 13.45]
json.dump({"type": "FeatureCollection", "features": keep}, open("data/geo/cma_places.geojson", "w"))
PY
python3 scripts/tngis_fetch.py
.venv/bin/python scripts/tnurban_streets.py
ls -la data/geo
