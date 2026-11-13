"""Queries behind /db/map (tender_geo, written by geo.py).

Every figure here is a count of tenders *placed* on the map, at the precision
geo.py could justify, and says so: the page states how many tenders were in
scope, how many were placed, and at which level.
"""

from __future__ import annotations

import json

PRECISIONS = ("building", "street", "ward", "zone", "local_body", "pincode")


def _filters(year_from: int | None, year_to: int | None, org: str | None,
             cat: str | None, firm: str | None = None) -> tuple[str, list]:
    where, params = ["1=1"], []
    if year_from:
        where.append("g.year >= ?")
        params.append(int(year_from))
    if year_to:
        where.append("g.year <= ?")
        params.append(int(year_to))
    if org:
        where.append("g.org = ?")
        params.append(org)
    if cat:
        where.append("g.category = ?")
        params.append(cat)
    if firm:
        # Tenders the firm *bid on*, as the bid record names it (the same
        # match /browse?bidder= makes), whether or not it won.
        where.append("g.tender_id IN (SELECT tender_id FROM tender_bids"
                     " WHERE bidder = ? COLLATE NOCASE)")
        params.append(firm)
    return " AND ".join(where), params


def meta(conn) -> dict:
    try:
        rows = conn.execute(
            "SELECT year, precision, count(*) FROM tender_geo GROUP BY 1, 2").fetchall()
    except Exception:  # noqa: BLE001 - not built yet
        return {"built": False}
    years: dict[int, dict] = {}
    totals = {p: 0 for p in PRECISIONS}
    for y, p, n in rows:
        if y:
            years.setdefault(y, {})[p] = n
        totals[p] = totals.get(p, 0) + n
    orgs = conn.execute("SELECT org, count(*) FROM tender_geo WHERE org IS NOT NULL"
                        " GROUP BY 1 ORDER BY 2 DESC").fetchall()
    cats = conn.execute("SELECT category, count(*) FROM tender_geo WHERE category IS NOT NULL"
                        " GROUP BY 1 ORDER BY 2 DESC").fetchall()
    when = conn.execute("SELECT max(computed_at) FROM tender_geo").fetchone()[0]
    try:
        run = conn.execute("SELECT counts FROM geo_run ORDER BY computed_at DESC LIMIT 1").fetchone()
        scope = json.loads(run[0]).get("scope") if run else None
    except Exception:  # noqa: BLE001
        scope = None
    return {"built": True, "years": {str(k): v for k, v in sorted(years.items())},
            "totals": totals, "placed": sum(totals.values()),
            "orgs": [[o, n] for o, n in orgs], "categories": [[c, n] for c, n in cats],
            "computed_at": when, "scope": scope}


def units(conn, year_from=None, year_to=None, org=None, cat=None, firm=None) -> dict:
    """Per outline: [tenders, stated value, tenders stating a value, of
    which placed by street]. Wards carry street and ward placements;
    corporations, municipal wards and panchayats carry body-level ones;
    pincodes the pincode ones; GCC zones their own."""
    where, params = _filters(year_from, year_to, org, cat, firm)
    out: dict[str, list] = {}
    zones: dict[str, list] = {}
    by_precision = {p: 0 for p in PRECISIONS}
    for unit, pin, zone, precision, n, v, nv in conn.execute(
            f"SELECT g.unit_id, g.pincode, g.zone, g.precision, count(*), sum(g.value),"
            f" count(g.value) FROM tender_geo g WHERE {where}"
            f" GROUP BY 1, 2, 3, 4", params):
        by_precision[precision] = by_precision.get(precision, 0) + n
        if precision == "zone":
            key = zone or "?"
            a = zones.setdefault(key, [0, 0.0, 0, 0])
        elif precision == "pincode":
            a = out.setdefault(f"pin_{pin}", [0, 0.0, 0, 0])
        elif unit:
            a = out.setdefault(unit, [0, 0.0, 0, 0])
        else:
            continue
        a[0] += n
        a[1] += v or 0
        a[2] += nv
        if precision in ("street", "building"):
            a[3] += n
    for a in list(out.values()) + list(zones.values()):
        a[1] = round(a[1])
    return {"units": out, "zones": zones, "by_precision": by_precision,
            "placed": sum(by_precision.values())}


