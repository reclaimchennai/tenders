"""Placing tenders on the map of the Chennai Metropolitan Area.

Each tender gets the finest place its own record supports, and says which:

| precision     | from                                                        |
|---------------|-------------------------------------------------------------|
| `building`    | a school, health centre, park, hall, burial ground, market,  |
|               | temple... named in the record, found by its own name on      |
|               | OpenStreetMap inside the area the record gives               |
| `street`      | a street or road named in the record, matched to the road    |
|               | network inside the ward (or zone, panchayat...) it also gives|
| `ward`        | "Div-64", "Ward No 63", "dn-112": the ward of the body that  |
|               | issued it (GCC, Tambaram or Avadi corporation)               |
| `zone`        | "Zone-6", or the zone office in the organisation chain       |
| `local_body`  | the municipality, corporation or village panchayat itself    |
| `pincode`     | the work pincode the department entered on the portal        |

"The record" is the title first. When the title gives no street or building,
the work statements in the tender's own documents ("Name of the work: ...",
"Sub: ...", the work order's schedule) are read the same way, and the row says
so (`source='document'`, `source_doc`, `quote`). Only work statements: the
same documents carry the bidders' office addresses ("M/s X, No 52/22, North
Mada Street"), and a street read from an address is the firm's, not the work's.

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
- cma_pois_pt.geojsonl / cma_pois_poly.geojsonl: named OpenStreetMap
  facilities (schools, health, parks, halls, burial grounds, markets,
  libraries, bus stands, toilets, places of worship) in the CMA's box.
- cma_places.geojson: OpenStreetMap locality names (a building whose name is
  only a locality, "Koyambedu", is matched only right before its kind:
  "Koyambedu Burial Ground").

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

VERSION = 2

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
    computed_at  TEXT,
    source       TEXT,             -- title | document: where the finest place was read
    source_doc   INTEGER,          -- documents.id, when source = 'document'
    quote        TEXT              -- the words around it in that document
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

CREATE TABLE IF NOT EXISTS geo_pois (
    poi_id   INTEGER PRIMARY KEY,   -- OSM id * 4 + (0 node, 1 way, 2 relation)
    name     TEXT,
    cat      TEXT,                  -- school | health | park | hall | ...
    unit_id  TEXT,                  -- the ward or panchayat it stands in
    lat      REAL,
    lng      REAL
);
CREATE TABLE IF NOT EXISTS tender_geo_pois (
    tender_id TEXT NOT NULL,
    poi_id    INTEGER NOT NULL,
    PRIMARY KEY (tender_id, poi_id)
);
CREATE INDEX IF NOT EXISTS idx_tgp_poi ON tender_geo_pois(poi_id);

-- The work statements of each document, read once (refresh_passages) so the
-- daily run reads kilobytes, not the 1.9 GB of text they come from.
CREATE TABLE IF NOT EXISTS geo_doc_passages (
    document_id INTEGER PRIMARY KEY,
    tender_id   TEXT,
    passages    TEXT,              -- JSON [str]
    text_at     TEXT               -- doc_text.extracted_at it was read from
);
CREATE INDEX IF NOT EXISTS idx_gdp_tender ON geo_doc_passages(tender_id);
"""


def ensure(conn) -> None:
    conn.executescript(SCHEMA)
    have = {r[1] for r in conn.execute("PRAGMA table_info(tender_geo)")}
    for col, typ in (("source", "TEXT"), ("source_doc", "INTEGER"), ("quote", "TEXT")):
        if col not in have:
            conn.execute(f"ALTER TABLE tender_geo ADD COLUMN {col} {typ}")


def geo_dir() -> Path:
    from .config import PROJECT_ROOT
    return PROJECT_ROOT / "data" / "geo"


# ---------------------------------------------------------------------------
# Reading the place out of the record

# "Div-64", "Division-24", "dn -112", "Ward No 63", "ward no.48", "Ward -32",
# "wards 5,6,7,8". Not "Div" inside a word ("Division of Labour" has no number).
_WARD = re.compile(r"\b(?:ward|div(?:ision)?|dn)s?\s*(?:no\.?|number|nos\.?)?\s*[-:.]?\s*"
                   r"(\d{1,3}(?:\s*(?:,|&|and|to)\s*\d{1,3})*)\b", re.I)
_Z1 = r"(?:\d{1,2}|[IVX]{1,5})\b"
_ZONE = re.compile(r"\bzones?\s*(?:no\.?|nos\.?)?\s*[-:.]?\s*(" + _Z1 +
                   r"(?:\s*(?:,|&|and|/|to|-)\s*" + _Z1 + r")*(?:\s+\d{1,2}(?=\s*(?:[.,;)]|$)))?)", re.I)
_ROMAN = {"I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6, "VII": 7, "VIII": 8,
          "IX": 9, "X": 10, "XI": 11, "XII": 12, "XIII": 13, "XIV": 14, "XV": 15}
_TO_ROMAN = {v: k for k, v in _ROMAN.items()}


def wards_in(text: str | None) -> list[int]:
    """"Div-64", "wards 5,6,7,8", and "Dn 134 to 142" (a range of at most
    15 wards)."""
    out = []
    for m in _WARD.finditer(text or ""):
        toks = re.findall(r"\d{1,3}|\bto\b", m.group(1), re.I)
        vals, rng = [], False
        for x in toks:
            if x.lower() == "to":
                rng = True
                continue
            n = int(x)
            if rng and vals and vals[-1] < n <= vals[-1] + 15:
                vals += list(range(vals[-1] + 1, n + 1))
            else:
                vals.append(n)
            rng = False
        for n in vals:
            if 1 <= n <= 200 and n not in out:
                out.append(n)
    return out


