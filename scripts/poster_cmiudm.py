"""Poster: the seven CMIUDM street packages tendered by GCC Special Projects
on 24 Nov 2026 (notice S.P.D.C.No.B1/02064 & 02065/2026).

Every figure is read from the tenders table at run time. Streets are drawn from
OpenStreetMap (data/geo/cma_roads.geojsons) and clipped to the divisions the
notice names for them, because no tender document states where along a street
the work starts and ends. A street OSM does not carry under the notice's name
is listed as not drawn rather than guessed.

    .venv/bin/python scripts/poster_cmiudm.py [out_dir]
"""
from __future__ import annotations

import html
import json
import math
import re
import sqlite3
import sys
from pathlib import Path

from shapely.geometry import LineString, MultiLineString, Point, Polygon, box, shape
from shapely.ops import linemerge, nearest_points, polygonize, split, unary_union
from shapely.validation import make_valid

ROOT = Path(__file__).resolve().parent.parent
DB = ROOT / "data" / "tenders.db"
ROADS = ROOT / "data" / "geo" / "cma_roads.geojsons"
WARDS = ROOT / "src" / "tenders" / "web" / "static" / "geo" / "gcc_wards.json"
WATER = ROOT / "data" / "posters" / "cmiudm_water_osm.json"   # Overpass, 2026-11-24
FONT = ROOT / "src" / "tenders" / "web" / "static" / "PressStart2P-Regular.woff2"

BUF = 0.0008  # ~85 m: a ward boundary often runs down the street's centre line

# Package colours: literal hex (CLAUDE.md: SVG carries no stylesheet tokens).
COL = {1: "#ff6b6b", 2: "#ffd24a", 3: "#4ade80", 4: "#6ea0ff",
       5: "#f472b6", 6: "#22d3ee", 7: "#fb923c"}

# (label on poster, OSM name, divisions, optional (lat, lon) the piece must be
# near — for generic names like "3rd Cross Street")
PACKAGES = [
    dict(n=1, tid="2026_CoC_729410_1", kind="Smart street", streets=[
        ("Sardar Patel Road", "Sardar Patel Road", [173], None)], junctions=[], missing=[]),
    dict(n=2, tid="2026_CoC_729418_1", kind="Safe school access network", streets=[
        ("2nd Cross St, Gandhi Nagar", "2nd Cross Street", [173], (13.0080, 80.2545)),
        ("3rd Cross St, Gandhi Nagar", "3rd Cross Street", [173], (13.0082, 80.2515)),
        ("Ramachandra Adithanar St", "B. Ramachandra Adithanar Road", [173], None)],
        junctions=[], missing=[]),
    dict(n=3, tid="2026_CoC_730322_1", kind="Footpaths", streets=[
        ("4th Main Extn, Kottur Gardens", "4th Main Road Ext", [170], None),
        ("4th Main Rd, Kottur Gardens", "Kotturpuram 4th Main Road", [170], None),
        ("Elliamman Koil St", "Ellaiamman Koil Street", [170], None),
        # OSM "Link Street": 1 m from a pin on Kottur Garden Link Rd (13.02033 N, 80.24231 E).
        ("Kottur Garden Link Road", "Link Street", [170], (13.0203, 80.2423)),
        ("LDG Road", "LDG Road", [169], None),
        ("Srinagar Colony East Mada St", "East Mada Street", [169], (13.0132, 80.2311))],
        junctions=[], missing=[]),
    dict(n=4, tid="2026_CoC_730337_1", kind="Footpaths and junctions", streets=[
        ("Besant Nagar 2nd Avenue", "Besant Nagar 2nd Avenue", [174], None),
        ("Mahatma Gandhi Road", "Mahatma Gandhi Road", [174, 179], None),
        ("Besant Nagar 4th Avenue", "Besant Nagar 4th Avenue", [174], None),
        # OSM carries 7th Avenue as Annai Velankanni Road: a search record
        # places 7th Avenue at 12.9955 N, 80.2698 E, 4 m from that road.
        ("Besant Nagar 7th Avenue", "Annai Velankanni Road", [179], None),
        ("Indira Nagar 1st Avenue", "Indira Nagar 1st Avenue", [173], None),
        ("Kasthuribai Nagar 3rd Cross St", "Kasturibai Nagar 3rd Cross Street", [173], None),
        ("West Avenue Road", "West Avenue Road", [173], None)],
        junctions=[("Dr Muthulakshmi Salai", "Indira Nagar 2nd Avenue"),
                   ("L.B. Road", "Indira Nagar 2nd Avenue"),
                   ("L.B. Road", "Indira Nagar 1st Avenue"),
                   ("Dr Muthulakshmi Salai", "Indira Nagar 3rd Avenue")],
        missing=[]),
    dict(n=5, tid="2026_CoC_730359_1", kind="Smart street and footpath", streets=[
        ("Wallajah Road", "Wallajah Road", [59, 114], None),
        ("Victoria Hostel Road", "Victoria Hostel Road", [114], None)],
        junctions=[], missing=[]),
    dict(n=6, tid="2026_CoC_730374_1", kind="Footpaths and a junction", streets=[
        ("Chepauk Station Road", "Station Road", [114, 116], (13.0563, 80.2797)),
        ("Bharathi Salai (Pycrofts Rd)", "Bharathi Salai", [114], None)],
        junctions=[("Triplicane High Road", "Bharathi Salai")], missing=[]),
    dict(n=7, tid="2026_CoC_730384_1", kind="Junctions and footpaths", streets=[
        ("Dr Natesan Salai", "Dr Natesan Road", [116, 120, 121], None),
        ("Quaid-e-Millath Road", "Triplicane High Road", [116, 120, 121], None)],
        junctions=[("Besant Road", "Triplicane High Road"),
                   ("Dr Natesan Road", "V.P. Raman Road")],
        missing=[]),
]