def roads(conn, year_from=None, year_to=None, org=None, cat=None, firm=None) -> dict:
    """The streets tenders were placed on, as GeoJSON lines with a count."""
    where, params = _filters(year_from, year_to, org, cat, firm)
    feats = []
    for rid, name, coords, n, v, uid in conn.execute(
            f"SELECT r.road_id, r.name, r.coords, count(*), sum(g.value), r.unit_id"
            f" FROM tender_geo g JOIN tender_geo_roads x ON x.tender_id = g.tender_id"
            f" JOIN geo_roads r ON r.road_id = x.road_id"
            f" WHERE g.precision = 'street' AND {where} GROUP BY r.road_id", params):
        c = json.loads(coords)
        if len(c) < 2:
            continue
        feats.append({"type": "Feature", "id": rid,
                      "properties": {"id": rid, "n": n, "name": name, "v": round(v or 0),
                                     "u": uid},
                      "geometry": {"type": "LineString", "coordinates": c}})
    return {"type": "FeatureCollection", "features": feats}


def buildings(conn, year_from=None, year_to=None, org=None, cat=None, firm=None) -> dict:
    """The buildings tenders were placed on, as GeoJSON points with a count."""
    where, params = _filters(year_from, year_to, org, cat, firm)
    feats = []
    try:
        rows = conn.execute(
            f"SELECT p.poi_id, p.name, p.cat, p.lat, p.lng, p.unit_id, count(*), sum(g.value)"
            f" FROM tender_geo g JOIN tender_geo_pois x ON x.tender_id = g.tender_id"
            f" JOIN geo_pois p ON p.poi_id = x.poi_id"
            f" WHERE g.precision = 'building' AND {where} GROUP BY p.poi_id", params).fetchall()
    except Exception:  # noqa: BLE001 - map built before buildings existed
        rows = []
    for pid, name, kind, lat, lng, uid, n, v in rows:
        if lat is None or lng is None:
            continue
        feats.append({"type": "Feature", "id": pid,
                      "properties": {"id": pid, "n": n, "name": name, "k": kind, "u": uid,
                                     "v": round(v or 0)},
                      "geometry": {"type": "Point", "coordinates": [lng, lat]}})
    return {"type": "FeatureCollection", "features": feats}


def tenders(conn, *, unit=None, road=None, zone=None, pin=None, poi=None, year_from=None,
            year_to=None, org=None, cat=None, firm=None, offset=0, limit=50) -> dict:
    """The tenders behind one outline, street, zone or pincode, newest first."""
    where, params = _filters(year_from, year_to, org, cat, firm)
    if road is not None:
        join = " JOIN tender_geo_roads x ON x.tender_id = g.tender_id AND x.road_id = ?"
        params = [int(road)] + params
    elif poi is not None:
        join = " JOIN tender_geo_pois x ON x.tender_id = g.tender_id AND x.poi_id = ?"
        params = [int(poi)] + params
    else:
        join = ""
        if unit:
            where += " AND g.unit_id = ? AND g.precision IN ('building', 'street', 'ward', 'local_body')"
            params.append(unit)
        elif zone:
            where += " AND g.precision = 'zone' AND g.zone = ?"
            params.append(zone)
        elif pin:
            where += " AND g.precision = 'pincode' AND g.pincode = ?"
            params.append(pin)
        else:
            return {"total": 0, "rows": []}
    total = conn.execute(f"SELECT count(*) FROM tender_geo g{join} WHERE {where}",
                         params).fetchone()[0]
    rows = conn.execute(
        f"SELECT g.tender_id, t.title, t.published_date, t.tender_value_num, g.org,"
        f" g.precision, g.evidence, t.status, t.awarded_to, g.source, g.source_doc"
        f" FROM tender_geo g{join} JOIN tenders t ON t.tender_id = g.tender_id"
        f" WHERE {where} ORDER BY t.published_date DESC LIMIT ? OFFSET ?",
        params + [int(limit), int(offset)]).fetchall()
    return {"total": total, "rows": [
        {"id": r[0], "title": r[1], "date": (r[2] or "")[:10], "value": r[3], "org": r[4],
         "precision": r[5], "evidence": r[6], "awarded_to": r[8],
         "from_doc": r[9] == "document", "from_list": r[9] == "street_list",
         "doc": r[10]} for r in rows]}