def zones_in(text: str | None) -> list[int]:
    out = []
    for m in _ZONE.finditer(text or ""):
        parts = re.findall(r"\d{1,2}|[IVX]{1,5}|\bto\b", m.group(1), re.I)
        vals, rng = [], False
        for x in parts:
            if x.lower() == "to":
                rng = True
                continue
            n = int(x) if x.isdigit() else _ROMAN.get(x.upper())
            if not n or not 1 <= n <= 15:
                continue
            if rng and vals and vals[-1] < n <= vals[-1] + 14:
                vals += list(range(vals[-1] + 1, n + 1))
            else:
                vals.append(n)
            rng = False
        for n in vals:
            if n not in out:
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
    words = ["koil" if w in ("kovil", "koyil") else w for w in words]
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


def loose_key(key: str) -> str:
    """A road_key with the spelling variation of Tamil names transliterated
    into English set aside: spaces ("Gangai Amman" / "Gangaiamman"), aspirates
    ("Samadhi" / "Samathi", "Padhmavathi" / "Padmavathy"), doubled letters
    ("Errikkarai" / "Erikarai"), zh/l, ee/i, oo/u, y/i, w/v. Numbers are
    untouched, so "36 street" is still not "43 street"."""
    s = key.replace(" ", "")
    s = s.replace("zh", "l").replace("ee", "i").replace("oo", "u")
    s = re.sub(r"([bcdgkpt])h", r"\1", s)
    s = re.sub(r"([a-z])\1+", r"\1", s)
    return s.replace("y", "i").replace("w", "v")


# Words that say what kind of road it is, or where on it, but not which one:
# "2nd Main Road", "3rd Cross Street", "North Mada Street", "Service Road"
# are in every other ward. A name made only of these is never matched.
_GENERIC = {"street", "road", "main", "cross", "avenue", "lane", "extension", "link", "nagar",
            "colony", "block", "phase", "sector", "layout", "north", "south", "east", "west",
            "new", "old", "inner", "outer", "ring", "service", "high", "mada", "first",
            "second", "third", "fourth", "fifth", "cut", "bypass", "approach", "interior",
            "internal", "small", "big", "periya", "chinna", "various", "other", "all", "and",
            "the", "of", "at", "in", "near", "opposite", "opp", "behind", "junction", "jn",
            "corner", "end", "bund", "side", "portion", "stretch", "part", "left", "right",
            "pathway", "path", "way", "bridge", "subway", "mtr", "metre", "meter", "wide",
            "existing", "proposed", "public", "private", "bt", "cc", "pcc", "rcc"}


def generic_name(key: str) -> bool:
    return all(w.isdigit() or len(w) <= 2 or w in _GENERIC for w in key.split())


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
        self._spread = None
        self._unit_tree = None
        self._key_index = None
        self._one_cache: dict[str, bool] = {}
        self.pois, self.poi_tree = [], None
        if roads:
            self._load_pois(root)
        from .geo_streetlist import StreetList
        self.streetlist = StreetList(root, road_key, loose_key, name_key, set(self.ulb_units))

    def _load_pois(self, root: Path) -> None:
        from shapely.strtree import STRtree
        from . import geo_poi
        loc = set()
        lp = root / "cma_places.geojson"
        if lp.exists():
            for f in json.loads(lp.read_text())["features"]:
                loc.update(geo_poi.words(f["properties"].get("name")))
        for u in self.units.values():
            loc.update(geo_poi.words(u["props"].get("name")))
            loc.update(geo_poi.words(u["props"].get("ulb")))
        loc = {w for w in loc if len(w) >= 3 and not w.isdigit()} - geo_poi.FAC_WORDS
        self.localities = loc
        self.pois = geo_poi.load(root, loc)
        self.poi_tree = STRtree([b["pt"] for b in self.pois]) if self.pois else None

    def pois_in(self, geom) -> list[dict]:
        if self.poi_tree is None or geom is None:
            return []
        return [self.pois[int(i)] for i in self.poi_tree.query(geom.buffer(0.0003), predicate="intersects")]

    @lru_cache(maxsize=None)
    def zone_point(self, zone: int):
        from shapely.ops import unary_union
        return unary_union([self.units[u]["geom"] for u in self.zone_wards.get(zone, [])]
                           ).representative_point()

    def geom_of(self, key: str):
        """An area by key: a unit id, "pin:600035", or "ulb:<name>" (a
        municipality the layer has only as wards)."""
        if key.startswith("pin:"):
            return self.pincode.get(key[4:])
        if key.startswith("ulb:"):
            from shapely.ops import unary_union
            u = self.ulb_units.get(name_key(key[4:]))
            return unary_union([self.units[x]["geom"] for x in u["wards"].values()]) \
                if u and u["wards"] else None
        u = self.units.get(key)
        return u["geom"] if u else None

    def roads_in(self, uid: str) -> dict[str, list[int]]:
        """Road name key -> indexes of the named roads crossing an area. The
        outline is widened by ~30 m: a main road is often the boundary
        between two wards, and its centreline sits on either side of it."""
        if uid not in self._roads_in:
            g = self.geom_of(uid)
            idx = {}
            if g is not None:
                for i in self.road_tree.query(g.buffer(0.0003), predicate="intersects"):
                    idx.setdefault(self.roads[i]["key"], []).append(int(i))
            self._roads_in[uid] = idx
        return self._roads_in[uid]

    def one_in_cma(self, key: str, name: str = "") -> bool:
        """Whether a road name is one street across the whole CMA (the same
        gap rule as _one_place): across a whole municipality or pincode only
        such a name is taken to be the one the tender means."""
        if self._key_index is None:
            self._key_index = {}
            for i, r in enumerate(self.roads):
                self._key_index.setdefault(r["key"], []).append(i)
        if key not in self._one_cache:
            idxs = self._key_index.get(key, [])
            self._one_cache[key] = bool(idxs) and len(idxs) <= 400 and _one_place(self, idxs, name)
        return self._one_cache[key]

    @property
    def spread(self) -> dict[str, int]:
        """Road name key -> in how many wards and panchayats a road of that
        name runs. Across a whole municipality or pincode only a name found
        in one or two of them is taken to be the one the tender means."""
        if self._spread is None:
            from shapely.strtree import STRtree
            ids = [u for u, x in self.units.items()
                   if x["props"]["group"] in ("ward", "ulb_ward", "panchayat")]
            tree = STRtree([self.units[u]["geom"] for u in ids])
            seen: dict[str, set] = {}
            for i, r in enumerate(self.roads):
                hit = tree.query(self.road_geom[i].representative_point(), predicate="intersects")
                seen.setdefault(r["key"], set()).update(ids[j] for j in hit)
            self._spread = {k: len(v) for k, v in seen.items()}
        return self._spread

    def unit_at(self, point, among: list[str] | None = None) -> str | None:
        """The ward, municipal ward or panchayat a point stands in."""
        if among:
            for u in among:
                g = self.geom_of(u)
                if g is not None and g.buffer(0.0003).intersects(point):
                    return u if u in self.units else None
        if self._unit_tree is None:
            from shapely.strtree import STRtree
            self._unit_ids = [u for u, x in self.units.items()
                              if x["props"]["group"] in ("ward", "ulb_ward", "panchayat")]
            self._unit_tree = STRtree([self.units[u]["geom"] for u in self._unit_ids])
        hit = self._unit_tree.query(point, predicate="intersects")
        return self._unit_ids[int(hit[0])] if len(hit) else None


