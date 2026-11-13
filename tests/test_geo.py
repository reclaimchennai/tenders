"""Placing tenders on the map (geo.py). Titles are real ones from the archive."""

from __future__ import annotations

from shapely.geometry import LineString, box

from tenders import geo
from tenders.geo import (_hit, body_of, name_key, road_key, street_phrases, wards_in,
                         zones_in)


def test_ward_and_zone_in_the_ways_titles_write_them():
    assert wards_in("Various locations in Div-64,Unit-15,Zone-6") == [64]
    assert wards_in("UPHC at trustpuram 10th street in dn -112,Unit-26,Zone-9") == [112]
    assert wards_in("Telugu Colony in ward No 2.") == [2]
    assert wards_in("burst works at ward 5,6,7,8 in tcmc zone1") == [5, 6, 7, 8]
    assert wards_in("Division of Labour") == []
    assert zones_in("in ward No 63 in Zone V in Tambaram") == [5]
    assert zones_in("Div-64,Unit-15,Zone-6") == [6]


def test_street_names_start_after_the_last_stop_word():
    assert street_phrases("Construction of SWD , Culvert and Road at Bharathiyar Street and "
                          "Vedan Kannapar Street in ward No 63") == ["Bharathiyar Street",
                                                                   "Vedan Kannapar Street"]
    assert street_phrases("Repairs to UPHC at trustpuram 10th street in dn -112") == ["trustpuram 10th street"]
    # The second street is in the same colony as the first.
    assert street_phrases("patch work at GKM Colony 34th street, 36th street and Various locations") \
        == ["GKM Colony 34th street", "GKM Colony 36th street"]


def test_road_names_compare_without_punctuation_ordinals_or_initials():
    assert road_key("G.K.M. Colony 36th Street") == road_key("GKM Colony 36th street")
    assert road_key("Annai Indira Nagar II Street") == road_key("Annai Indira Nagar 2nd Street")
    assert road_key("Anna Salai") == road_key("Anna Road")


def test_a_close_spelling_matches_but_a_different_number_or_word_does_not():
    pool = {road_key("Bharathiar Street"): [1], road_key("GKM Colony 43rd Street"): [2],
            road_key("Anna Ninaivu Nagar EB Salai"): [3]}
    assert _hit(pool, "Bharathiyar Street") == [1]
    assert _hit(pool, "GKM Colony 36th Street") is None
    assert _hit(pool, "Anna Ninaivu Nagar Main Road") is None


def test_only_the_corporation_numbers_its_wards_on_the_mapped_scheme():
    assert body_of("Corporation of Chennai||Regional office Central ,CoC") == ("gcc", True)
    assert body_of("Directorate Of Municipal Administration||Tambaram City Municipal Corporation") \
        == ("tambaram", True)
    # The old municipality's ward 32 is not the corporation's ward 32.
    assert body_of("MAWS||Tambaram Municipality") == ("tambaram", False)
    assert name_key("Gummidi oondi") == "gummidioondi"


class _Layers:
    """Two GCC wards in zone VI, one with GKM Colony 34th Street through it."""

    def __init__(self):
        w64, w65 = box(80.20, 13.10, 80.22, 13.12), box(80.22, 13.10, 80.24, 13.12)
        self.units = {
            "gcc_w064": {"props": {"group": "ward", "ward": 64, "zone": "VI", "corporation": "gcc"}, "geom": w64},
            "gcc_w065": {"props": {"group": "ward", "ward": 65, "zone": "VI", "corporation": "gcc"}, "geom": w65},
            "gcc": {"props": {"group": "corporation", "id": "gcc"}, "geom": w64.union(w65)},
        }
        self.ward_of = {("gcc", 64): "gcc_w064", ("gcc", 65): "gcc_w065"}
        self.zone_wards = {6: ["gcc_w064", "gcc_w065"]}
        self.body_unit = {"gcc": "gcc"}
        self.ulb_units, self.panchayat, self.pincode = {}, {}, {}
        self.roads = [{"id": 7, "name": "G.K.M. Colony 34th Street", "key": road_key("G.K.M. Colony 34th Street"),
                       "src": "chennai", "highway": None}]
        self.road_geom = [LineString([(80.205, 13.105), (80.215, 13.115)])]

    def roads_in(self, uid):
        return {self.roads[0]["key"]: [0]} if uid == "gcc_w064" else {}

    def zone_point(self, z):
        return self.units["gcc_w064"]["geom"].representative_point()


def test_a_street_is_placed_only_inside_the_ward_the_title_gives():
    L = _Layers()
    t = {"organisation_chain": "Corporation of Chennai||x",
         "title": "Attending CC patch work at GKM Colony 34th street in Div-64,Unit-15,Zone-6"}
    g = geo.locate(L, t)
    assert g["precision"] == "street" and g["unit_id"] == "gcc_w064" and g["roads"] == [0]
    # The same street in ward 65 is not on the map there: ward level only.
    g = geo.locate(L, dict(t, title="patch work at GKM Colony 34th street in Div-65, Zone-6"))
    assert g["precision"] == "ward" and g["unit_id"] == "gcc_w065"