# One road carried by OSM under two names along its length.
ALIASES = {"Dr Muthulakshmi Salai": ["Dr Muthulakshmi Salai", "Dr. Muthulakshmi Road"],
           # L.B. Road meets Indira Nagar 1st Avenue at 12.9995 N, 80.2561 E (a
           # public record); OSM names the road through that point Dr
           # Muthulakshmi Salai, so L.B. Road is drawn as that corridor.
           "L.B. Road": ["Dr Muthulakshmi Salai", "Dr. Muthulakshmi Road"],
           # A pin on the V.P. Raman Rd / Dr Natesan Rd junction (13.04698 N,
           # 80.27454 E) is 4 m from the road OSM names Avvai Shanmugam Salai.
           "V.P. Raman Road": ["Avvai Shanmugam Salai"]}

# Map panels: (title, lon0, lat0, lon1, lat1, packages)
PANELS = [
    ("Adyar · Kotturpuram · Besant Nagar · Saidapet", 80.2235, 12.9850, 80.2715, 13.0235, [1, 2, 3, 4]),
    ("Chepauk · Triplicane", 80.2660, 13.0420, 80.2870, 13.0695, [5, 6, 7]),
]


def load_roads(bbox):
    lon0, lat0, lon1, lat1 = bbox
    out = []
    for line in ROADS.open():
        line = line.strip().rstrip(",")
        if not line.startswith("{"):
            continue
        f = json.loads(line)
        g = f["geometry"]
        parts = [g["coordinates"]] if g["type"] == "LineString" else g["coordinates"]
        for p in parts:
            if len(p) > 1 and any(lon0 <= x <= lon1 and lat0 <= y <= lat1 for x, y in p):
                out.append((f["properties"].get("name") or "", f["properties"].get("highway") or "", LineString(p)))
    return out


