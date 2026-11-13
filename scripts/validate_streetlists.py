"""Check the councils' street lists (data/geo/tnurban) against the map's own
layers, and the layers against them.

1. Councils: every CMA corporation and municipality in the ward layer should
   have a street list, with the same number of wards.
2. Streets: for each street a council lists in ward N that the road layer has
   (by name, inside the council), is the road in ward N's outline (within
   100 m)? A low share means the outlines and the council disagree.

    python scripts/validate_streetlists.py [> report.txt]
"""

from __future__ import annotations

import collections
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from tenders import geo  # noqa: E402


def main() -> int:
    L = geo.Layers()
    sl = L.streetlist
    print(f"street lists read: {len(sl.councils)} councils in the CMA's layers")

    # 1. councils and ward counts
    layer_wards = {"tambaram": sum(1 for (b, _) in L.ward_of if b == "tambaram"),
                   "avadi": sum(1 for (b, _) in L.ward_of if b == "avadi")}
    for k, u in L.ulb_units.items():
        if u["wards"]:
            layer_wards[k] = len(u["wards"])
    print("\ncouncil                          layer wards  list wards")
    missing = []
    for k, n in sorted(layer_wards.items()):
        c = sl.councils.get(k)
        name = (c or {}).get("name") or (L.ulb_units.get(k) or {}).get("name") or k
        if not c:
            missing.append(name)
            continue
        flag = "" if c["wards"] == n else "   <-- differs"
        print(f"{name[:32]:32} {n:11} {c['wards']:11}{flag}")
    print(f"\nno street list (town panchayats are not on TN Urban e-Pay): {len(missing)}")
    for m in missing:
        print("  ", m)

    # 2. streets inside their listed ward
    print("\ncouncil                          streets found  in listed ward  share")
    tot = collections.Counter()
    for body, where in sorted(sl.where.items()):
        if body not in layer_wards:
            continue
        if body in ("tambaram", "avadi"):
            units = {w: L.ward_of[(body, w)] for (b, w) in L.ward_of if b == body}
            whole = [L.body_unit.get(body)]
        else:
            units = dict(L.ulb_units[body]["wards"])
            whole = [L.ulb_units[body]["whole"] or f"ulb:{L.ulb_units[body]['name']}"]
        pools, loose = geo._pools(L, [u for u in whole if u])
        found = inside = 0
        for key, wards in where.items():
            if geo.generic_name(key) or len(wards) != 1:
                continue
            hit = None
            for src in ("chennai", "osm"):
                hit = (pools.get(src) or {}).get(key) or (loose.get(src) or {}).get(geo.loose_key(key))
                if hit:
                    break
            if not hit or not geo._one_place(L, hit, key):
                continue
            w = next(iter(wards))
            if w not in units:
                continue
            found += 1
            wg = L.units[units[w]]["geom"]
            d = min(wg.distance(L.road_geom[i]) for i in hit) * 111_000
            if d <= 100:
                inside += 1
            else:
                tot["off_500" if d <= 500 else "off_2000" if d <= 2000 else "off_far"] += 1
        tot["found"] += found
        tot["inside"] += inside
        name = sl.councils[body]["name"]
        share = f"{100 * inside / found:5.1f}%" if found else "   -"
        print(f"{name[:32]:32} {found:13} {inside:15}  {share}")
    if tot["found"] - tot["inside"]:
        print(f"off by: up to 500 m {tot['off_500']}, 500 m - 2 km {tot['off_2000']}, "
              f"farther {tot['off_far']}")
    if tot["found"]:
        print(f"\nall: {tot['inside']} of {tot['found']} streets lie in (or within 100 m of) the ward "
              f"their council lists them in ({100 * tot['inside'] / tot['found']:.1f}%)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
