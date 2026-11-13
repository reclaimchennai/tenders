"""Buildings a tender can be placed on (geo.py's `building` precision).

Two sources, both in data/geo:

- TNGIS (scripts/tngis_fetch.py): the state's own layers. GCC's schools,
  parks, Amma Unavagams, toilets, bus shelters, ward and zone offices and
  anganwadis carry no name, only the street and ward they stand on; the
  statewide school list, health facilities, PHC/UPHCs, rural facilities,
  panchayat offices, police and fire stations carry names.
- OpenStreetMap (cma_pois_*.geojsonl): named schools, hospitals, parks,
  halls, burial grounds, markets, temples...

A tender is matched to a building two ways, and only inside the area its
record already gives (ward, zone, panchayat, municipality, pincode):

1. **By name**: every word of the building's own name (not "school",
   "corporation", "chennai") is in the text, beside a word for its kind
   ("Thangal Park", "Victoria Public Hall"). Numbers in the name must agree
   ("Sector 10 Ground" is not the 8th Sector's). A name that is only a
   locality ("Koyambedu") must sit right against its kind ("Koyambedu Burial
   Ground"). A school's level must not contradict ("primary" is not a GHSS).
2. **By kind on a street**: the text names a kind and a street together
   ("UPHC at Raghavareddy 2nd Link Cross Street", "Anganwadi Building at RR
   Colony 3rd Street"), the street is found in the area, and exactly one
   building of that kind stands within 60 m of it.

The same name at two places more than 300 m apart is ambiguous and not used.
"""

from __future__ import annotations

import difflib
import json
import re
from pathlib import Path

# kind -> what a tender calls it
KINDS = {
    # Not "PS", "MS" (mild steel) or "HSC" (a health sub-centre to one
    # department, a higher secondary school to another).
    "school": r"\bschools?\b|\b(?:cps|cms|chs|chss|cmhss|chsss|pups|pums|ghss|ghs|gms|gps|gbhss|gghss)\b",
    "health": r"\bu?phcs?\b|\buchcs?\b|\bchc\b|health\s*(?:cent(?:re|er)s?|sub\s*cent(?:re|er))|"
              r"hospitals?\b|dispensar(?:y|ies)|maternity",
    "park": r"\bparks?\b|play\s*grounds?\b|\bstadium|\bgym\b",
    "hall": r"community\s+(?:hall|cent(?:re|er))|kalyana\s+mandapam|marriage\s+hall|\bhall\b",
    "cemetery": r"burial|cremat|grave\s*yard|cemet|mayana",
    "market": r"\bmarkets?\b|shopping\s+complex",
    "amma": r"amma\s+(?:unavagam|canteen)",
    "toilet": r"\btoilets?\b|public\s+conven",
    "shelter": r"bus\s+shelters?",
    "bus": r"bus\s*(?:stand|terminus|depot|station)",
    "office": r"(?:ward|zonal|zone|division|regional|region|panchayat)\s+office",
    "anganwadi": r"anganwadi|\bicds\b",
    "police": r"police\s+station",
    "fire": r"fire\s+(?:and\s+rescue\s+)?station",
    "worship": r"\btemples?\b|thirukoil|tirukoil|arulmigu|\bchurch\b|\bmosque\b|\bmasjid\b|\bdargah\b",
    "library": r"\blibrar(?:y|ies)\b",
}
_KIND_RX = {k: re.compile(v, re.I) for k, v in KINDS.items()}

# Words of a building's name that say what it is, not which one.
FAC_WORDS = set("""school schools primary middle high higher secondary hr sec girls boys elementary
matriculation matric nursery kindergarten model english medium public cbse cps cms chs chss cmhss
chsss pups pums ghss ghs gms gps gbhss gghss ps ms hss hs union panchayat adi dravidar welfare
hospital hospitals health centre center urban uphc phc uchc chc hsc dispensary maternity clinic
govt government park parks playground play ground garden stadium gym community hall kalyana
mandapam marriage burial cemetery crematorium graveyard market shopping complex amma unavagam
canteen toilet toilets bus shelter stand terminus depot station office ward zonal zone division
regional anganwadi icds police fire rescue temple temples arulmigu thirukoil tirukoil church
mosque masjid dargah library college institute sports ground grounds new old children childrens
kids court courts complex building buildings block mat area memorial""".split())
ORG_WORDS = set("""the of and sri shri thiru corporation chennai greater municipal tamil nadu
tamilnadu tn india indian national state city district pvt ltd limited for at in""".split())
_LEVEL = {"pups": "primary", "ps": "primary", "cps": "primary", "gps": "primary", "primary": "primary",
          "pums": "middle", "ms": "middle", "cms": "middle", "gms": "middle", "middle": "middle",
          "ghs": "high", "hs": "high", "chs": "high", "high": "high",
          "ghss": "hss", "hss": "hss", "chss": "hss", "cmhss": "hss", "gbhss": "hss", "gghss": "hss",
          "chsss": "hss", "higher": "hss"}