def load_water(bbox):
    d = json.loads(WATER.read_text())
    frame = box(*bbox)
    polys, lines, coast = [], [], []
    for e in d["elements"]:
        t = e.get("tags", {})
        if e["type"] == "way":
            pts = [(n["lon"], n["lat"]) for n in e.get("geometry", [])]
            if len(pts) < 2:
                continue
            if t.get("natural") == "coastline":
                coast.append(LineString(pts))
            elif t.get("natural") == "water" and pts[0] == pts[-1] and len(pts) > 3:
                polys.append(make_valid(Polygon(pts)))
            elif t.get("waterway") in ("river", "canal"):
                lines.append(LineString(pts))
        elif e["type"] == "relation":
            mem = [LineString([(n["lon"], n["lat"]) for n in m["geometry"]])
                   for m in e.get("members", []) if m.get("role") == "outer" and len(m.get("geometry", [])) > 1]
            polys.extend(polygonize(mem))
    sea = None
    if coast:
        c = linemerge(unary_union(coast))
        try:
            pieces = split(frame, c)
            east = [p for p in pieces.geoms if p.representative_point().x > c.centroid.x]
            sea = max(east, key=lambda p: p.bounds[2]) if east else None
        except Exception:  # noqa: BLE001 - a missing sea is cosmetic
            sea = None
    water = unary_union([p.buffer(0) for p in polys]).intersection(frame) if polys else None
    return water, sea, [l.intersection(frame) for l in lines]


def main(out_dir: Path) -> None:
    conn = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    for p in PACKAGES:
        r = conn.execute("SELECT * FROM tenders WHERE tender_id=?", (p["tid"],)).fetchone()
        p["row"] = dict(r)
        raw = json.loads(r["raw_json"] or "{}")
        p["days"] = raw.get("Period Of Work(Days)")
    rows = [p["row"] for p in PACKAGES]
    total = sum(r["tender_value_num"] for r in rows)
    emd_total = sum(float(re.sub(r"[^\d.]", "", r["emd_raw"])) for r in rows)
    closes = {r["closing_date"] for r in rows}
    opens = {r["opening_date"] for r in rows}
    days = {p["days"] for p in PACKAGES}
    assert len(closes) == 1 and len(opens) == 1 and len(days) == 1, (closes, opens, days)

    wards = {f["properties"]["ward"]: (make_valid(shape(f["geometry"])), f["properties"]["zone"])
             for f in json.loads(WARDS.read_text())["features"]}
    allbox = (min(p[1] for p in PANELS), min(p[2] for p in PANELS),
              max(p[3] for p in PANELS), max(p[4] for p in PANELS))
    roads = load_roads(allbox)
    by_name: dict[str, list[LineString]] = {}
    for name, _hw, g in roads:
        by_name.setdefault(name, []).append(g)

    def clip(osm, wlist, near):
        area = unary_union([wards[w][0] for w in wlist]).buffer(BUF)
        got = []
        for g in by_name.get(osm, []):
            c = g.intersection(area)
            if c.is_empty:
                continue
            if near and c.distance(Point(near[1], near[0])) > 0.003:
                continue
            got.append(c)
        if not got:
            return None
        u = unary_union(got)
        return linemerge(u) if u.geom_type == "MultiLineString" else u

    def km(g):
        lat = 13.03
        if g is None or g.is_empty:
            return 0.0
        segs = g.geoms if hasattr(g, "geoms") else [g]
        tot = 0.0
        for s in segs:
            if s.geom_type != "LineString":
                continue
            cs = list(s.coords)
            for a, b in zip(cs, cs[1:]):
                tot += math.hypot((a[0] - b[0]) * 111.32 * math.cos(math.radians(lat)), (a[1] - b[1]) * 110.57)
        return tot

    for p in PACKAGES:
        p["geoms"] = []
        for label, osm, wl, near in p["streets"]:
            g = clip(osm, wl, near)
            if g is None or g.is_empty:
                raise SystemExit(f"package {p['n']}: {osm} not found in divisions {wl}")
            p["geoms"].append((label, g, km(g)))
        p["jpts"] = []
        for a, b in p["junctions"]:
            ga = unary_union([g for n in ALIASES.get(a, [a]) for g in by_name.get(n, [])])
            gb = unary_union([g for n in ALIASES.get(b, [b]) for g in by_name.get(n, [])])
            pa, pb = nearest_points(ga, gb)
            if pa.distance(pb) > 0.0005:
                raise SystemExit(f"package {p['n']}: {a} and {b} do not meet")
            # A pair of long roads can touch more than once; keep the meeting
            # inside the package's own divisions.
            inter = ga.intersection(gb)
            pts = [g for g in getattr(inter, "geoms", [inter]) if g.geom_type == "Point"] or [pa]
            area = unary_union([wards[w][0] for wl in [s[2] for s in p["streets"]] for w in wl]).buffer(BUF)
            pts = [q for q in pts if area.contains(q)] or pts
            best = pts[0]
            p["jpts"].append((f"{a} / {b}", best))
        print(f"package {p['n']}: " + ", ".join(f"{l} {k:.2f} km" for l, _, k in p["geoms"])
              + (f"; junctions {len(p['jpts'])}" if p["jpts"] else ""))

    W = 1800
    M = 64
    svgs = []
    for i, (title, lon0, lat0, lon1, lat1, pk) in enumerate(PANELS):
        asp = (lon1 - lon0) * math.cos(math.radians((lat0 + lat1) / 2)) / (lat1 - lat0)
        pw = W - 2 * M if i == 0 else 600
        svgs.append((pw, pw / asp, render_panel(title, (lon0, lat0, lon1, lat1), pw, pw / asp, pk, roads, wards)))

    page = build_html(svgs, total, emd_total, rows, closes.pop(), opens.pop(), days.pop())
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "cmiudm_streets_poster.html").write_text(page)
    render_png(out_dir / "cmiudm_streets_poster.html", out_dir / "cmiudm_streets_poster.png", W)
    print("wrote", out_dir / "cmiudm_streets_poster.png")