def _pools(layers: Layers, uids: list[str]):
    """Road name pools of an area, cached per area: a zone's fifteen wards
    were rebuilt for each of its thousands of tenders."""
    cache = layers.__dict__.setdefault("_pool_cache", {})
    key = tuple(uids)
    if key not in cache:
        if len(cache) > 600:
            cache.clear()
        cache[key] = _build_pools(layers, uids)
    return cache[key]


def _build_pools(layers: Layers, uids: list[str]):
    pools: dict[str, dict[str, list[int]]] = {}
    for uid in uids:
        for k, v in layers.roads_in(uid).items():
            for i in v:
                pools.setdefault(layers.roads[i]["src"], {}).setdefault(k, []).append(i)
    loose = {src: {} for src in pools}
    for src, pool in pools.items():
        for k, v in pool.items():
            loose[src].setdefault(loose_key(k), []).extend(v)
    return pools, loose


def _variants(name: str, localities: set | None = None):
    """The name, then without a leading locality: "Sembium Redhills Road" is
    the map's "Redhills Road". Only localities are dropped: "Chelliamman Koil
    Cross Street" is never "Koil Cross Street", which would find "Perumal
    Koil Cross Street". Never down to a bare "3rd Street"."""
    yield name
    words = name.split()
    loc = localities or set()
    for i in range(1, len(words) - 1):
        if not all(re.sub(r"[^a-z]", "", w.lower()) in loc for w in words[:i]):
            break
        rest = " ".join(words[i:])
        k = road_key(rest)
        if len(k.split()) >= 2 and not generic_name(k):
            yield rest


_MAJOR = re.compile(r"\b(?:salai|high\s+road|main\s+road|trunk\s+road|bypass)\b", re.I)


def _one_place(layers: Layers, idxs: list[int], name: str = "") -> bool:
    """One street, not two of the same name. The road layer has gaps (Uttamar
    Gandhi Salai in ward 113 is two pieces 1 km apart), so pieces within 350 m
    are one street, and for a main road ("Salai", "High Road", "Main Road")
    within 1.5 km. Two "Perumal Koil Street"s 1.7 km apart are two streets,
    and the name is not used."""
    from shapely.ops import unary_union
    g = unary_union([layers.road_geom[i] for i in idxs])
    x0, y0, x1, y1 = g.bounds
    if max(x1 - x0, y1 - y0) <= 0.008:
        return True
    b = g.buffer(0.0005)
    parts = list(getattr(b, "geoms", [b]))
    if len(parts) == 1:
        return True
    gap = (1500 if _MAJOR.search(name or "") else 350) / 111_000
    groups = [parts[0]]
    rest = parts[1:]
    while rest:
        near = [q for q in rest if any(q.distance(x) <= gap for x in groups)]
        if not near:
            return False
        groups += near
        rest = [q for q in rest if q not in near]
    return True


def match_streets(layers: Layers, names: list[str], uids: list[str], *,
                  distinct_only: bool = False, per_name: dict | None = None,
                  generic_ok: bool = True) -> tuple[list[int], list[str]]:
    """Road indexes for the street names, inside the given areas only (see
    _hit: a tender's "Bharathiyar Street" finds the map's "Bharathiar
    Street"). A name that lands on two separate streets in the area is not
    used. ``distinct_only`` (a whole municipality, a pincode): only a name
    that runs in at most two wards or panchayats of the whole CMA."""
    pools, loose = _pools(layers, uids)
    found, matched = [], []
    if not pools:
        return [], []
    for name in names:
        hit = None
        key = road_key(name)
        if generic_name(key):
            # "North Mada Street", "East Avenue Road": a name inside one
            # ward, taken only as written and only if it is one street there.
            # Never from a document: OCR turns "Kannagi Nagar 17th Main Road"
            # into "...Nagar1 7th Main Road", and "7th Main Road" is another street.
            if generic_ok and len(uids) == 1 and uids[0] in layers.units and \
                    layers.units[uids[0]]["props"]["group"] in ("ward", "ulb_ward", "panchayat"):
                hit = next((pools[src][key] for src in ("chennai", "osm")
                            if key in (pools.get(src) or {})), None)
            if hit and _one_place(layers, hit, name):
                matched.append(name)
                if per_name is not None:
                    per_name[name] = hit
                found.extend(i for i in hit if i not in found)
            continue
        for cand in _variants(name, getattr(layers, "localities", None)):
            # The Chennai street layer first, OpenStreetMap only for a name it
            # lacks, so one street is not linked twice from two copies.
            for src in ("chennai", "osm"):
                h = _hit(pools.get(src) or {}, cand, loose.get(src),
                         getattr(layers, "localities", None))
                if h:
                    hit = h
                    break
            if hit:
                break
        if not hit:
            continue
        if distinct_only and not all(layers.one_in_cma(k, name)
                                     for k in {layers.roads[i]["key"] for i in hit}):
            continue
        if not _one_place(layers, hit, name):
            continue
        matched.append(name)
        if per_name is not None:
            per_name[name] = hit
        found.extend(i for i in hit if i not in found)
    return found, matched


