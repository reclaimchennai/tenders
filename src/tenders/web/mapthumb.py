"""Where one tender is, for its own page: the placement geo.py made, in words,
with a small outline map and a link into /db/map.

The map is an inline SVG drawn here from the same simplified outlines the big
map loads (static/geo/cma_units.json), so a tender page costs no map library
and no tile requests. Colours are literal hex, chosen to read on both themes:
SVG carries no stylesheet (CLAUDE.md).
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from urllib.parse import urlencode

UNITS = Path(__file__).parent / "static" / "geo" / "cma_units.json"
W, H = 320, 220
CONTEXT_GROUPS = ("ward", "ulb_ward", "panchayat", "corporation")
CONTEXT_MAX = 220

BODY = {"gcc": "Greater Chennai Corporation", "tambaram": "Tambaram Corporation",
        "avadi": "Avadi Corporation"}
SHORT = {"gcc": "GCC", "tambaram": "Tambaram", "avadi": "Avadi"}

_cache: dict = {"mtime": None}


def _rings(geom: dict) -> list:
    if geom["type"] == "Polygon":
        return list(geom["coordinates"])
    if geom["type"] == "MultiPolygon":
        return [r for poly in geom["coordinates"] for r in poly]
    return []


def _bbox(rings: list) -> tuple[float, float, float, float] | None:
    xs = [p[0] for r in rings for p in r]
    ys = [p[1] for r in rings for p in r]
    return (min(xs), min(ys), max(xs), max(ys)) if xs else None


def _units() -> dict:
    """id -> (properties, rings, bbox), reloaded when the file changes."""
    try:
        mtime = UNITS.stat().st_mtime
    except OSError:
        return {}
    if _cache["mtime"] != mtime:
        data = json.loads(UNITS.read_text())
        out = {}
        for f in data["features"]:
            rings = _rings(f["geometry"])
            bb = _bbox(rings)
            if bb:
                out[f["properties"]["id"]] = (f["properties"], rings, bb)
        _cache.update(mtime=mtime, units=out)
    return _cache["units"]


def _target_ids(units: dict, g: dict) -> list[str]:
    """The outlines that are the tender's place."""
    p = g["precision"]
    if p == "pincode":
        return [f"pin_{g['pincode']}"] if f"pin_{g['pincode']}" in units else []
    if p == "zone":
        return [i for i, (pr, _, _) in units.items()
                if pr["g"] == "ward" and pr.get("b") == "gcc" and pr.get("z") == g["zone"]]
    uid = g.get("unit_id") or ""
    if uid in units:
        return [uid]
    if uid.startswith("ulb:"):   # a municipality the layer has wards for but no outline
        name = uid[4:].lower()
        return [i for i, (pr, _, _) in units.items()
                if pr["g"] == "ulb_ward" and (pr.get("n") or "").lower().startswith(name + " ward")]
    return []


def _frame(bb):
    """Expand a bbox so the target sits in the middle third, keeping aspect."""
    x0, y0, x1, y1 = bb
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    k = math.cos(math.radians(cy))
    w = max((x1 - x0) * k, 0.006) * 2.2
    h = max(y1 - y0, 0.006) * 2.2
    if w / h < W / H:
        w = h * W / H
    else:
        h = w * H / W
    return cx, cy, k, w, h


def svg(units: dict, targets: list[str], roads: list[list], points: list | None = None) -> str | None:
    points = points or []
    if not targets and not points:
        return None
    bbs = [units[t][2] for t in targets] + [(x, y, x, y) for x, y in points]
    bb = (min(b[0] for b in bbs), min(b[1] for b in bbs), max(b[2] for b in bbs), max(b[3] for b in bbs))
    cx, cy, k, w, h = _frame(bb)
    s = W / w
    view = (cx - w / 2 / k, cy - h / 2, cx + w / 2 / k, cy + h / 2)

    def path(rings) -> str:
        out = []
        for r in rings:
            pts, last = [], None
            for lon, lat in ((p[0], p[1]) for p in r):
                q = (round((lon - cx) * k * s + W / 2), round((cy - lat) * s + H / 2))
                # Whole pixels, and a point at least 2px from the last: the
                # page shows 320px, and finer detail only adds bytes.
                if last is None or abs(q[0] - last[0]) + abs(q[1] - last[1]) >= 2:
                    pts.append(q)
                    last = q
            if len(pts) > 2:
                out.append("M" + "L".join(f"{x},{y}" for x, y in pts) + "Z")
        return "".join(out)

    def line(coords) -> str:
        pts = [(round((c[0] - cx) * k * s + W / 2), round((cy - c[1]) * s + H / 2)) for c in coords]
        return "M" + "L".join(f"{x},{y}" for x, y in pts) if len(pts) > 1 else ""

    tset = set(targets)
    context, bodies = [], []
    for uid, (pr, rings, b) in units.items():
        if uid in tset or pr["g"] not in CONTEXT_GROUPS:
            continue
        if b[2] < view[0] or b[0] > view[2] or b[3] < view[1] or b[1] > view[3]:
            continue
        (bodies if pr["g"] == "corporation" else context).append(rings)
        if len(context) >= CONTEXT_MAX:
            break
    parts = [f'<svg class="where-map" viewBox="0 0 {W} {H}" role="img" '
             f'aria-label="Outline map of where this tender is placed" '
             f'xmlns="http://www.w3.org/2000/svg">']
    if context:
        parts.append(f'<path d="{"".join(path(r) for r in context)}" fill="none" '
                     f'stroke="#a8998a" stroke-width="0.6" stroke-opacity="0.8"/>')
    if bodies:
        parts.append(f'<path d="{"".join(path(r) for r in bodies)}" fill="none" '
                     f'stroke="#7d6f62" stroke-width="1.4"/>')
    if targets:
        parts.append(f'<path d="{"".join(path(units[t][1]) for t in targets)}" fill="#cf7f5c" '
                     f'fill-opacity="{0.2 if points else 0.45}" stroke="#b95a44" stroke-width="1.6" '
                     f'fill-rule="evenodd"/>')
    if roads:
        d = "".join(line(c) for c in roads)
        parts.append(f'<path d="{d}" fill="none" stroke="#2f6bff" stroke-width="3" '
                     f'stroke-linecap="round" stroke-linejoin="round"/>')
    for x, y in points:
        cxp, cyp = round((x - cx) * k * s + W / 2), round((cy - y) * s + H / 2)
        parts.append(f'<circle cx="{cxp}" cy="{cyp}" r="6" fill="#7b2fa0" stroke="#ffffff" '
                     f'stroke-width="2"/>')
    parts.append("</svg>")
    return "".join(parts)