HW_W = {"motorway": 3.2, "trunk": 3.2, "primary": 2.8, "secondary": 2.3, "tertiary": 1.8,
        "primary_link": 1.4, "secondary_link": 1.2, "residential": 1.0, "unclassified": 1.0,
        "living_street": 0.8, "service": 0.5}


def render_panel(title, bb, pw, ph, pk, roads, wards):
    lon0, lat0, lon1, lat1 = bb
    kx = pw / (lon1 - lon0)
    ky = ph / (lat1 - lat0)
    frame = box(*bb)

    def xy(x, y):
        return (x - lon0) * kx, (lat1 - y) * ky

    def path(g):
        segs = []
        for s in getattr(g, "geoms", [g]):
            if s is None or s.is_empty:
                continue
            if s.geom_type in ("LineString", "LinearRing"):
                cs = [xy(*c) for c in s.coords]
                segs.append("M" + " L".join(f"{a:.1f},{b:.1f}" for a, b in cs))
            elif s.geom_type in ("Polygon",):
                for ring in [s.exterior, *s.interiors]:
                    cs = [xy(*c) for c in ring.coords]
                    segs.append("M" + " L".join(f"{a:.1f},{b:.1f}" for a, b in cs) + "Z")
            elif s.geom_type in ("MultiPolygon", "MultiLineString", "GeometryCollection"):
                segs.append(path(s))
        return " ".join(segs)

    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{pw:.0f}" height="{ph:.0f}" viewBox="0 0 {pw:.1f} {ph:.1f}" data-hot="__HOT__">',
           f'<rect width="{pw:.1f}" height="{ph:.1f}" fill="#11141b"/>']
    water, sea, rivers = load_water(bb)
    if sea is not None:
        out.append(f'<path d="{path(sea)}" fill="#0f2238"/>')
    if water is not None and not water.is_empty:
        out.append(f'<path d="{path(water)}" fill="#13304d" fill-rule="evenodd"/>')
    for r in rivers:
        if not r.is_empty:
            out.append(f'<path d="{path(r)}" fill="none" stroke="#13304d" stroke-width="5" stroke-linecap="round"/>')
    # Divisions the packages name, outlined and numbered.
    named = sorted({w for p in PACKAGES if p["n"] in pk for s in p["streets"] for w in s[2]})
    for w in named:
        g = wards[w][0].intersection(frame)
        if g.is_empty:
            continue
        g = unary_union([q for q in getattr(g, "geoms", [g]) if q.geom_type in ("Polygon", "MultiPolygon")])
        out.append(f'<path d="{path(g.boundary)}" fill="none" stroke="#56607a" stroke-width="1.4" stroke-dasharray="6 5"/>')
    # Background streets.
    for name, hw, g in sorted(roads, key=lambda r: HW_W.get(r[1], 0.6)):
        c = g.intersection(frame)
        if c.is_empty:
            continue
        w = HW_W.get(hw, 0.6)
        col = "#3a4252" if w >= 1.8 else "#2a303c"
        out.append(f'<path d="{path(c)}" fill="none" stroke="{col}" stroke-width="{w * 1.3:.1f}" stroke-linecap="round"/>')
    labels = []
    for p in PACKAGES:
        if p["n"] not in pk:
            continue
        col = COL[p["n"]]
        for label, g, _k in p["geoms"]:
            d = path(g)
            out.append(f'<path d="{d}" fill="none" stroke="#0b0d12" stroke-width="15" stroke-linecap="round" stroke-linejoin="round"/>')
            out.append(f'<path d="{d}" fill="none" stroke="{col}" stroke-width="9" stroke-linecap="round" stroke-linejoin="round"/>')
            labels.append((p["n"], label, g))
        for jl, q in p["jpts"]:
            x, y = xy(q.x, q.y)
            out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="15" fill="#0b0d12" stroke="{col}" stroke-width="6"/>')
            out.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" fill="{col}"/>')
    # Division numbers, placed at a point inside each named division.
    for w in named:
        g = wards[w][0].intersection(frame)
        if g.is_empty:
            continue
        q = g.representative_point()
        x, y = xy(q.x, q.y)
        out.append(f'<text x="{x:.0f}" y="{y:.0f}" class="div">Div {w}</text>')
    out.append("__LABELS__")
    out.append("</svg>")
    svg = "\n".join(out)
    # Labels are placed in the browser (POSTER_JS), which can measure the text:
    # each gets an anchor on its street, and the highlighted lines are passed as
    # sample points so a label avoids sitting on top of a street it names.
    lab = []
    hot = []
    for p in PACKAGES:
        if p["n"] not in pk:
            continue
        for _l, g, _k in p["geoms"]:
            for s_ in getattr(g, "geoms", [g]):
                if s_.geom_type != "LineString":
                    continue
                L = s_.length
                steps = max(2, int(L * kx / 8))
                for i in range(steps + 1):
                    q = s_.interpolate(i / steps, normalized=True)
                    hot.append("%.0f,%.0f" % xy(q.x, q.y))
        for _l, q in p["jpts"]:
            hot.append("%.0f,%.0f" % xy(q.x, q.y))
    for n, label, g in labels:
        segs = [s_ for s_ in getattr(g, "geoms", [g]) if s_.geom_type == "LineString"]
        s_ = max(segs, key=lambda t: t.length)
        mid = s_.interpolate(0.5, normalized=True)
        x, y = xy(mid.x, mid.y)
        lab.append(f'<g class="lbl" data-ax="{x:.1f}" data-ay="{y:.1f}" data-col="{COL[n]}" data-n="{n}">'
                   f'<text class="lab">{html.escape(label)}</text></g>')
    # Scale bar: 500 m.
    m500 = 0.5 / (111.32 * math.cos(math.radians((lat0 + lat1) / 2))) * kx
    sx, sy = pw - m500 - 24, ph - 26
    lab.append(f'<rect x="{sx - 10:.0f}" y="{sy - 26:.0f}" width="{m500 + 20:.0f}" height="40" fill="#0b0d12" opacity=".85"/>')
    lab.append(f'<line x1="{sx:.0f}" y1="{sy:.0f}" x2="{sx + m500:.0f}" y2="{sy:.0f}" stroke="#c8cfdb" stroke-width="3"/>')
    lab.append(f'<text x="{sx + m500 / 2:.0f}" y="{sy - 8:.0f}" class="scale" text-anchor="middle">500 m</text>')
    svg = svg.replace("__LABELS__", "\n".join(lab)).replace("__HOT__", ";".join(hot))
    return title, svg


