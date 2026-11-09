"""Placing tenders on the map of the Chennai Metropolitan Area.

Each tender gets the finest place its own record supports, and says which:

| precision     | from                                                        |
|---------------|-------------------------------------------------------------|
| `street`      | a street or road named in the title, matched to the road     |
|               | network inside the ward (or zone) the title also names       |
| `ward`        | "Div-64", "Ward No 63", "dn-112": the ward of the body that  |
|               | issued it (GCC, Tambaram or Avadi corporation)               |
| `zone`        | "Zone-6", or the zone office in the organisation chain       |
| `local_body`  | the municipality, corporation or village panchayat itself    |
| `pincode`     | the work pincode the department entered on the portal        |

Nothing is guessed past that. A street name without a ward or zone around it
is not placed at street level: "Gandhi Street" is in dozens of wards. A ward
number is trusted only when the zone printed beside it agrees with the ward
(GCC zone VI is wards 64 to 78), and only for the body whose ward scheme it
is: a "MAWS||Tambaram Municipality" tender's ward 32 is the old
municipality's, not the corporation's ward 32, so it is placed at the body.

Layers (data/geo, copied from raw by scripts/geo_fetch.sh, provenance there):
- zones.geojson: chennai-eo's units. The 2022 CMA (5,977 km2); GCC, Tambaram
  and Avadi corporations; their 318 wards (GCC on the 2022 delimitation);
  251 other municipal wards; 1,275 village panchayats.
- cma_roads.geojsons: OpenStreetMap roads across the CMA, one feature a line.
- pincodes_chennai.geojson: postal pincode outlines, 600 to 603 and 631.

GCC wards are drawn on the 2022 delimitation for every year. The numbering
and zone ranges did not change; the outlines moved, so a 2015 tender's ward
is today's ward of that number. The map says so.
"""

from __future__ import annotations

import difflib
import json
import logging
import re
from functools import lru_cache
from pathlib import Path

log = logging.getLogger("geo")

VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS tender_geo (
    tender_id    TEXT PRIMARY KEY,
    precision    TEXT NOT NULL,    -- street | ward | zone | local_body | pincode
    body         TEXT,             -- gcc | tambaram | avadi | a ULB or panchayat name
    unit_id      TEXT,             -- zones.geojson id of the ward / body / panchayat
    ward         TEXT,
    zone         TEXT,
    pincode      TEXT,
    lat          REAL,
    lng          REAL,
    roads        TEXT,             -- JSON [road ids] for precision 'street'
    evidence     TEXT,             -- the words the place was read from
    year         INTEGER,          -- of publication
    org          TEXT,             -- first segment of the organisation chain
    category     TEXT,
    value        REAL,             -- tender value stated on the portal, if any
    version      INTEGER,
    computed_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_tender_geo_unit ON tender_geo(unit_id, year);
CREATE INDEX IF NOT EXISTS idx_tender_geo_year ON tender_geo(year);
CREATE INDEX IF NOT EXISTS idx_tender_geo_pin ON tender_geo(pincode, year);

CREATE TABLE IF NOT EXISTS geo_roads (
    road_id   INTEGER PRIMARY KEY,   -- line number in cma_roads.geojsons
    name      TEXT,
    highway   TEXT,
    unit_id   TEXT,                  -- the ward or unit it was matched inside
    coords    TEXT                   -- JSON [[lng, lat], ...], 5 decimals
);

CREATE TABLE IF NOT EXISTS geo_run (
    computed_at TEXT PRIMARY KEY,
    counts      TEXT                 -- JSON: scope, placed by precision, none
);

CREATE TABLE IF NOT EXISTS tender_geo_roads (
    tender_id TEXT NOT NULL,
    road_id   INTEGER NOT NULL,
    PRIMARY KEY (tender_id, road_id)
);
CREATE INDEX IF NOT EXISTS idx_tgr_road ON tender_geo_roads(road_id);
"""


def ensure(conn) -> None:
    conn.executescript(SCHEMA)


def geo_dir() -> Path:
    from .config import PROJECT_ROOT
    return PROJECT_ROOT / "data" / "geo"


# ---------------------------------------------------------------------------
# Reading the place out of the record

# "Div-64", "Division-24", "dn -112", "Ward No 63", "ward no.48", "Ward -32",
# "wards 5,6,7,8". Not "Div" inside a word ("Division of Labour" has no number).
_WARD = re.compile(r"\b(?:ward|div(?:ision)?|dn)s?\s*(?:no\.?|number|nos\.?)?\s*[-:.]?\s*"
                   r"(\d{1,3}(?:\s*(?:,|&|and)\s*\d{1,3})*)\b", re.I)
_ZONE = re.compile(r"\bzone\s*(?:no\.?)?\s*[-:.]?\s*(\d{1,2}|[IVX]{1,5})\b", re.I)
_ROMAN = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6, "VII": 7, "VIII": 8,
          "IX": 9, "X": 10, "XI": 11, "XII": 12, "XIII": 13, "XIV": 14, "XV": 15}
_TO_ROMAN = {v: k for k, v in _ROMAN.items()}


def wards_in(text: str | None) -> list[int]:
    out = []
    for m in _WARD.finditer(text or ""):
        for n in re.findall(r"\d{1,3}", m.group(1)):
            n = int(n)
            if 1 <= n <= 200 and n not in out:
                out.append(n)
    return out


def zones_in(text: str | None) -> list[int]:
    out = []
    for m in _ZONE.finditer(text or ""):
        z = m.group(1).upper()
        n = int(z) if z.isdigit() else _ROMAN.get(z)
        if n and 1 <= n <= 15 and n not in out:
            out.append(n)
    return out


def name_key(name: str | None) -> str:
    """Letters only: the layer's "Gummidi oondi" is Gummidipoondi."""
    return re.sub(r"[^a-z]", "", (name or "").lower())


_ULB_ORG = re.compile(r"([A-Za-z .'-]+?)\s+(?:Municipality|Town Panchayat|Municipal Corporation|"
                      r"City Municipal Corporation|Cantonment Board)\b", re.I)


def ulb_of(layers: "Layers", org_chain: str | None):
    """A municipality or town panchayat in the ward layer, named in the
    organisation chain: "MAWS||Poonamallee Municipality"."""
    for seg in reversed((org_chain or "").split("||")):
        m = _ULB_ORG.search(seg)
        if not m:
            continue
        k = name_key(m.group(1))
        for key, u in layers.ulb_units.items():
            if key and (key == k or (len(key) >= 6 and (k.startswith(key) or key.startswith(k)))):
                return key, u
    return None


def body_of(org_chain: str | None) -> tuple[str | None, bool]:
    """(body, its ward numbers are the mapped ward scheme). The corporation
    as it is now numbers its wards as the layer does; the municipality it
    grew out of did not."""
    o = (org_chain or "").lower()
    if o.startswith("corporation of chennai"):
        return "gcc", True
    if "tambaram city municipal corporation" in o:
        return "tambaram", True
    if "avadi city municipal corporation" in o or "avadi corporation" in o:
        return "avadi", True
    if "tambaram municipality" in o:
        return "tambaram", False
    if "avadi municipality" in o:
        return "avadi", False
    return None, False


# A street is a run of words ending in one of these. "Nagar" alone names a
# locality, so it is part of a name, never its end.
_ROAD_END = (r"(?:main\s+road|high\s+road|cross\s+street|cross\s+road|street|st\.?|road|rd\.?|"
             r"salai|avenue|lane|cross|extension|extn\.?)")
_STREET = re.compile(r"((?:[A-Za-z0-9.'&]+\s+){0,5}?" + _ROAD_END + r")(?![a-z])", re.I)
_STOP = {"at", "in", "on", "of", "near", "from", "to", "and", "the", "for", "with", "a",
         "an", "by", "along", "various", "work", "works", "construction", "laying", "relaying",
         "repair", "repairs", "improvement", "improvements", "providing", "re", "cc", "bt",
         "road", "roads", "street", "streets", "cut", "restoration", "patch", "storm", "water",
         "drain", "swd", "pavement", "footpath", "division", "ward", "zone", "unit", "dn",
         "div", "no", "nos", "made", "cmwssb", "maintenance", "existing", "new", "proposed",
         "between", "both", "side", "sides", "including", "etc", "rcc", "pcc", "sewer",
         "culvert", "covered", "cover", "slab", "type", "mm", "dia", "pipe", "line"}


_END_WORDS = {"main", "high", "cross", "street", "st", "road", "rd", "salai", "avenue",
              "lane", "extension", "extn"}


def street_phrases(text: str | None) -> list[str]:
    """Street names as written: "Bharathiyar Street", "GKM Colony 34th
    street", "Anna Ninaivu Nagar Main Road". The name starts after the last
    stop word before its ending ("UPHC at trustpuram 10th street" gives
    "trustpuram 10th street")."""
    out = []
    for m in _STREET.finditer(text or ""):
        words = m.group(1).split()
        end = len(words)
        while end > 0 and words[end - 1].lower().strip(".,") in _END_WORDS:
            end -= 1
        head = words[:end]
        cut = 0
        for i, w in enumerate(head):
            if w.lower().strip(".,") in _STOP or not re.search(r"[A-Za-z0-9]", w):
                cut = i + 1
        name = " ".join(words[cut:]).strip(" .,")
        # "GKM Colony 34th street, 36th street": the second is in GKM Colony.
        if re.match(r"^\d+(?:st|nd|rd|th)?\s", name, re.I) and out:
            prefix = re.match(r"^(.*?)\s+\d+(?:st|nd|rd|th)?\s", out[-1], re.I)
            if prefix and prefix.group(1):
                name = f"{prefix.group(1)} {name}"
        key = road_key(name)
        if key and len(key.split()) >= 2 and key not in (road_key(o) for o in out):
            out.append(name)
    return out


_ABBR = [(r"\bst\b\.?", "street"), (r"\brd\b\.?", "road"), (r"\bave?n?\b\.?", "avenue"),
         (r"\bextn\b\.?", "extension"), (r"\bmn\b", "main"), (r"\bsalai\b", "road"),
         (r"\bnagar\b", "nagar")]
_ORD = re.compile(r"\b(\d+)(?:st|nd|rd|th)\b")
_WORDNUM = {"first": "1", "second": "2", "third": "3", "fourth": "4", "fifth": "5",
            "sixth": "6", "seventh": "7", "eighth": "8", "ninth": "9", "tenth": "10"}


_ROMAN_WORD = {"i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5", "vi": "6", "vii": "7",
               "viii": "8", "ix": "9", "x": "10", "xi": "11", "xii": "12"}


def road_key(name: str | None) -> str:
    """For comparing a street as a tender writes it with the name on the map:
    case, punctuation, abbreviations, ordinals ("34th", "II", "first") and
    initials ("G.K.M." and "GKM") set aside."""
    s = (name or "").lower().replace("&", " and ")
    s = re.sub(r"(?<=\b[a-z])\.(?=[a-z]\b)", "", s)       # g.k.m. -> gkm.
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    s = _ORD.sub(r"\1", s)
    words = [_WORDNUM.get(w, w) for w in s.split()]
    # A roman numeral before a road word is a number: "Indira Nagar II Street".
    words = [_ROMAN_WORD.get(w, w) if i + 1 < len(words) and words[i + 1] in
             ("street", "st", "cross", "main", "road", "lane", "avenue") else w
             for i, w in enumerate(words)]
    # Initials written apart: "g k m colony" -> "gkm colony".
    joined, run = [], ""
    for w in words:
        if len(w) == 1 and w.isalpha():
            run += w
            continue
        if run:
            joined.append(run)
            run = ""
        joined.append(w)
    if run:
        joined.append(run)
    s = " ".join(joined)
    for pat, rep in _ABBR:
        s = re.sub(pat, rep, s)
    return " ".join(s.split())


# ---------------------------------------------------------------------------
# Layers

class Layers:
    """The units, roads and pincodes, indexed for lookups. Built once a run;
    about 300 MB and ten seconds with the roads."""

    def __init__(self, root: Path | None = None, *, roads: bool = True):
        from shapely.geometry import shape
        from shapely.strtree import STRtree
        root = root or geo_dir()
        z = json.loads((root / "zones.geojson").read_text())
        self.units = {}
        for f in z["features"]:
            p = f["properties"]
            if p.get("group") not in ("cma", "corporation", "ward", "ulb_ward", "panchayat"):
                continue
            g = shape(f["geometry"])
            if not g.is_valid:       # a few ward outlines self-intersect
                g = g.buffer(0)
            self.units[p["id"]] = {"props": p, "geom": g}
        self.ward_of = {}       # (body, ward number) -> unit id
        self.zone_wards = {}    # GCC zone number -> [unit ids]
        self.body_unit = {}     # body -> corporation unit id
        self.panchayat = {}     # lower name -> [unit ids]
        self.ulb_units = {}     # name_key -> {"wards": {n: uid}, "whole": uid, "name"}
        self.ulb = {}           # lower ULB name -> [unit ids of its wards]
        for uid, u in self.units.items():
            p = u["props"]
            if p["group"] == "ward":
                self.ward_of[(p["corporation"], int(p["ward"]))] = uid
                if p["corporation"] == "gcc" and p.get("zone") in _ROMAN:
                    self.zone_wards.setdefault(_ROMAN[p["zone"]], []).append(uid)
            elif p["group"] == "corporation":
                self.body_unit[p["id"]] = uid
            elif p["group"] == "panchayat":
                self.panchayat.setdefault(p["name"].lower(), []).append(uid)
            elif p["group"] == "ulb_ward":
                self.ulb.setdefault((p.get("ulb") or "").lower(), []).append(uid)
                u = self.ulb_units.setdefault(name_key(p.get("ulb")), {"wards": {}, "whole": None,
                                                                       "name": p.get("ulb")})
                if str(p.get("ward")) == "0":
                    u["whole"] = uid
                elif str(p.get("ward") or "").isdigit():
                    u["wards"][int(p["ward"])] = uid
        self.cma = self.units.get("cma", {}).get("geom")

        pins = json.loads((root / "pincodes_chennai.geojson").read_text())
        self.pincode = {}
        for f in pins["features"]:
            g = shape(f["geometry"])
            if self.cma is None or g.intersects(self.cma):
                self.pincode[str(f["properties"]["pincode"])] = g

        self.roads, self.road_geom = [], []
        if roads:
            # The police locator's Chennai street layer: GCC's streets by name,
            # several times OpenStreetMap's coverage inside the corporation
            # (ward 24: 198 named roads against 18). Ids from 10,000,000.
            ch = json.loads((root / "chennai_roads.geojson").read_text())
            for i, f in enumerate(ch["features"]):
                name = (f.get("properties") or {}).get("name")
                if not name or not f.get("geometry"):
                    continue
                self.roads.append({"id": 10_000_000 + i, "name": name, "key": road_key(name),
                                   "highway": None, "src": "chennai"})
                self.road_geom.append(shape(f["geometry"]))
            with open(root / "cma_roads.geojsons") as fh:
                for i, line in enumerate(fh):
                    line = line.strip().rstrip(",")
                    if not line.startswith("{"):
                        continue
                    f = json.loads(line)
                    name = (f.get("properties") or {}).get("name")
                    if not name or not f.get("geometry"):
                        continue
                    self.roads.append({"id": i, "name": name, "key": road_key(name),
                                       "highway": f["properties"].get("highway"), "src": "osm"})
                    self.road_geom.append(shape(f["geometry"]))
            self.road_tree = STRtree(self.road_geom)
        self._roads_in = {}

    @lru_cache(maxsize=None)
    def zone_point(self, zone: int):
        from shapely.ops import unary_union
        return unary_union([self.units[u]["geom"] for u in self.zone_wards.get(zone, [])]
                           ).representative_point()

    def roads_in(self, uid: str) -> dict[str, list[int]]:
        """Road name key -> indexes of the named roads crossing a unit."""
        if uid not in self._roads_in:
            g = self.units[uid]["geom"]
            idx = {}
            for i in self.road_tree.query(g, predicate="intersects"):
                idx.setdefault(self.roads[i]["key"], []).append(int(i))
            self._roads_in[uid] = idx
        return self._roads_in[uid]


def match_streets(layers: Layers, names: list[str], uids: list[str]) -> tuple[list[int], list[str]]:
    """Road indexes for the street names, inside the given units only (see
    _hit: a tender's "Bharathiyar Street" finds the map's "Bharathiar
    Street")."""
    found, matched = [], []
    pools: dict[str, dict[str, list[int]]] = {}
    for uid in uids:
        for k, v in layers.roads_in(uid).items():
            for i in v:
                pools.setdefault(layers.roads[i]["src"], {}).setdefault(k, []).append(i)
    if not pools:
        return [], []
    for name in names:
        # The Chennai street layer first, OpenStreetMap only for a name it
        # lacks, so one street is not linked twice from two copies.
        for src in ("chennai", "osm"):
            pool = pools.get(src) or {}
            hit = _hit(pool, name)
            if hit:
                matched.append(name)
                found.extend(i for i in hit if i not in found)
                break
    return found, matched


def _hit(pool: dict[str, list[int]], name: str) -> list[int] | None:
    """The exact name, else the closest name at 0.88 similarity or above
    whose numbers are the same: "36th street" is never "43rd"."""
    key = road_key(name)
    if key in pool:
        return pool[key]
    words = key.split()
    for k in difflib.get_close_matches(key, list(pool), n=8, cutoff=0.8):
        kw = k.split()
        # Word by word: the same words, each spelt nearly alike. "Main Road"
        # is not "EB Salai" however close the whole strings are.
        if len(kw) == len(words) and all(
                a == b or (not a.isdigit() and not b.isdigit() and a[0] == b[0]
                           and difflib.SequenceMatcher(None, a, b).ratio() >= 0.75)
                for a, b in zip(words, kw)):
            return pool[k]
    return None


# ---------------------------------------------------------------------------
# One tender

def locate(layers: Layers, t: dict) -> dict | None:
    """The finest place the record supports, or None."""
    title = " ".join(x for x in (t.get("title"), t.get("work_description")) if x)
    text = " ".join(x for x in (title, t.get("location")) if x)
    body, own_scheme = body_of(t.get("organisation_chain"))
    wards, zones = wards_in(text), zones_in(text)
    out = {"body": body, "ward": None, "zone": None, "unit_id": None, "roads": [],
           "evidence": None}

    ward_units: list[str] = []
    if body and own_scheme:
        for w in wards:
            uid = layers.ward_of.get((body, w))
            if not uid:
                continue
            z = layers.units[uid]["props"].get("zone")
            # A ward is trusted when no zone is printed, or the zone agrees.
            if body == "gcc" and zones and _ROMAN.get(z) not in zones:
                continue
            ward_units.append(uid)
    # A zone alone places to the zone; a zone that contradicts the ward
    # printed beside it places to neither.
    if body == "gcc" and not ward_units and zones and not wards:
        zone_units = [u for z in zones for u in layers.zone_wards.get(z, [])]
    else:
        zone_units = []

    names = street_phrases(title)
    if names and (ward_units or zone_units) and layers.roads:
        roads, matched = match_streets(layers, names, ward_units or zone_units)
        if roads:
            out.update(precision="street", roads=roads, evidence="; ".join(matched),
                       unit_id=ward_units[0] if ward_units else None)
    if ward_units:
        out.setdefault("precision", "ward")
        out["unit_id"] = out["unit_id"] or ward_units[0]
        out["ward"] = ",".join(str(layers.units[u]["props"]["ward"]) for u in ward_units)
        out["evidence"] = out["evidence"] or _snippet(_WARD, text)
    elif zone_units:
        out.setdefault("precision", "zone")
        out["zone"] = ",".join(_TO_ROMAN[z] for z in zones)
        out["evidence"] = out["evidence"] or _snippet(_ZONE, text)
    elif body:
        out["precision"] = "local_body"
        out["unit_id"] = layers.body_unit.get(body)
        out["evidence"] = t.get("organisation_chain")
    else:
        ulb = ulb_of(layers, t.get("organisation_chain"))
        year = int(t["published_date"][:4]) if (t.get("published_date") or "")[:4].isdigit() else 0
        if ulb:
            key, u = ulb
            # The municipal wards are the 2022 local-body delimitation; a
            # ward number from before it is on a scheme that no longer exists.
            wunits = [u["wards"][w] for w in wards if w in u["wards"]] if year >= 2022 else []
            if wunits:
                roads, matched = (match_streets(layers, names, wunits) if names and layers.roads
                                  else ([], []))
                out.update(precision="street" if roads else "ward", body=u["name"], unit_id=wunits[0],
                           roads=roads, ward=",".join(str(w) for w in wards if w in u["wards"]),
                           evidence="; ".join(matched) if roads else _snippet(_WARD, text))
            else:
                out.update(precision="local_body", body=u["name"],
                           unit_id=u["whole"] or f"ulb:{u['name']}", evidence=t.get("organisation_chain"))
        else:
            pc = _panchayat(layers, t, title)
            if pc:
                out.update(precision="local_body", unit_id=pc[0], body=pc[1], evidence=pc[2])
    if "precision" not in out:
        pin = str(t.get("pincode") or "").strip()
        if pin in layers.pincode:
            out.update(precision="pincode", pincode=pin,
                       evidence=f"pincode {pin} entered by the department")
        else:
            return None
    if out.get("unit_id") in layers.units and out["precision"] in ("ward", "local_body") and body:
        out["zone"] = out["zone"] or layers.units[out["unit_id"]]["props"].get("zone")
    out["pincode"] = out.get("pincode") or (str(t.get("pincode") or "").strip() or None)
    lat, lng = _point(layers, out)
    out["lat"], out["lng"] = lat, lng
    return out


def _snippet(rx, text: str) -> str | None:
    m = rx.search(text or "")
    return m.group(0) if m else None


def _panchayat(layers: Layers, t: dict, title: str):
    """A village panchayat named in the title, for a rural development
    tender of the district it lies in."""
    org = (t.get("organisation_chain") or "")
    if "rural development" not in org.lower():
        return None
    # The name written just before "Panchayat" first ("... Amman Kovil Street
    # in Varanavasi Panchayat" is Varanavasi, not the Ambakkam earlier in the
    # title); "Panchayat Union" is the block, not the village. Any word only
    # when no name stands before it.
    named = [m.group(1) for m in re.finditer(
        r"([A-Za-z]{4,})\s+(?:village\s+)?panchayats?\b(?!\s+union)", title, re.I)]
    words = named + [w for w in re.findall(r"[A-Za-z]{4,}", title) if w not in named]
    for w in words:
        for uid in layers.panchayat.get(w.lower(), []):
            p = layers.units[uid]["props"]
            if p.get("district") and p["district"].split()[0].lower()[:5] in org.lower():
                return uid, p["name"], f"{p['name']} village panchayat ({p['district']})"
    return None


def _point(layers: Layers, out: dict) -> tuple[float | None, float | None]:
    from shapely.ops import unary_union
    if out.get("roads"):
        # Positions in layers.roads; the stored ids are layers.roads[i]["id"].
        g = unary_union([layers.road_geom[i] for i in out["roads"]])
        p = g.interpolate(0.5, normalized=True) if g.geom_type == "LineString" else g.representative_point()
    elif out.get("unit_id") in layers.units:
        p = layers.units[out["unit_id"]]["geom"].representative_point()
    elif (out.get("unit_id") or "").startswith("ulb:"):
        u = layers.ulb_units.get(name_key(out["unit_id"][4:]))
        from shapely.ops import unary_union
        p = unary_union([layers.units[x]["geom"] for x in u["wards"].values()]).representative_point() \
            if u and u["wards"] else None
        if p is None:
            return None, None
    elif out.get("zone") and out["precision"] == "zone":
        p = layers.zone_point(_ROMAN[out["zone"].split(",")[0]])
    elif out.get("pincode") in layers.pincode:
        p = layers.pincode[out["pincode"]].representative_point()
    else:
        return None, None
    return round(p.y, 6), round(p.x, 6)


# ---------------------------------------------------------------------------
# The batch

_COLS = ("tender_id, title, work_description, location, pincode, organisation_chain,"
         " published_date, tender_category, tender_value_num")


def _candidates(conn, layers: Layers, *, since: str | None):
    """Tenders in scope: a pincode in the CMA, or issued by GCC, Tambaram or
    Avadi. One plain scan, filtered here: an OR across a LIKE and a pincode
    list sends SQLite's planner to the status index (see docs/RECURRING.md)."""
    sql = f"SELECT {_COLS} FROM tenders"
    params: tuple = ()
    if since:
        sql += " WHERE last_updated_at >= ?"
        params = (since,)
    for row in conn.execute(sql, params):
        t = dict(zip([c.strip() for c in _COLS.split(",")], row))
        pin = str(t["pincode"] or "").strip()
        if pin in layers.pincode or body_of(t["organisation_chain"])[0] \
                or ulb_of(layers, t["organisation_chain"]):
            yield t


def _simplified(geom) -> list:
    g = geom.simplify(0.00003, preserve_topology=False)   # ~3 m
    if g.geom_type == "MultiLineString":
        g = max(g.geoms, key=lambda x: x.length)
    return [[round(c[0], 5), round(c[1], 5)] for c in g.coords]   # some carry a height


def run(*, since: str | None = None, batch: int = 500) -> dict:
    """Place every tender in scope (or those updated since ``since``)."""
    import collections
    from .config import load_config
    from .db import connect
    from .series import _retry
    from .util import now_iso
    cfg = load_config()
    reader = connect(cfg.db_path, read_only=True)
    writer = connect(cfg.db_path)
    ensure(writer)
    writer.commit()
    layers = Layers()
    have_roads = {r for r, in writer.execute("SELECT road_id FROM geo_roads")}
    now = now_iso()
    counts = collections.Counter()
    rows, links, new_roads = [], [], []

    def flush():
        def write():
            writer.executemany(
                "INSERT OR REPLACE INTO tender_geo (tender_id, precision, body, unit_id, ward, zone,"
                " pincode, lat, lng, roads, evidence, year, org, category, value, version, computed_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            writer.executemany("DELETE FROM tender_geo_roads WHERE tender_id=?",
                               [(r[0],) for r in rows])
            writer.executemany("INSERT OR IGNORE INTO tender_geo_roads VALUES (?,?)", links)
            writer.executemany("INSERT OR IGNORE INTO geo_roads VALUES (?,?,?,?,?)", new_roads)
        _retry(writer, write)
        rows.clear(), links.clear(), new_roads.clear()

    for t in _candidates(reader, layers, since=since):
        counts["scope"] += 1
        try:
            g = locate(layers, t)
        except Exception as exc:  # noqa: BLE001 - one record, not the run
            counts["error"] += 1
            if counts["error"] <= 5:
                log.warning("geo: %s: %s", t["tender_id"], exc)
            continue
        if g is None:
            counts["none"] += 1
            continue
        counts[g["precision"]] += 1
        ids = [layers.roads[i]["id"] for i in g["roads"]]
        for i in g["roads"]:
            rid = layers.roads[i]["id"]
            links.append((t["tender_id"], rid))
            if rid not in have_roads:
                have_roads.add(rid)
                new_roads.append((rid, layers.roads[i]["name"], layers.roads[i]["highway"],
                                  g["unit_id"], json.dumps(_simplified(layers.road_geom[i]))))
        org = (t["organisation_chain"] or "").split("||")[0].strip() or None
        year = int(t["published_date"][:4]) if (t["published_date"] or "")[:4].isdigit() else None
        rows.append((t["tender_id"], g["precision"], g["body"], g["unit_id"], g["ward"], g["zone"],
                     g["pincode"], g["lat"], g["lng"], json.dumps(ids) if ids else None,
                     (g["evidence"] or "")[:300] or None, year, org, t["tender_category"],
                     t["tender_value_num"], VERSION, now))
        if len(rows) >= batch:
            flush()
            if counts["scope"] % 20000 < batch:
                log.info("geo: %s", dict(counts))
    flush()
    out = dict(counts)
    if not since:
        # Placements from an earlier version that this run did not reach
        # (out of scope now) would linger; a full run replaces them.
        _retry(writer, lambda: writer.execute(
            "DELETE FROM tender_geo WHERE computed_at < ?", (now,)))
        _retry(writer, lambda: writer.execute(
            "DELETE FROM tender_geo_roads WHERE tender_id NOT IN (SELECT tender_id FROM tender_geo)"))
        _retry(writer, lambda: writer.execute(
            "INSERT OR REPLACE INTO geo_run VALUES (?, ?)", (now, json.dumps(out))))
    log.info("geo done: %s", out)
    return out


def export_units(dest: Path | None = None) -> dict:
    """The outlines the map draws, simplified (~8 m) into one static file:
    web/static/geo/cma_units.json. Properties are short: g group, n name,
    b body (corporation, or the ULB of a municipal ward), w ward, z zone, d
    district."""
    from shapely.geometry import mapping, shape
    dest = dest or Path(__file__).parent / "web" / "static" / "geo" / "cma_units.json"
    z = json.loads((geo_dir() / "zones.geojson").read_text())
    pins = json.loads((geo_dir() / "pincodes_chennai.geojson").read_text())
    feats = []

    def rounded(c):
        return [rounded(x) for x in c] if isinstance(c[0], (list, tuple)) else [round(c[0], 5), round(c[1], 5)]

    for f in z["features"]:
        p = f["properties"]
        if p.get("group") not in ("cma", "corporation", "ward", "ulb_ward", "panchayat"):
            continue
        g = shape(f["geometry"]).simplify(0.00008, preserve_topology=True)
        m = mapping(g)
        feats.append({"type": "Feature", "id": p["id"],
                      "properties": {"id": p["id"], "g": p["group"], "n": p.get("name"),
                                     "b": p.get("corporation") or p.get("ulb") or None,
                                     "w": str(p["ward"]) if p.get("ward") is not None else None,
                                     "z": p.get("zone") or None, "d": p.get("district") or None},
                      "geometry": {"type": m["type"], "coordinates": rounded(m["coordinates"])}})
    cma = shape(next(f["geometry"] for f in z["features"] if f["properties"].get("group") == "cma"))
    for f in pins["features"]:
        g = shape(f["geometry"])
        if not g.intersects(cma):
            continue
        m = mapping(g.simplify(0.0002, preserve_topology=True))
        pin = str(f["properties"]["pincode"])
        feats.append({"type": "Feature", "id": f"pin_{pin}",
                      "properties": {"id": f"pin_{pin}", "g": "pincode", "n": pin,
                                     "b": f["properties"].get("office"), "w": None, "z": None,
                                     "d": f["properties"].get("district")},
                      "geometry": {"type": m["type"], "coordinates": rounded(m["coordinates"])}})
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps({"type": "FeatureCollection", "features": feats},
                               separators=(",", ":")))
    import collections
    return {"features": len(feats), "bytes": dest.stat().st_size,
            "groups": dict(collections.Counter(f["properties"]["g"] for f in feats))}