def _hit(pool: dict[str, list[int]], name: str, loose: dict | None = None,
         localities: set | None = None) -> list[int] | None:
    """The exact name; else the same name spelt the other way (loose_key);
    else the closest at 0.8 similarity whose words agree one by one and whose
    numbers are the same ("36th street" is never "43rd"); else the one road
    in the area whose name ends with it ("Perumal Koil Street" for
    "Mettukuppam Perumal Koil Street"). Never a bare "2nd Main Road"."""
    key = road_key(name)
    if not key or generic_name(key):
        return None
    if key in pool:
        return pool[key]
    if loose is None:
        loose = {}
        for k, v in pool.items():
            loose.setdefault(loose_key(k), []).extend(v)
    lk = loose_key(key)
    if lk in loose:
        return loose[lk]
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
    if len(words) >= 2 and localities:
        # The map's name is the tender's with a locality in front.
        tails = [k for k in pool if k.endswith(" " + key)
                 and all(w in localities for w in k[: -len(key) - 1].split())]
        if len(tails) == 1:
            return pool[tails[0]]
    return None


# ---------------------------------------------------------------------------
# Buildings

def _area_geom(layers: Layers, area: list[str]):
    """(outline, buildings inside it) of an area, cached per area."""
    cache = layers.__dict__.setdefault("_area_cache", {})
    key = tuple(area)
    if key not in cache:
        from shapely.ops import unary_union
        if len(cache) > 600:
            cache.clear()
        gs = [g for g in (layers.geom_of(a) for a in area) if g is not None]
        g = unary_union(gs) if gs else None
        inside = g.buffer(0.0003) if g is not None else None
        cands = [b for b in layers.pois_in(g) if inside.intersects(b["pt"])] if g is not None else []
        cache[key] = (g, cands)
    return cache[key]


def match_buildings(layers: Layers, text: str, area: list[str], per_name: dict) -> list[dict]:
    """Buildings the text names, inside the area (geo_poi: by name, or by
    kind on a street the text also names)."""
    from . import geo_poi
    if not getattr(layers, "poi_tree", None) or not text:
        return []
    kinds = geo_poi.kinds_in(text)
    if not kinds:
        return []
    g, cands = _area_geom(layers, area)
    if g is None or not cands:
        return []
    named = geo_poi.match_by_name(cands, text, kinds)
    # Where two buildings claim the same words, the longer name wins; two
    # equally long names for different places are ambiguous and both go.
    named.sort(key=lambda x: -len(x[0]["words"]))
    taken, keep = [], []
    deg = 300 / 111_000
    for b, (lo, hi) in named:
        clash = [(o, s) for o, s in taken if not (hi < s[0] or lo > s[1])]
        if not clash:
            taken.append((b, (lo, hi)))
            keep.append(b)
        elif all(o["pt"].distance(b["pt"]) <= deg for o, _ in clash):
            continue                                  # the same site again
        elif any(len(o["words"]) == len(b["words"]) for o, _ in clash):
            for o, _ in clash:
                if len(o["words"]) == len(b["words"]) and o in keep:
                    keep.remove(o)
    low = text.lower()
    spans = []
    from shapely.ops import unary_union
    geoms = {}
    for name, idxs in per_name.items():
        at = low.find(name.lower())
        if at >= 0:
            spans.append((name, (at, at + len(name))))
            geoms[name] = unary_union([layers.road_geom[i] for i in idxs])
    on_street = geo_poi.match_on_street(cands, text, kinds, spans, geoms) if spans else []
    return geo_poi.one_site(keep + [dict(b, via=street) for b, street in on_street])


# ---------------------------------------------------------------------------
# One tender

_WORK_VERB = re.compile(r"\b(?:lay|relay|re-?lay|construct|provid|repair|improv|suppl|erect|restor|"
                        r"desilt|mainten|renovat|demoli|fix|paint|install|replac|clean|moderni|"
                        r"develop|form|widen|resurfac|upgrad|rehabilit|retrofit|refurbish)", re.I)
_CONTENT = re.compile(r"[a-z]{4,}")
_PLAIN = {"with", "from", "that", "this", "work", "works", "tender", "contract", "zone", "ward",
          "division", "unit", "chennai", "corporation", "greater", "name", "other", "various",
          "street", "road", "salai", "nagar", "main", "cross", "lane", "avenue", "colony"}


def _ward_units(layers: Layers, body, own_scheme, wards, zones) -> list[str]:
    out = []
    if body and own_scheme:
        for w in wards:
            uid = layers.ward_of.get((body, w))
            if not uid:
                continue
            z = layers.units[uid]["props"].get("zone")
            # A ward is trusted when no zone is printed, or the zone agrees.
            if body == "gcc" and zones and _ROMAN.get(z) not in zones:
                continue
            out.append(uid)
    return out