_ROAD_WORDS = {"street", "st", "road", "rd", "salai", "avenue", "lane", "cross", "nagar"}
_PLACE_WORDS = {"street", "road", "salai", "avenue", "lane", "cross", "main", "nagar", "colony",
                "puram", "pettai", "pet", "north", "south", "east", "west", "sector", "phase",
                "extension", "extn", "layout", "garden", "gardens", "village", "town"}

# TNGIS layer file -> (kind or None to read per feature, name fields, street field)
TNGIS_LAYERS = [
    ("gcc_schools", "school", (), "street_name"),
    ("schools", "school", ("name",), None),
    ("all_health_facilities", "health", ("facility_name", "facility_type"), None),
    ("phc", "health", ("name",), None),
    ("gcc_parks", "park", (), "street_name"),
    ("basemap_playground", "park", ("name",), None),
    ("gcc_community_hall", "hall", ("address",), "road_name"),
    ("burial_ground", "cemetery", (), None),
    ("gcc_amma_unavagam", "amma", (), "street_name"),
    ("gcc_toilets", "toilet", (), "street_name"),
    ("gcc_bus_shelters", "shelter", (), "street_name"),
    ("gcc_shopping_complex", "market", ("name",), "road_name"),
    ("gcc_office_buildings", "office", ("cat",), "streetname"),
    ("gcc_ward_office", "office", (), "street_name"),
    ("gcc_zone_office", "office", (), "street_name"),
    ("anganwadi_centres", "anganwadi", (), None),
    ("stadiums", "park", ("name",), None),
    ("tnrd_facilities", None, ("facility_name",), None),
    ("village_panchayat_office", "office", ("name",), None),
    ("police_stations", "police", ("ps_name",), None),
    ("fire_stations", "fire", ("name",), None),
]
_TNRD = {"Primary Health Centre": "health", "Bedded Hospital": "health", "Community Health Centre": "health",
         "Higher Secondary School": "school", "High School - General": "school", "High School - Girls": "school",
         "Bus Stand": "bus", "Panchayat Headquarter": "office", "Block Headquarter": "office",
         "Mandi (Notified)": "market"}
_OSM = {"school": {"amenity": {"school", "kindergarten", "college"}, "building": {"school"}},
        "health": {"amenity": {"hospital", "clinic", "doctors"}, "healthcare": None},
        "park": {"leisure": {"park", "garden", "playground", "pitch", "sports_centre", "stadium"}},
        "hall": {"amenity": {"community_centre", "events_venue", "social_centre"}},
        "cemetery": {"landuse": {"cemetery"}, "amenity": {"grave_yard", "crematorium"}},
        "market": {"amenity": {"marketplace"}}, "library": {"amenity": {"library"}},
        "bus": {"amenity": {"bus_station"}}, "toilet": {"amenity": {"toilets"}},
        "worship": {"amenity": {"place_of_worship"}}, "police": {"amenity": {"police"}},
        "fire": {"amenity": {"fire_station"}}}


def words(s: str | None) -> list[str]:
    return re.findall(r"[a-z0-9]+", (s or "").lower())


def _osm_tag(p: dict, k: str):
    v = p.get(k)
    if v:
        return v
    m = re.search(r'"%s"=>"([^"]*)"' % k, p.get("other_tags") or "")
    return m.group(1) if m else None


def _osm_kind(p: dict) -> str | None:
    for kind, spec in _OSM.items():
        for key, vals in spec.items():
            v = _osm_tag(p, key)
            if v and (vals is None or v in vals):
                return kind
    return None