def inr(v: float) -> str:
    s = f"{int(round(v)):d}"
    head, tail = s[:-3], s[-3:]
    parts = []
    while len(head) > 2:
        parts.insert(0, head[-2:])
        head = head[:-2]
    if head:
        parts.insert(0, head)
    return "₹" + ",".join(parts + [tail]) if parts else "₹" + tail


def when(iso: str) -> str:
    from datetime import datetime
    d = datetime.fromisoformat(iso)
    return d.strftime("%-d %b %Y, %-I:%M %p").replace(":00", "")


def build_html(svgs, total, emd_total, rows, close, open_, days):
    css = FONT.as_uri()
    pk_rows = []
    for p in PACKAGES:
        r = p["row"]
        streets = [s[0] for s in p["streets"]]
        streets += [f"Junction: {a} / {b}" for a, b in p["junctions"]]
        streets += [f"{m} <em>(not on map)</em>" for m in p["missing"]]
        pk_rows.append(f"""<tr>
<td><span class="num" style="background:{COL[p['n']]}">{p['n']}</span></td>
<td><b>{html.escape(p['kind'])}</b> <span class="ref">{html.escape(r['tender_id'])}</span><br><span class="st">{' · '.join(s if '<em>' in s else html.escape(s) for s in streets)}</span></td>
<td class="amt">{inr(r['tender_value_num'])}</td></tr>""")
    fig = [f"""<figure class="map" style="width:{pw:.0f}px"><figcaption>{html.escape(t)}</figcaption>{svg}</figure>"""
           for pw, ph, (t, svg) in svgs]
    crore = total / 1e7
    return f"""<!doctype html><html><head><meta charset="utf-8">
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=block" rel="stylesheet">
<style>
@font-face{{font-family:"Press Start 2P";src:url("{css}") format("woff2")}}
*{{box-sizing:border-box}}
body{{margin:0;background:#0d0f14;color:#e8eaed;font-family:Inter,"Liberation Sans",Arial,sans-serif;width:1800px}}
.wrap{{padding:56px 64px 44px}}
.px{{font-family:"Press Start 2P",monospace}}
.kicker{{font-family:"Press Start 2P",monospace;font-size:17px;color:#fbbf24;letter-spacing:1px;margin:0 0 26px}}
h1{{font-family:"Press Start 2P",monospace;font-size:96px;line-height:1.05;color:#f0b84a;margin:0 0 18px;text-shadow:6px 6px 0 #3a2a08}}
.lede{{font-size:40px;line-height:1.3;font-weight:700;margin:0 0 14px;max-width:1600px}}
.sub{{font-size:25px;color:#9aa3b4;margin:0 0 30px;line-height:1.45}}
.facts{{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:16px;margin:0 0 34px}}
.fact{{min-width:0;background:#151821;border:3px solid #2a2f3b;padding:18px 20px}}
.fact .k{{font-family:"Press Start 2P",monospace;font-size:13px;color:#9aa3b4;margin-bottom:12px}}
.fact .v{{font-size:31px;font-weight:800}}
.row{{display:flex;gap:40px;align-items:flex-start}}
.tbl{{flex:1;min-width:0}}
.map{{margin:0;min-width:0}}
.map figcaption{{font-family:"Press Start 2P",monospace;font-size:16px;color:#cdddff;margin:0 0 12px}}
.map svg{{display:block;border:3px solid #2a2f3b}}
svg .lab{{font:600 21px Inter,"Liberation Sans",Arial,sans-serif;fill:#f2f4f7}}
svg .badge{{font:16px "Press Start 2P",monospace;fill:#0b0d12}}
svg .div{{font:600 19px Inter,"Liberation Sans",Arial,sans-serif;fill:#8590a6;paint-order:stroke;stroke:#11141b;stroke-width:7px}}
svg .scale{{font:600 17px Inter,"Liberation Sans",Arial,sans-serif;fill:#c8cfdb}}
.legend{{font-size:20px;color:#9aa3b4;margin:6px 0 30px}}
.legend i{{display:inline-block;width:34px;height:9px;background:#e8eaed;vertical-align:middle;margin:0 8px 0 0}}
.legend b{{display:inline-block;width:22px;height:22px;border-radius:50%;border:5px solid #e8eaed;vertical-align:middle;margin:0 8px 0 26px}}
.legend s{{display:inline-block;width:34px;border-top:2px dashed #56607a;vertical-align:middle;margin:0 8px 0 26px}}
table{{width:100%;border-collapse:collapse;font-size:23px}}
th{{font-family:"Press Start 2P",monospace;font-size:13px;color:#9aa3b4;text-align:left;font-weight:400;padding:0 14px 14px}}
td{{padding:16px 14px;border-top:2px solid #21262f;vertical-align:top;line-height:1.35}}
td .st{{color:#c2c8d2;font-size:21px}}
td em{{color:#8590a1}}
.num{{display:inline-block;width:46px;height:46px;line-height:48px;text-align:center;color:#0b0d12;font-family:"Press Start 2P",monospace;font-size:20px}}
.amt{{font-weight:800;white-space:nowrap;text-align:right;color:#f0b84a}}
.ref{{font-family:"DejaVu Sans Mono",monospace;font-size:16px;color:#8590a1;white-space:nowrap;margin-left:8px}}
tfoot td{{border-top:3px solid #fbbf24;font-weight:800}}
.foot{{margin-top:30px;font-size:19px;color:#8590a1;line-height:1.55}}
.foot b{{color:#c2c8d2}}
.brand{{display:flex;justify-content:space-between;align-items:center;margin-top:26px;padding-top:22px;border-top:3px solid #2a2f3b}}
.brand .px{{font-size:18px;color:#fbbf24}}
.brand span{{font-size:22px;color:#cdddff;font-weight:600}}
</style></head><body><div class="wrap">
<p class="kicker">GREATER CHENNAI CORPORATION · TENDER NOTICE 24 NOV 2026</p>
<h1>{inr(total)}</h1>
<p class="lede">≈ ₹{crore:.2f} crore estimated for 7 packages of street, footpath and junction redevelopment</p>
<p class="sub">Special Projects Department · “Integrated Neighbourhood Development in Chennai” programme, CMIUDM scheme · Notice S.P.D.C.No.B1/02064 &amp; 02065/2026</p>
<div class="facts">
<div class="fact"><div class="k">BIDS CLOSE</div><div class="v">{when(close)}</div></div>
<div class="fact"><div class="k">BIDS OPEN</div><div class="v">{when(open_)}</div></div>
<div class="fact"><div class="k">WORK PERIOD</div><div class="v">{days} days each</div></div>
<div class="fact"><div class="k">TOTAL EMD</div><div class="v">{inr(emd_total)}</div></div>
</div>
{fig[0]}
<p class="legend"><i></i>Street named in the tender, drawn in full within its division<b></b>Junction<s></s>Division named in the tender</p>
<div class="row">{fig[1]}
<div class="tbl"><table><thead><tr><th>#</th><th>WORK · TENDER ID · STREETS</th><th style="text-align:right">ESTIMATE</th></tr></thead>
<tbody>{''.join(pk_rows)}</tbody>
<tfoot><tr><td></td><td>7 packages · Class-I contractors · two-cover e-tender</td><td class="amt">{inr(total)}</td></tr></tfoot></table></div></div>
<p class="foot"><b>Sources:</b> tntenders.gov.in tender records and GCC notice S.P.D.C.No.B1/02064 &amp; 02065/2026. Estimates include GST.
<b>Map:</b> streets © OpenStreetMap contributors, clipped to the division the notice names for each street. The tender documents do not state where along a street the work begins or ends, so the full length inside that division is shown.
Matched to OpenStreetMap by location pins: Besant Nagar 7th Avenue (OSM: Annai Velankanni Road), L.B. Road (OSM: Dr Muthulakshmi Salai), Kottur Garden Link Road (OSM: Link Street) and V.P. Raman Road (OSM: Avvai Shanmugam Salai).</p>
<div class="brand"><span class="px">RECLAIM CHENNAI</span><span>tenders.reclaimchennai.city/tender/2026_CoC_729410_1</span></div>
</div><script>{POSTER_JS}</script></body></html>"""