def _refine(layers: Layers, text: str, area: list[str], distinct: bool, *, addresses: bool,
            streets: bool = True):
    """(roads, street names, buildings) the text gives inside the area."""
    from . import geo_text
    names = street_phrases(text) if streets else []
    if addresses:
        names = geo_text.without_addresses(text, names)
    per_name: dict = {}
    roads, matched = (match_streets(layers, names, area, distinct_only=distinct, per_name=per_name,
                                    generic_ok=not addresses)
                      if names and layers.roads else ([], []))
    pois = match_buildings(layers, text, area, per_name)
    return roads, matched, pois


def geo_text_names(passage: str) -> list[str]:
    from . import geo_text
    return geo_text.without_addresses(passage, street_phrases(passage))


def _doc_texts(t_title: str, docs):
    """(document id, the passage, list wards, list zones) worth reading:
    every road list, and the work statements of *this* work. Documents carry
    other works' statements too (a polling-booth repair's file held a drain
    slab's), so when the title describes the work, a statement must share
    two of its words; only a title that says nothing ("Z.O.IV.C.No.B3/0620")
    takes any statement of work. A statement naming other wards than the
    title's is another work's."""
    tw = {w for w in _CONTENT.findall((t_title or "").lower()) if w not in _PLAIN}
    t_wards = set(wards_in(t_title))
    # "TCMC - Special Fund 2025-26 Package No.22" has four words and says
    # nothing about the work; a title describes it when it names an act of work.
    descriptive = len(tw) >= 4 and bool(_WORK_VERB.search(t_title or ""))
    for doc_id, p in docs or []:
        for lst in p.get("lists") or []:
            if t_wards and lst.get("wards") and not (t_wards & set(lst["wards"])):
                continue
            yield doc_id, lst["text"], lst.get("wards") or [], lst.get("zones") or []
        for w in p.get("work") or []:
            ww = {x for x in _CONTENT.findall(w.lower()) if x not in _PLAIN}
            ok = len(tw & ww) >= 2 if descriptive else bool(_WORK_VERB.search(w))
            pw = set(wards_in(w))
            if ok and not (t_wards and pw and not (t_wards & pw)):
                yield doc_id, w, [], []


def _list_units(layers: Layers, slkey: str | None, text: str) -> tuple[list[str], list[int], str | None]:
    """(ward units, ward numbers, evidence) a council's own street list or
    road codes give for the text: the ward of every non-generic street it
    names, if together they are at most three wards."""
    from .geo_streetlist import MAX_WARDS, code_wards
    sl = getattr(layers, "streetlist", None)
    if not slkey or sl is None or slkey not in sl.where:
        return [], [], None
    wards, why = code_wards(text), None
    if wards:
        why = "road code" + ("s" if len(wards) > 1 else "") + " in the council's numbering"
    else:
        hits = []
        for n in street_phrases(text):
            k = road_key(n)
            if not k or generic_name(k):
                continue
            ws = sl.wards_of(slkey, k, loose_key(k))
            if ws and len(ws) <= MAX_WARDS:
                hits.append((n, ws))
        found = sorted({w for _, ws in hits for w in ws})
        if hits and len(found) <= 3:
            wards = found
            why = "; ".join(f"{n}: ward {', '.join(map(str, sorted(ws)))}" for n, ws in hits) + \
                " on the council's street list (TN Urban e-Pay)"
    if not wards:
        return [], [], None
    if slkey in ("tambaram", "avadi"):
        units = [layers.ward_of[(slkey, w)] for w in wards if (slkey, w) in layers.ward_of]
    else:
        u = layers.ulb_units.get(slkey) or {}
        units = [u["wards"][w] for w in wards if w in (u.get("wards") or {})]
    return units, [w for w in wards], why