def _record(pid, name, kind, pt, src, street, localities):
    # "3rd block park": an ordinal is a number, never the name.
    ws = [re.sub(r"^(\d+)(?:st|nd|rd|th)$", r"\1", w) for w in words(name)]
    # Not the words of its kind, nor a kind word cut short by the layer
    # ("Government Girls Higher Secondary Schoo"), nor road words: what is
    # left is the name. "PUMS - K K Nagar" has none and is never matched.
    name_words = [w for w in ws if not w.isdigit() and len(w) >= 3
                  and w not in ORG_WORDS and w not in FAC_WORDS and w not in _PLACE_WORDS
                  and not any(len(f) >= 5 and f.startswith(w) for f in FAC_WORDS)]
    level = {_LEVEL[w] for w in ws if w in _LEVEL} if kind == "school" else set()
    return {"id": pid, "name": name, "kind": kind, "pt": pt, "src": src, "street": street,
            "words": name_words, "nums": [w for w in ws if w.isdigit()],
            "local": bool(name_words) and all(w in localities for w in name_words),
            "level": level}


def load(root: Path, localities: set[str]) -> list[dict]:
    """Every building, TNGIS first (its order fixes the negative ids)."""
    from shapely.geometry import shape
    out = []
    tdir = root / "tngis"
    for n, (fname, kind, name_fields, street_field) in enumerate(TNGIS_LAYERS):
        path = tdir / f"{fname}.geojson"
        if not path.exists():
            continue
        for seq, f in enumerate(json.loads(path.read_text())["features"]):
            p = f.get("properties") or {}
            k = kind or _TNRD.get(p.get("sub_category"))
            if not k or not f.get("geometry"):
                continue
            try:
                pt = shape(f["geometry"]).representative_point()
            except Exception:  # noqa: BLE001
                continue
            name = " ".join(str(p[x]) for x in name_fields if p.get(x)) or None
            if fname == "tnrd_facilities" and name and p.get("sub_category"):
                name = f"{name} {p['sub_category']}"
            if fname == "village_panchayat_office" and name:
                name = f"{name} Panchayat Office"
            oid = p.get("object_id") or seq
            out.append(_record(-(n * 1_000_000 + int(oid) % 1_000_000), name, k, pt,
                               f"tngis:{fname}", p.get(street_field) if street_field else None,
                               localities))
    for fn, typ in (("cma_pois_pt.geojsonl", 0), ("cma_pois_poly.geojsonl", None)):
        path = root / fn
        if not path.exists():
            continue
        with open(path) as fh:
            for line in fh:
                line = line.strip().rstrip(",")
                if not line.startswith("{"):
                    continue
                f = json.loads(line)
                p = f["properties"]
                kind = _osm_kind(p)
                if not kind or not p.get("name") or not f.get("geometry"):
                    continue
                if typ is None:
                    oid, t = (p.get("osm_id"), 2) if p.get("osm_id") else (p.get("osm_way_id"), 1)
                else:
                    oid, t = p.get("osm_id"), 0
                if not oid:
                    continue
                try:
                    pt = shape(f["geometry"]).representative_point()
                except Exception:  # noqa: BLE001 - an unclosed ring in OSM
                    continue
                rec = _record(int(oid) * 4 + t, p["name"], kind, pt, "osm", None, localities)
                if rec["words"]:      # an unnamed OSM building cannot be matched by name
                    out.append(rec)
    return out


# ---------------------------------------------------------------------------

def kinds_in(text: str) -> dict[str, list[tuple[int, int]]]:
    """Kind -> spans where the text names one. "School Road", "Church Street"
    and "Park Avenue" name a road, not the building."""
    out: dict[str, list[tuple[int, int]]] = {}
    for kind, rx in _KIND_RX.items():
        for m in rx.finditer(text or ""):
            nxt = re.match(r"\s*([A-Za-z]+)", text[m.end():])
            if nxt and nxt.group(1).lower() in _ROAD_WORDS:
                continue
            out.setdefault(kind, []).append((m.start(), m.end()))
    return out


def _close(a: str, b: str) -> bool:
    return a == b or (len(a) >= 5 and len(b) >= 5 and a[0] == b[0]
                      and difflib.SequenceMatcher(None, a, b).ratio() >= 0.85)


