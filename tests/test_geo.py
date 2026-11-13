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


# --- Documents, buildings, and the rules that keep them honest ---------------

from shapely.geometry import Point

from tenders import geo_poi, geo_text

# 2026_CoC_722008_1, page 135 of 138, as the PDF's text layer gives it.
ROAD_LIST = ("Signature of Tenderer\n135\nLIST OF ROAD\nRoad\nS.no Zone Dn Name of the Road Length in\nM\n"
             "North Usman Road\n1 9 113 (Bazullah road jn to 700\nDr.MGR Salai jn)\n2 9 110 70 Feet Scheme "
             "Road 350\nMahalingapuram main\n3 9 110 700\nroad\nNorth Usman Road\n4 10 136 (Pangal park to "
             "Bazullah 450\nroad jn)\nRangarajapuram Main\n5 10 134 530\nRoad\nTOTAL 2730.00\nSignature of "
             "Tenderer")


def test_a_road_list_deep_in_a_document_gives_its_roads_and_ward_column():
    [lst] = geo_text.road_lists(ROAD_LIST)
    assert lst["wards"] == [113, 110, 136, 134] and lst["zones"] == [9, 10]
    # The stretch "(Bazullah road jn to Dr.MGR Salai jn)" is not a road worked on.
    assert geo.street_phrases(lst["text"]) == ["North Usman Road", "70 Feet Scheme Road",
                                               "Mahalingapuram main road", "Rangarajapuram Main Road"]


def test_a_work_statement_is_read_and_a_bidders_address_is_not():
    text = ("FROM TO | The DEE/HQ, M/s Omicrons | Greater Chennai Corporation, No52/22, North Mada Street, "
            "| Sub:E-Tender- | Replacement of 9 nos of damaged Kiosk pillar box in ward 89,90 | Rate to be reduced")
    [w] = geo_text.work_passages(text)
    assert w.startswith("E-Tender- Replacement of 9 nos") and "Mada" not in w
    assert geo_text.without_addresses("M/s X, No 52/22, North Mada Street, Nungambakkam",
                                      ["North Mada Street"]) == []


def test_zone_and_ward_lists_and_ranges():
    assert geo.zones_in("Relaying 5 no.s of Bus Route BT Roads in Zone-9 10.") == [9, 10]
    assert geo.zones_in("ZONE-IX & X") == [9, 10] and geo.zones_in("Zone 9 to 11") == [9, 10, 11]
    assert geo.zones_in("zone 6 2 Nos of pumps") == [6]
    assert geo.wards_in("DN 192 TO 200 UNIT 44") == list(range(192, 201))
    assert geo.wards_in("Dn-25,26 and 27") == [25, 26, 27]


def test_spellings_match_but_a_bare_or_cut_down_name_does_not():
    pool = {geo.road_key("Gangai Amman Koil Street"): [1], geo.road_key("Perumal Koil Cross Street"): [2],
            geo.road_key("Mettukuppam Perumal Koil Street"): [3]}
    assert geo._hit(pool, "Gangaiamman Kovil Street") == [1]
    assert geo._hit(pool, "2nd Main Road") is None                       # generic
    assert geo._hit(pool, "Perumal Koil Street", localities={"mettukuppam"}) == [3]
    assert geo._hit(pool, "Perumal Koil Street", localities=set()) is None
    assert list(geo._variants("Chelliamman Koil Cross Street", {"sembium"})) == ["Chelliamman Koil Cross Street"]
    assert "Redhills Road" in list(geo._variants("Sembium Redhills Road", {"sembium"}))


class _Gap:
    def __init__(self, *lines):
        self.road_geom = [LineString(x) for x in lines]


def test_a_gap_in_one_road_is_one_street_two_far_apart_are_two():
    # ~1 km apart: one Salai with a gap in the layer; one Street twice.
    g = _Gap([(80.240, 13.06), (80.243, 13.06)], [(80.252, 13.06), (80.256, 13.06)])
    assert geo._one_place(g, [0, 1], "Uthamar Gandhi Salai")
    assert not geo._one_place(g, [0, 1], "Perumal Koil Street")


def _b(name, kind, x=80.0, y=13.0):
    return geo_poi._record(1, name, kind, Point(x, y), "test", None, {"koyambedu", "andarkuppam"})


def test_a_building_is_named_beside_its_kind_and_never_by_a_kind_word_alone():
    def hit(b, text):
        return geo_poi.match_by_name([b], text, geo_poi.kinds_in(text))
    assert hit(_b("Thangal Park", "park"), "Gallery work for Thangal Park at Pudur in Division-80")
    assert not hit(_b("Koyambedu", "health"), "Koyambedu Burial Ground and Natesan Nagar UPHC")
    assert hit(_b("Koyambedu Crematorium", "cemetery"), "works at Koyambedu Burial Ground in Dn 127")
    assert not hit(_b("PUMS, ANDARKUPPAM", "school"),
                   "AMMA UNAVAGAM FOR ANDARKUPPAM REDHILLS ROAD (NEAR BY CMS ) IN DN-16")
    assert not hit(_b("Sector 10 Ground", "park"), "Maintenance of Sivan Park at 8th Sector")
    assert not hit(_b("Apollo Hospital", "health"), "(Madhya kailash to Appollo Hospital Jn) of OMR")
    assert _b("Government Girls Higher Secondary Schoo", "school")["words"] == []
    assert not geo_poi.kinds_in("Laying of tiles at School Road")           # a road, not a school