def locate(layers: Layers, t: dict, docs=None) -> dict | None:
    """The finest place the record supports, or None. ``docs``: [(document
    id, geo_text.passages_of(...))] for the tender, read when the title
    gives no street or building."""
    title = " ".join(x for x in (t.get("title"), t.get("work_description")) if x)
    text = " ".join(x for x in (title, t.get("location")) if x)
    body, own_scheme = body_of(t.get("organisation_chain"))
    pub_year = int(t["published_date"][:4]) if (t.get("published_date") or "")[:4].isdigit() else 0
    relabelled = False
    if body in ("tambaram", "avadi") and not own_scheme and pub_year >= 2022:
        relabelled = True
        # The portal kept "Tambaram Municipality" on tenders long after the
        # corporation's 2022 wards: against the council's street list, such
        # tenders from 2022 on agree with their title's ward 69% of the time
        # (157 of 229, as the corporation-labelled ones do, 66%), and those
        # from before 2022 never (0 of 58). From 2022 the numbers are today's.
        own_scheme = True
    wards, zones = wards_in(text), zones_in(text)
    out = {"body": body, "ward": None, "zone": None, "unit_id": None, "roads": [], "pois": [],
           "evidence": None, "source": "title", "source_doc": None, "quote": None}

    ward_units = _ward_units(layers, body, own_scheme, wards, zones)
    # A ward the title states is not overruled by the council's street list:
    # tried for relabelled Avadi tenders, the list moved "CTH Road ... ward 18"
    # (a trunk road through many wards, listed where its properties are) and
    # "TNHB 17th St, ward 41" (one of several TNHB colonies) to wrong wards.
    list_says = None
    # A zone alone places to the zone; a zone that contradicts the ward
    # printed beside it places to neither.
    if body == "gcc" and not ward_units and zones and not wards:
        zone_units = [u for z in zones for u in layers.zone_wards.get(z, [])]
    else:
        zone_units = []

    # The coarse place, and the area a street or building is looked for in.
    area, distinct = [], False
    if ward_units:
        out.update(precision="ward", unit_id=ward_units[0],
                   ward=",".join(str(layers.units[u]["props"]["ward"]) for u in ward_units),
                   evidence=list_says or _snippet(_WARD, text))
        if list_says:
            out["source"] = "street_list"
        area = ward_units
    elif zone_units:
        out.update(precision="zone", zone=",".join(_TO_ROMAN[z] for z in zones),
                   evidence=_snippet(_ZONE, text))
        area = zone_units
    elif body:
        out.update(precision="local_body", unit_id=layers.body_unit.get(body),
                   evidence=t.get("organisation_chain"))
        area, distinct = ([out["unit_id"]] if out["unit_id"] else []), True
    else:
        ulb = ulb_of(layers, t.get("organisation_chain"))
        year = int(t["published_date"][:4]) if (t.get("published_date") or "")[:4].isdigit() else 0
        if ulb:
            key, u = ulb
            # The municipal wards are the 2022 local-body delimitation; a
            # ward number from before it is on a scheme that no longer exists.
            wunits = [u["wards"][w] for w in wards if w in u["wards"]] if year >= 2022 else []
            if wunits:
                out.update(precision="ward", body=u["name"], unit_id=wunits[0],
                           ward=",".join(str(w) for w in wards if w in u["wards"]),
                           evidence=_snippet(_WARD, text))
                area = wunits
            else:
                out.update(precision="local_body", body=u["name"],
                           unit_id=u["whole"] or f"ulb:{u['name']}", evidence=t.get("organisation_chain"))
                area, distinct = [out["unit_id"]], True
        else:
            pc = _panchayat(layers, t, title)
            if pc:
                out.update(precision="local_body", unit_id=pc[0], body=pc[1], evidence=pc[2])
                area = [pc[0]]
    if "precision" not in out:
        pin = str(t.get("pincode") or "").strip()
        if pin in layers.pincode:
            out.update(precision="pincode", pincode=pin,
                       evidence=f"pincode {pin} entered by the department")
            area, distinct = [f"pin:{pin}"], True
        else:
            return None

    # The council's own street list: a Tambaram or Avadi tender with no
    # usable ward (the municipality's old scheme), or a municipality's tender
    # that names its streets but not the ward.
    slkey = body if body in ("tambaram", "avadi") else None
    if slkey is None and not body:
        ulb = ulb_of(layers, t.get("organisation_chain"))
        slkey = ulb[0] if ulb else None
    # Across a whole council whose streets the list knows, a street is only
    # looked for once the list has put it in a ward: checked against
    # Tambaram's list, one in five road-layer names that looked unique in the
    # council was a same-name street wards away (scripts/validate_streetlists.py).
    whole_ok = True
    if out["precision"] == "local_body" and slkey:
        lu, lw, why = _list_units(layers, slkey, text)
        if lu:
            out.update(precision="ward", unit_id=lu[0], ward=",".join(str(w) for w in lw),
                       source="street_list", evidence=why)
            area, distinct = lu, False
        elif slkey in getattr(getattr(layers, "streetlist", None), "where", {}):
            whole_ok = False

    # Finer, from the title first.
    roads, matched, pois = _refine(layers, title, area, distinct, addresses=False,
                                   streets=whole_ok) if area else ([], [], [])
    # Not for a tender placed only by pincode: that is the office's, and its
    # documents name the office's own street (TNMSC's "Pantheon Road").
    used = area           # the wards the match was made in
    if not roads and not pois and docs and area and out["precision"] != "pincode":
        roads, matched, pois = [], [], []
        for doc_id, passage, lw, lz in _doc_texts(title, docs):
            a2, d2 = area, distinct
            if slkey and out["precision"] == "local_body":
                lu, _, _ = _list_units(layers, slkey, passage)
                if lu:
                    a2, d2 = lu, False
            if body and own_scheme:
                # A road list's own ward column, or a ward the passage
                # prints, narrows the area, if it agrees with the title's.
                wu = _ward_units(layers, body, own_scheme, lw or wards_in(passage),
                                 lz or zones_in(passage) or zones)
                if out["precision"] == "ward":
                    wu = [u for u in wu if u in ward_units]
                elif out["precision"] == "zone":
                    wu = [u for u in wu if u in zone_units]
                if wu:
                    a2, d2 = wu, False
            r, m, b = _refine(layers, passage, a2, d2, addresses=True,
                              streets=whole_ok or a2 is not area)
            if a2 is not area and whole_ok:
                # A road the table puts in a ward it is not in on the 2022
                # outlines: looked for again across the title's own area.
                left = [n for n in geo_text_names(passage) if n not in m]
                if left:
                    r2, m2 = match_streets(layers, left, area, distinct_only=distinct,
                                           generic_ok=False)
                    r += [i for i in r2 if i not in r]
                    m += m2
            if r or b:
                if out["source_doc"] is None:
                    out.update(source="document", source_doc=doc_id, quote=passage[:300])
                    used = a2
                roads += [i for i in r if i not in roads]
                matched += [n for n in m if n not in matched]
                pois += [x for x in b if all(x["id"] != y["id"] for y in pois)]
    if pois:
        out.update(precision="building", pois=pois[:12],
                   evidence="; ".join(dict.fromkeys(_poi_label(p) for p in pois[:12])))
    if roads:
        out["roads"] = roads
        if not pois:
            out.update(precision="street", evidence="; ".join(matched))
    if pois or roads:
        # The ward the building or street stands in, when the record gave a
        # whole body, zone or pincode, or several wards.
        pt = pois[0]["pt"] if pois else _roads_mid(layers, roads)
        # Within the wards the match was made in: a road code's ward 4 stays
        # ward 4 even where the road runs on into ward 5.
        among = used if used and all(x in layers.units for x in used) and (
            len(used) > 1 or used[0] != out["unit_id"]) else None
        u = layers.unit_at(pt, among) if hasattr(layers, "unit_at") else None
        if u is None and among:
            u = among[0]
        if u and (out["unit_id"] is None or out["unit_id"] not in layers.units
                  or layers.units[out["unit_id"]]["props"]["group"] not in ("ward", "ulb_ward", "panchayat")
                  or among):
            out["unit_id"] = u
            grp = ("ward", "ulb_ward")
            if among and len(among) > 1 and all(layers.units[x]["props"].get("group") in grp for x in among):
                out["ward"] = ",".join(str(layers.units[x]["props"].get("ward")) for x in among)
            elif layers.units[u]["props"].get("group") in grp:
                out["ward"] = str(layers.units[u]["props"].get("ward"))
        if out.get("source") != "document":
            out["source_doc"] = None
    if out.get("unit_id") in layers.units and out["precision"] != "zone":
        p = layers.units[out["unit_id"]]["props"]
        out["zone"] = out["zone"] or p.get("zone")
        if p.get("group") == "ward" and not out["ward"]:
            out["ward"] = str(p.get("ward"))
    out["pincode"] = out.get("pincode") or (str(t.get("pincode") or "").strip() or None)
    lat, lng = _point(layers, out)
    out["lat"], out["lng"] = lat, lng
    return out