def match_by_name(cands: list[dict], text: str, kinds: dict) -> list[tuple[dict, tuple]]:
    """(building, title token span) for each building named in the text."""
    toks = [(m.group(0).lower(), m.start(), m.end()) for m in re.finditer(r"[A-Za-z0-9]+", text)]
    tw = [t[0] for t in toks]
    nums = {w for w in tw if w.isdigit()}
    kind_tok = {}      # kind -> token indexes naming it
    for kind, spans in kinds.items():
        for s, e in spans:
            kind_tok.setdefault(kind, set()).update(
                i for i, (_, ts, te) in enumerate(toks) if ts >= s and te <= e)
    title_level = {_LEVEL[w] for w in tw if w in _LEVEL}
    hits = []
    for b in cands:
        if b["kind"] not in kind_tok or not b["words"]:
            continue
        if any(n not in nums for n in b["nums"]):
            continue
        if b["level"] and title_level and not (b["level"] & title_level):
            continue
        idx = []
        for w in b["words"]:
            j = next((i for i, t in enumerate(tw) if _close(t, w) and i not in idx), None)
            if j is None:
                break
            idx.append(j)
        else:
            lo, hi = min(idx), max(idx)
            if hi - lo > len(idx) + 1:
                continue                      # scattered words are not a name
            # "(Madhya Kailash to Appollo Hospital Jn)" is where a stretch of
            # road ends, not the work's site.
            after = next((tw[j] for j in range(hi + 1, min(hi + 4, len(tw))) if tw[j] not in FAC_WORDS), "")
            before = tw[lo - 1] if lo else ""
            if after in ("jn", "junction", "junc", "signal") or before in ("to", "from", "upto", "till"):
                continue
            kt = kind_tok[b["kind"]]
            if b["local"]:
                # Only a locality: its kind must touch it, before or after.
                if not (hi + 1 in kt or lo - 1 in kt or (hi + 2 in kt and hi + 1 in kt)):
                    continue
            else:
                # Its kind within three words, with no road between them:
                # "Andarkuppam Redhills Road (near by CMS)" is the road, not
                # a school called Andarkuppam.
                near = [k for k in kt if lo - 3 <= k <= hi + 3]
                if not any(not any(tw[j] in _ROAD_WORDS - {"nagar"}
                                   for j in range(min(k, lo) + 1, max(k, hi)))
                           for k in near):
                    continue
            hits.append((b, (lo, hi)))
    return hits


def match_on_street(cands: list[dict], text: str, kinds: dict, street_spans: list[tuple],
                    road_geoms: dict, metres: float = 60) -> list[tuple[dict, str]]:
    """(building, street) where the text names a kind beside a street it
    matched, and one building of that kind stands on that street."""
    out = []
    deg = metres / 111_000
    for kind, spans in kinds.items():
        pool = [b for b in cands if b["kind"] == kind]
        if not pool:
            continue
        for ks, ke in spans:
            for name, (ss, se) in street_spans:
                # "UPHC at X Street" / "X Street Park": within ~80 characters.
                if not (0 <= ss - ke <= 80 or 0 <= ks - se <= 30):
                    continue
                g = road_geoms.get(name)
                if g is None:
                    continue
                near = [b for b in pool if b["pt"].distance(g) <= deg]
                # One building, or one site drawn twice (a point and an outline).
                if near and all(b["pt"].distance(near[0]["pt"]) <= 300 / 111_000 for b in near):
                    out.append((near[0], name))
    return out


def one_site(hits: list[dict], metres: float = 300) -> list[dict]:
    """Group buildings within `metres` of each other as one site. A name that
    lands on two sites farther apart is dropped (ambiguous)."""
    by_name: dict[tuple, list[dict]] = {}
    for b in hits:
        by_name.setdefault((b["kind"], tuple(b["words"]) or b["id"]), []).append(b)
    keep = []
    deg = metres / 111_000
    for group in by_name.values():
        base = group[0]
        if all(b["pt"].distance(base["pt"]) <= deg for b in group):
            keep.append(base)
    sites = []
    for b in keep:
        if not any(b["pt"].distance(s["pt"]) <= deg for s in sites):
            sites.append(b)
    return sites