def _describe(units: dict, g: dict) -> str:
    p, body = g["precision"], g.get("body") or ""
    uid = g.get("unit_id") or ""
    pr = units[uid][0] if uid in units else {}
    if p in ("street", "ward", "building"):
        if pr.get("g") == "ward":
            where = f"{SHORT.get(pr.get('b'), pr.get('b') or '')} ward {pr.get('w')}"
            if pr.get("z"):
                where += f", zone {pr['z']}"
        else:
            where = pr.get("n") or uid
        return where
    if p == "zone":
        return f"GCC zone {g.get('zone')}"
    if p == "local_body":
        if pr.get("g") == "panchayat":
            return f"{pr.get('n')} village panchayat" + (f", {pr['d']}" if pr.get("d") else "")
        return BODY.get(uid) or pr.get("n") or (uid[4:] if uid.startswith("ulb:") else uid) or body
    return f"Pincode {g.get('pincode')}"


def place(conn, tender_id: str) -> dict | None:
    """What the tender page shows under "Where". None when geo.py did not
    place the tender (outside the CMA, or nothing in its record to go on)."""
    try:
        row = conn.execute("SELECT * FROM tender_geo WHERE tender_id=?", (tender_id,)).fetchone()
    except Exception:  # noqa: BLE001 - map not built on this database
        return None
    if not row:
        return None
    g = dict(row)
    units = _units()
    p = g["precision"]
    roads, names, pois = [], [], []
    if p == "building":
        try:
            pois = [dict(r) for r in conn.execute(
                "SELECT p.poi_id, p.name, p.cat, p.lat, p.lng FROM tender_geo_pois x JOIN geo_pois p"
                " ON p.poi_id = x.poi_id WHERE x.tender_id = ?", (tender_id,))]
        except Exception:  # noqa: BLE001
            pois = []
    if p in ("street", "building"):
        for name, coords in conn.execute(
                "SELECT r.name, r.coords FROM tender_geo_roads x JOIN geo_roads r"
                " ON r.road_id = x.road_id WHERE x.tender_id = ?", (tender_id,)):
            roads.append(json.loads(coords))
            if name and name not in names:
                names.append(name)
    # The selection on /db/map that holds this tender, and how many others it holds.
    if p == "building" and pois:
        sel = {"poi": pois[0]["poi_id"]}
        n = conn.execute("SELECT count(*) FROM tender_geo_pois WHERE poi_id=?",
                         (pois[0]["poi_id"],)).fetchone()[0]
    elif p in ("street", "ward", "local_body", "building") and g.get("unit_id"):
        sel = {"unit": g["unit_id"]}
        n = conn.execute("SELECT count(*) FROM tender_geo WHERE unit_id=?"
                         " AND precision IN ('building','street','ward','local_body')",
                         (g["unit_id"],)).fetchone()[0]
    elif p == "zone":
        sel = {"zone": g["zone"]}
        n = conn.execute("SELECT count(*) FROM tender_geo WHERE precision='zone' AND zone=?",
                         (g["zone"],)).fetchone()[0]
    elif p == "pincode":
        sel = {"pin": g["pincode"]}
        n = conn.execute("SELECT count(*) FROM tender_geo WHERE precision='pincode' AND pincode=?",
                         (g["pincode"],)).fetchone()[0]
    else:
        sel, n = None, 0
    doc = None
    if g.get("source") == "document" and g.get("source_doc"):
        r = conn.execute("SELECT id, filename FROM documents WHERE id=?", (g["source_doc"],)).fetchone()
        doc = {"id": r[0], "filename": r[1]} if r else None
    return {"precision": p, "where": _describe(units, g), "evidence": g.get("evidence"),
            "streets": names, "buildings": [b["name"] for b in pois],
            "from_doc": g.get("source") == "document", "from_list": g.get("source") == "street_list",
            "doc": doc, "quote": g.get("quote"),
            "svg": svg(units, _target_ids(units, g), roads,
                       [(b["lng"], b["lat"]) for b in pois if b["lat"] is not None]),
            "map_url": "/db/map?" + urlencode(sel) if sel else "/db/map",
            "others": max(n - 1, 0), "multi_ward": "," in (g.get("ward") or "")}