_KIND_LABEL = {"school": "school", "health": "health centre", "park": "park", "hall": "hall",
               "cemetery": "burial ground", "market": "market", "amma": "Amma Unavagam",
               "toilet": "public toilet", "shelter": "bus shelter", "bus": "bus stand",
               "office": "office", "anganwadi": "anganwadi", "police": "police station",
               "fire": "fire station", "worship": "place of worship", "library": "library"}


def _poi_label(p: dict) -> str:
    """"Thangal Park", "Periyar Nagar (health centre)", or for a building
    the layer does not name, "park on Devaraj Nagar 2nd Main Road"."""
    from .geo_poi import FAC_WORDS, words
    kind = _KIND_LABEL.get(p["kind"], p["kind"])
    if p.get("via"):
        return f"{kind} on {p['via']}"
    if not p["name"]:
        return kind
    return p["name"] if any(w in FAC_WORDS for w in words(p["name"])) else f"{p['name']} ({kind})"


def _roads_mid(layers: Layers, roads: list[int]):
    from shapely.ops import unary_union
    g = unary_union([layers.road_geom[i] for i in roads])
    return g.interpolate(0.5, normalized=True) if g.geom_type == "LineString" else g.representative_point()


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
    if out.get("pois"):
        p = out["pois"][0]["pt"]
    elif out.get("roads"):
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


def _candidates(conn, layers: Layers, *, since: str | None, ids: list[str] | None = None):
    """Tenders in scope: a pincode in the CMA, or issued by GCC, Tambaram or
    Avadi. One plain scan, filtered here: an OR across a LIKE and a pincode
    list sends SQLite's planner to the status index (see docs/RECURRING.md)."""
    sql = f"SELECT {_COLS} FROM tenders"
    params: tuple = ()
    if ids:
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            for row in conn.execute(f"{sql} WHERE tender_id IN ({','.join('?' * len(chunk))})", chunk):
                t = dict(zip([c.strip() for c in _COLS.split(",")], row))
                pin = str(t["pincode"] or "").strip()
                if pin in layers.pincode or body_of(t["organisation_chain"])[0] \
                        or ulb_of(layers, t["organisation_chain"]):
                    yield t
        return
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


_PASSAGE_TODO = """
SELECT d.id, d.tender_id, x.text, x.extracted_at
  FROM tender_geo g
  JOIN documents d ON d.tender_id = g.tender_id
  JOIN doc_text x ON x.document_id = d.id
  LEFT JOIN geo_doc_passages p ON p.document_id = d.id
 WHERE x.char_count > 0
   AND (p.document_id IS NULL OR p.text_at IS NULL OR p.text_at < x.extracted_at)
"""


def refresh_passages(*, budget_s: float = 1200, batch: int = 200) -> dict:
    """Read the work statements and road lists out of every document of a
    tender in scope whose text is new since it was last read (geo_text).
    Bounded by ``budget_s``; the rest waits for the next run. The first
    fill (1.9 GB of text) is run once by hand with a larger budget."""
    import time
    from . import geo_text
    from .config import load_config
    from .db import connect
    from .series import _retry
    cfg = load_config()
    reader = connect(cfg.db_path, read_only=True)
    # The stage sweep and the scrapers hold the write lock in bursts; a
    # 30-second wait lost the first fill at 236,000 documents.
    writer = connect(cfg.db_path, busy_timeout_ms=120_000)
    ensure(writer)
    writer.commit()
    t0, done, found, rows = time.monotonic(), 0, 0, []

    def flush():
        _retry(writer, lambda: writer.executemany(
            "INSERT OR REPLACE INTO geo_doc_passages VALUES (?,?,?,?)", rows))
        rows.clear()

    for doc_id, tid, text, at in reader.execute(_PASSAGE_TODO):
        try:
            p = geo_text.passages_of(text)
        except Exception as exc:  # noqa: BLE001 - one document, not the run
            log.warning("passages of %s: %s", doc_id, exc)
            p = {"work": [], "lists": []}
        if p["work"] or p["lists"]:
            found += 1
        rows.append((doc_id, tid, json.dumps(p, ensure_ascii=False), at))
        done += 1
        if len(rows) >= batch:
            flush()
            if time.monotonic() - t0 > budget_s:
                break
    if rows:
        flush()
    out = {"documents": done, "with_passages": found, "seconds": round(time.monotonic() - t0)}
    log.info("geo passages: %s", out)
    return out


