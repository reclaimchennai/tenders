"""Copy the TNGIS facility layers the tender map places buildings with into
data/geo/tngis/<layer>.geojson (geo.py reads them there).

Source: the Tamil Nadu GIS open GeoServer, https://tngis.tn.gov.in/tngismaps/wfs
(unauthenticated WFS; layer names from GetCapabilities). Only features inside
the Chennai Metropolitan Area's box are kept. Several published layers fail on
the server ("database does not exist"); the ones below answered on 2026-11-13.

    python scripts/tngis_fetch.py            # all layers, ~2 minutes
"""

from __future__ import annotations

import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

WFS = "https://tngis.tn.gov.in/tngismaps/wfs"
BBOX = "12.45,79.6,13.45,80.4,urn:ogc:def:crs:EPSG::4326"   # lat/lon order for WFS 2.0
PAGE = 5000

# Kept in step with geo.TNGIS_LAYERS (the order there fixes the poi ids).
LAYERS = [
    "generic_viewer:gcc_schools", "generic_viewer:schools", "generic_viewer:all_health_facilities",
    "generic_viewer:phc", "generic_viewer:gcc_parks", "tngis_basemap:basemap_playground",
    "Pm_Gati_Sakthi:gcc_community_hall", "generic_viewer:burial_ground",
    "generic_viewer:gcc_amma_unavagam", "generic_viewer:gcc_toilets",
    "generic_viewer:gcc_bus_shelters", "Pm_Gati_Sakthi:gcc_shopping_complex",
    "Pm_Gati_Sakthi:gcc_office_buildings", "generic_viewer:gcc_ward_office",
    "generic_viewer:gcc_zone_office", "generic_viewer:anganwadi_centres",
    "generic_viewer:stadiums", "tnrd:tnrd_facilities", "generic_viewer:village_panchayat_office",
    "generic_viewer:police_stations", "generic_viewer:fire_stations",
]


def fetch(layer: str) -> list[dict]:
    feats, start = [], 0
    while True:
        q = {"service": "WFS", "version": "2.0.0", "request": "GetFeature", "typeNames": layer,
             "outputFormat": "application/json", "srsName": "EPSG:4326", "bbox": BBOX,
             "count": PAGE}
        if start:   # some layers refuse startIndex at all; ask for it only to page
            q["startIndex"] = start
        for attempt in range(3):
            try:
                with urllib.request.urlopen(f"{WFS}?{urllib.parse.urlencode(q)}", timeout=300) as r:
                    d = json.load(r)
                break
            except Exception:  # noqa: BLE001 - retried, then raised
                if attempt == 2:
                    raise
                time.sleep(5)
        page = d.get("features") or []
        feats.extend(page)
        if len(page) < PAGE:
            return feats
        start += PAGE


def main() -> int:
    out = Path(__file__).resolve().parent.parent / "data" / "geo" / "tngis"
    out.mkdir(parents=True, exist_ok=True)
    bad = 0
    for layer in LAYERS:
        try:
            feats = fetch(layer)
        except Exception as exc:  # noqa: BLE001 - one layer, not the set
            print(f"{layer}: FAILED {exc}", file=sys.stderr)
            bad += 1
            continue
        (out / f"{layer.split(':')[1]}.geojson").write_text(
            json.dumps({"type": "FeatureCollection", "layer": layer, "features": feats}))
        print(f"{layer}: {len(feats)}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