def test_another_works_statement_in_the_file_is_not_read():
    docs = [(1, {"work": ["Demolition and Re-Construction Of Storm Water Drain Top Slab at School Road"],
                 "lists": []})]
    title = "Minor repairs works assured minimum facility to be provided in polling booths in div-110"
    assert list(geo._doc_texts(title, docs)) == []
    docs = [(2, {"work": ["Construction of Urban Health Sub Center at Thandurai Gandhi Nagar in Ward no 18"],
                 "lists": []})]
    assert list(geo._doc_texts("Construction of Urban Health Sub - Center at VOC Street Ward No.36",
                               docs)) == []


def test_a_title_that_names_no_work_takes_the_documents_statement():
    docs = [(1, {"work": ["Providing and Laying Cement Concrete Road at Anna Durai 1st Cross Street 009004R0265"],
                 "lists": []})]
    assert len(list(geo._doc_texts("TCMC - Special Fund 2025-26 Package No.22", docs))) == 1


def test_road_codes_give_the_ward():
    from tenders.geo_streetlist import code_wards
    assert code_wards("Anna Durai 1st Cross Street 009004R0265, Anna Road 009011R0844") == [4, 11]
    assert code_wards("Stuvertpet 1st Cross Street 013012R191") == [12]


def test_a_tambaram_municipality_ward_is_trusted_from_2022_only():
    L = _Layers()
    L.ward_of[("tambaram", 32)] = "gcc_w064"            # any ward outline will do
    t = {"organisation_chain": "MAWS||Tambaram Municipality", "title": "Drain in Ward No 32",
         "published_date": "2024-03-01"}
    assert geo.locate(L, t)["precision"] == "ward"
    L.body_unit["tambaram"] = "gcc"
    g = geo.locate(L, dict(t, published_date="2019-03-01"))
    assert g["precision"] == "local_body"


def test_every_council_s_way_of_writing_a_ward_is_read(tmp_path):
    import json as _j
    from tenders.geo_streetlist import StreetList
    d = tmp_path / "tnurban"
    d.mkdir()
    for org, name, wards in (("24", "AVADI CITY MUNICIPAL CORPORATION", ["WARD-OOB", "WD-01"]),
                             ("21", "MARAIMALAI NAGAR MUNICIPALITY", ["WARD 10", "GOVT"]),
                             ("25", "TAMBARAM CITY MUNICIPAL CORPORATION", ["WARD-07", "WAY SIDE"])):
        (d / f"{org}.json").write_text(_j.dumps({"org": org, "name": name, "wards": [
            {"name": w, "streets": [{"name": "Gandhi Street"}]} for w in wards]}))
    sl = StreetList(tmp_path, geo.road_key, geo.loose_key, geo.name_key, {"maraimalainagar"})
    assert {b: c["wards"] for b, c in sl.councils.items()} == {"avadi": 1, "maraimalainagar": 1, "tambaram": 1}
    assert sl.wards_of("avadi", geo.road_key("Gandhi Street"), "") == {1}


def test_a_run_for_some_tenders_leaves_every_other_placement_alone(tmp_path, monkeypatch):
    """2026-11-13: run(ids=...) for 1,241 tenders removed the other 159,650
    placements, because the loop had reused the name `ids` for road ids."""
    import sqlite3 as _sq
    from types import SimpleNamespace

    from tenders.db import init_db
    db = tmp_path / "t.db"
    init_db(db)
    c = _sq.connect(db)
    for tid in ("A", "B"):
        c.execute("INSERT INTO tenders (tender_id, title, source, status, first_seen_at, last_updated_at,"
                  " organisation_chain, published_date) VALUES (?, 'x', 'scraped', 'detailed', 'x', 'x',"
                  " 'Corporation of Chennai||x', '2025-01-01')", (tid,))
    geo.ensure(c)
    c.execute("INSERT INTO tender_geo (tender_id, precision, computed_at) VALUES ('B', 'ward', '2000')")
    c.commit()
    c.close()

    class FakeLayers:
        roads, pincode, ulb_units = [], {}, {}

        def unit_at(self, *a):
            return None

    monkeypatch.setattr("tenders.config.load_config", lambda: SimpleNamespace(db_path=db))
    monkeypatch.setattr(geo, "Layers", FakeLayers)
    monkeypatch.setattr(geo, "locate", lambda L, t, docs=None: {
        "precision": "local_body", "body": "gcc", "unit_id": "gcc", "ward": None, "zone": None,
        "pincode": None, "lat": None, "lng": None, "roads": [], "pois": [], "evidence": None,
        "source": "title", "source_doc": None, "quote": None})
    geo.run(ids=["A"], passages_budget_s=0)
    c = _sq.connect(db)
    assert {r[0] for r in c.execute("SELECT tender_id FROM tender_geo")} == {"A", "B"}
