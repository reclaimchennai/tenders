import sqlite3

from tenders.packages import attach, file_number, group_for, summary

ORG = "Corporation of Chennai||Head Quarters,CoC"


def _db(rows):
    c = sqlite3.connect(":memory:")
    c.execute("""CREATE TABLE tenders (tender_id TEXT PRIMARY KEY, reference_number TEXT,
        title TEXT, short_name TEXT, organisation_chain TEXT, tender_value_num REAL,
        tender_value_raw TEXT, published_date TEXT, closing_date TEXT,
        cancelled_at TEXT, awarded_at TEXT)""")
    c.execute("CREATE INDEX idx_tenders_closing ON tenders(closing_date)")
    for r in rows:
        r = {"title": r[0], "short_name": None, "organisation_chain": ORG,
             "tender_value_raw": None, "published_date": "2026-11-24T11:00:00",
             "closing_date": "2026-12-09T15:00:00", "cancelled_at": None,
             "awarded_at": None, **r[1]}
        c.execute(f"INSERT INTO tenders ({','.join(r)}) VALUES ({','.join('?' * len(r))})",
                  list(r.values()))
    return c


# The GCC notice S.P.D.C.No.B1/02064 & 02065/2026, references as the portal has them.
GCC = [
    ("Sardar Patel Road", dict(tender_id="2026_CoC_729410_1", reference_number="S.P.D.C.No.B1/02064-1/2026 -Package -1", tender_value_num=54713500.0)),
    ("Gandhi Nagar", dict(tender_id="2026_CoC_729418_1", reference_number="SPDCNoB1/02064-2/2026/Pack/2", tender_value_num=53364900.0)),
    ("Kottur", dict(tender_id="2026_CoC_730322_1", reference_number="S.P.D.C.No.B1-02064-3-2026-P/3", tender_value_num=35062900.0)),
    ("Besant Nagar", dict(tender_id="2026_CoC_730337_1", reference_number="S.P.D.C.No.B1/2064-4/2026/Pac4", tender_value_num=43058000.0)),
    ("Wallajah Road", dict(tender_id="2026_CoC_730359_1", reference_number="S.P.D.C.NoB1/2065-1/2026/Pac/1", tender_value_num=32654700.0)),
    ("Unrelated, same day", dict(tender_id="2026_CoC_730400_1", reference_number="W.D.C.No.D2/3311/2026", tender_value_num=100.0)),
]


def test_file_number_skips_years_but_not_file_numbers_that_look_like_them():
    assert file_number("S.P.D.C.No.B1/02064-1/2026 -Package -1") == "2064"
    assert file_number("S.P.D.C.No.B1/2064-4/2026/Pac4") == "2064"
    assert file_number("01/2026-2027/107") == "107"
    assert file_number("NA") is None


def test_packages_typed_four_ways_are_one_group():
    c = _db(GCC)
    g = group_for(c, "2026_CoC_730337_1")
    assert [m["tender_id"] for m in g] == ["2026_CoC_729410_1", "2026_CoC_729418_1",
                                          "2026_CoC_730322_1", "2026_CoC_730337_1"]
    assert summary(g)["total"] == 54713500.0 + 53364900.0 + 35062900.0 + 43058000.0


def test_a_tender_on_its_own_has_no_group():
    c = _db(GCC)
    assert group_for(c, "2026_CoC_730400_1") is None
    assert group_for(c, "2026_CoC_730359_1") is None  # file 2065 has one package here


def test_a_different_closing_time_is_a_different_notice():
    rows = GCC[:2] + [("Later", dict(tender_id="2026_CoC_729500_1", reference_number="B1/02064-9/2026",
                                    closing_date="2026-12-20T15:00:00"))]
    assert len(group_for(_db(rows), "2026_CoC_729410_1")) == 2


def test_portal_lots_share_a_base_id_whatever_the_reference_says():
    rows = [("lot", dict(tender_id=f"2026_DMA_726979_{i}", reference_number=None)) for i in (1, 2, 10)]
    g = group_for(_db(rows), "2026_DMA_726979_2")
    assert [m["tender_id"] for m in g] == ["2026_DMA_726979_1", "2026_DMA_726979_2", "2026_DMA_726979_10"]


def test_listing_folds_later_packages_into_the_first_card():
    c = _db(GCC)
    c.row_factory = sqlite3.Row
    rows = [{"tender_id": t} for t in ("2026_CoC_730337_1", "2026_CoC_730400_1", "2026_CoC_729410_1")]
    attach(c, rows)
    assert rows[0]["pkg"]["count"] == 4 and not rows[0].get("pkg_fold")
    assert "pkg" not in rows[1]
    assert rows[2]["pkg_fold"] and rows[2]["pkg"] is rows[0]["pkg"]