POSTER_JS = r"""
document.fonts.ready.then(function () {
  var NS = 'http://www.w3.org/2000/svg';
  function el(n, a) { var e = document.createElementNS(NS, n); for (var k in a) e.setAttribute(k, a[k]); return e; }
  document.querySelectorAll('svg[data-hot]').forEach(function (svg) {
    var W = svg.viewBox.baseVal.width, H = svg.viewBox.baseVal.height;
    var hot = (svg.dataset.hot || '').split(';').filter(Boolean).map(function (p) { return p.split(',').map(Number); });
    var placed = [];
    var lbls = Array.prototype.slice.call(svg.querySelectorAll('g.lbl'));
    lbls.forEach(function (g) {
      var ax = +g.dataset.ax, ay = +g.dataset.ay, col = g.dataset.col, n = g.dataset.n;
      var t = g.querySelector('text');
      var w = t.getComputedTextLength() + 30 + 20, h = 36;
      var best = null;
      [34, 64, 100, 140, 190, 250].forEach(function (r) {
        for (var i = 0; i < 16; i++) {
          var a = i * Math.PI / 8, c = Math.cos(a), s = Math.sin(a);
          var bx = ax + r * c - (c < -0.2 ? w : c > 0.2 ? 0 : w / 2), by = ay + r * s - h / 2;
          if (bx < 8 || by < 8 || bx + w > W - 8 || by + h > H - 52) continue;
          var clash = placed.some(function (b) { return !(bx + w + 8 < b[0] || bx > b[0] + b[2] + 8 || by + h + 8 < b[1] || by > b[1] + b[3] + 8); });
          if (clash) continue;
          var cover = 0;
          hot.forEach(function (p) { if (p[0] > bx - 6 && p[0] < bx + w + 6 && p[1] > by - 6 && p[1] < by + h + 6) cover++; });
          var score = cover * 6 + r / 25;
          if (!best || score < best[0]) best = [score, bx, by];
        }
      });
      if (!best) best = [0, Math.min(Math.max(ax + 20, 8), W - w - 8), Math.min(Math.max(ay - h / 2, 8), H - h - 52)];
      var bx = best[1], by = best[2];
      placed.push([bx, by, w, h]);
      var ex = Math.min(Math.max(ax, bx), bx + w), ey = Math.min(Math.max(ay, by), by + h);
      g.insertBefore(el('line', {x1: ax, y1: ay, x2: ex, y2: ey, stroke: col, 'stroke-width': 2.5}), t);
      g.insertBefore(el('circle', {cx: ax, cy: ay, r: 4, fill: '#0b0d12', stroke: col, 'stroke-width': 2}), t);
      g.insertBefore(el('rect', {x: bx, y: by, width: w, height: h, rx: 3, fill: '#0b0d12', stroke: col, 'stroke-width': 2}), t);
      g.insertBefore(el('rect', {x: bx, y: by, width: 30, height: h, rx: 3, fill: col}), t);
      var b = el('text', {x: bx + 15, y: by + 25, 'class': 'badge', 'text-anchor': 'middle'}); b.textContent = n;
      g.insertBefore(b, t);
      t.setAttribute('x', bx + 40); t.setAttribute('y', by + 25);
    });
  });
  window.__placed = true;
});
"""


def render_png(src: Path, dst: Path, width: int) -> None:
    from playwright.sync_api import sync_playwright
    with sync_playwright() as pw:
        b = pw.chromium.launch()
        pg = b.new_page(viewport={"width": width, "height": 1000}, device_scale_factor=1)
        pg.goto(src.as_uri())
        pg.wait_for_function("window.__placed === true", timeout=30000)
        pg.screenshot(path=str(dst), full_page=True)
        b.close()


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "posters")