def test_a_ward_whose_zone_disagrees_is_not_trusted_nor_the_zone():
    L = _Layers()
    L.zone_wards[9] = ["gcc_w065"]
    g = geo.locate(L, {"organisation_chain": "Corporation of Chennai||x",
                       "title": "Repairs in Div-64, Zone-9"})
    assert g["precision"] == "local_body"
    g = geo.locate(L, {"organisation_chain": "Corporation of Chennai||x", "title": "Repairs in Zone-6"})
    assert g["precision"] == "zone"


# --- The tender page's "Where" and the map's bidder filter -------------------

import sqlite3

from tenders.web import mapdata, mapthumb


def _units_fixture():
    sq = lambda x0, y0, d: [[[x0, y0], [x0 + d, y0], [x0 + d, y0 + d], [x0, y0 + d], [x0, y0]]]
    feats = {
        "gcc_w064": ({"id": "gcc_w064", "g": "ward", "b": "gcc", "w": "64", "z": "VI"}, sq(80.20, 13.10, 0.02)),
        "gcc_w065": ({"id": "gcc_w065", "g": "ward", "b": "gcc", "w": "65", "z": "VI"}, sq(80.22, 13.10, 0.02)),
        "far": ({"id": "far", "g": "ward", "b": "gcc", "w": "1", "z": "I"}, sq(81.0, 14.0, 0.02)),
        "pin_600035": ({"id": "pin_600035", "g": "pincode", "n": "600035"}, sq(80.2, 13.1, 0.05)),
    }
    return {k: (p, r, mapthumb._bbox(r)) for k, (p, r) in feats.items()}


def _db():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    geo.ensure(c)
    c.execute("CREATE TABLE tender_bids (tender_id TEXT, bid_number TEXT, bidder TEXT)")
    c.execute("CREATE TABLE tenders (tender_id TEXT, title TEXT, published_date TEXT,"
              " tender_value_num REAL, status TEXT, awarded_to TEXT)")
    c.executemany("INSERT INTO tenders (tender_id) VALUES (?)", [("A",), ("B",), ("C",), ("D",)])
    c.executemany("INSERT INTO tender_geo (tender_id, precision, body, unit_id, ward, zone, pincode,"
                  " evidence, year) VALUES (?,?,?,?,?,?,?,?,?)", [
                      ("A", "street", "gcc", "gcc_w064", "64", "VI", None, "GKM COLONY 34TH STREET", 2024),
                      ("B", "ward", "gcc", "gcc_w064", "64", "VI", None, "Div-64", 2025),
                      ("C", "zone", "gcc", None, None, "VI", None, "Zone-6", 2025),
                      ("D", "pincode", None, None, None, None, "600035", "pincode 600035", 2025)])
    c.execute("INSERT INTO geo_roads VALUES (7, 'GKM Colony 34th Street', NULL, 'gcc_w064',"
              " '[[80.205, 13.105], [80.215, 13.115]]')")
    c.execute("INSERT INTO tender_geo_roads VALUES ('A', 7)")
    c.executemany("INSERT INTO tender_bids VALUES (?, '1', ?)", [("A", "Sri Ram Constructions"), ("D", "x")])
    return c


def test_where_names_the_ward_the_street_and_how_it_was_placed(monkeypatch):
    monkeypatch.setattr(mapthumb, "_units", _units_fixture)
    c = _db()
    p = mapthumb.place(c, "A")
    assert p["where"] == "GCC ward 64, zone VI" and p["streets"] == ["GKM Colony 34th Street"]
    assert p["map_url"] == "/db/map?unit=gcc_w064" and p["others"] == 1   # B, same ward
    # The ward is filled, the street drawn, the far ward left out of the frame.
    assert p["svg"].count("<path") == 3 and 'stroke="#2f6bff"' in p["svg"]
    assert mapthumb.place(c, "C")["map_url"] == "/db/map?zone=VI"
    assert mapthumb.place(c, "C")["svg"]          # zone VI drawn as its wards
    assert mapthumb.place(c, "D")["where"] == "Pincode 600035"
    assert mapthumb.place(c, "nope") is None


def test_the_map_counts_only_the_tenders_a_bidder_bid_on():
    c = _db()
    u = mapdata.units(c, firm="SRI RAM CONSTRUCTIONS")
    assert u["placed"] == 1 and u["units"]["gcc_w064"][3] == 1
    assert mapdata.tenders(c, unit="gcc_w064", firm="nobody")["total"] == 0
    assert [r["id"] for r in mapdata.tenders(c, unit="gcc_w064", firm="sri ram constructions")["rows"]] == ["A"]
    assert len(mapdata.roads(c, firm="Sri Ram Constructions")["features"]) == 1