def _docs_of(reader, tender_id: str) -> list:
    rows = reader.execute("SELECT document_id, passages FROM geo_doc_passages WHERE tender_id=?"
                          " ORDER BY document_id DESC", (tender_id,)).fetchall()
    out = []
    for doc_id, p in rows:
        p = json.loads(p or "{}")
        if p.get("work") or p.get("lists"):
            out.append((doc_id, p))
    return out


def run(*, since: str | None = None, batch: int = 500, passages_budget_s: float = 600,
        ids: list[str] | None = None) -> dict:
    """Place every tender in scope (or those updated since ``since``, or just
    ``ids`` after a fix). New documents' work statements are read first,
    within a budget."""
    import collections
    from .config import load_config
    from .db import connect
    from .series import _retry
    from .util import now_iso
    cfg = load_config()
    reader = connect(cfg.db_path, read_only=True)
    writer = connect(cfg.db_path, busy_timeout_ms=120_000)
    ensure(writer)
    writer.commit()
    if passages_budget_s:
        refresh_passages(budget_s=passages_budget_s)
    layers = Layers()
    have_roads = {r for r, in writer.execute("SELECT road_id FROM geo_roads")}
    have_pois = {r for r, in writer.execute("SELECT poi_id FROM geo_pois")}
    now = now_iso()
    counts = collections.Counter()
    rows, links, new_roads, plinks, new_pois = [], [], [], [], []

    def flush():
        def write():
            writer.executemany(
                "INSERT OR REPLACE INTO tender_geo (tender_id, precision, body, unit_id, ward, zone,"
                " pincode, lat, lng, roads, evidence, year, org, category, value, version, computed_at,"
                " source, source_doc, quote)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            writer.executemany("DELETE FROM tender_geo_roads WHERE tender_id=?",
                               [(r[0],) for r in rows])
            writer.executemany("DELETE FROM tender_geo_pois WHERE tender_id=?",
                               [(r[0],) for r in rows])
            writer.executemany("INSERT OR IGNORE INTO tender_geo_roads VALUES (?,?)", links)
            writer.executemany("INSERT OR IGNORE INTO geo_roads VALUES (?,?,?,?,?)", new_roads)
            writer.executemany("INSERT OR IGNORE INTO tender_geo_pois VALUES (?,?)", plinks)
            writer.executemany("INSERT OR REPLACE INTO geo_pois VALUES (?,?,?,?,?,?)", new_pois)
        _retry(writer, write)
        for x in (rows, links, new_roads, plinks, new_pois):
            x.clear()

    for t in _candidates(reader, layers, since=since, ids=ids):
        counts["scope"] += 1
        try:
            g = locate(layers, t, docs=_docs_of(reader, t["tender_id"]))
        except Exception as exc:  # noqa: BLE001 - one record, not the run
            counts["error"] += 1
            if counts["error"] <= 5:
                log.warning("geo: %s: %s", t["tender_id"], exc)
            continue
        if g is None:
            counts["none"] += 1
            continue
        counts[g["precision"]] += 1
        if g["source"] == "document":
            counts["from_document"] += 1
        road_ids = [layers.roads[i]["id"] for i in g["roads"]]
        for i in g["roads"]:
            rid = layers.roads[i]["id"]
            links.append((t["tender_id"], rid))
            if rid not in have_roads:
                have_roads.add(rid)
                new_roads.append((rid, layers.roads[i]["name"], layers.roads[i]["highway"],
                                  g["unit_id"], json.dumps(_simplified(layers.road_geom[i]))))
        for b in g["pois"]:
            plinks.append((t["tender_id"], b["id"]))
            if b["id"] not in have_pois:
                have_pois.add(b["id"])
                new_pois.append((b["id"], b["name"] or (f"{_KIND_LABEL.get(b['kind'], b['kind'])} on {b['street']}"
                                                        if b.get("street") else _KIND_LABEL.get(b["kind"], b["kind"])),
                                 b["kind"], layers.unit_at(b["pt"]),
                                 round(b["pt"].y, 6), round(b["pt"].x, 6)))
        org = (t["organisation_chain"] or "").split("||")[0].strip() or None
        year = int(t["published_date"][:4]) if (t["published_date"] or "")[:4].isdigit() else None
        rows.append((t["tender_id"], g["precision"], g["body"], g["unit_id"], g["ward"], g["zone"],
                     g["pincode"], g["lat"], g["lng"], json.dumps(road_ids) if road_ids else None,
                     (g["evidence"] or "")[:300] or None, year, org, t["tender_category"],
                     t["tender_value_num"], VERSION, now, g["source"], g["source_doc"],
                     (g["quote"] or None)))
        if len(rows) >= batch:
            flush()
            if counts["scope"] % 20000 < batch:
                log.info("geo: %s", dict(counts))
    flush()
    out = dict(counts)
    # Only a full run removes what it did not reach. (On 2026-11-13 a run for
    # 1,241 ids took this branch because a loop variable had reused the name
    # `ids`, and removed every other tender's placement.)
    if since is None and ids is None:
        # Placements from an earlier version that this run did not reach
        # (out of scope now) would linger; a full run replaces them.
        _retry(writer, lambda: writer.execute(
            "DELETE FROM tender_geo WHERE computed_at < ?", (now,)))
        _retry(writer, lambda: writer.execute(
            "DELETE FROM tender_geo_roads WHERE tender_id NOT IN (SELECT tender_id FROM tender_geo)"))
        _retry(writer, lambda: writer.execute(
            "DELETE FROM tender_geo_pois WHERE tender_id NOT IN (SELECT tender_id FROM tender_geo)"))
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
