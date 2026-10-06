"""Identical bids and the measures built on them (/db).

Each test pins a decision that, made the other way, would put a wrong number
in front of readers looking at a press allegation of cartelisation.
"""

from __future__ import annotations

import sqlite3

from tenders.db import init_db
from tenders.web import procurement_collusion as pc

ORG = "Corporation of Chennai"


def _db(tmp_path, tenders):
    db = tmp_path / "t.db"
    init_db(db, backup=False)
    c = sqlite3.connect(db)
    for tid, est, bids in tenders:
        c.execute("INSERT INTO tenders (tender_id, title, tender_value_num, published_date,"
                  " organisation_chain, status, first_seen_at, last_updated_at)"
                  " VALUES (?, 'Road cut restoration', ?, '2026-07-28T17:00:00', ?,"
                  " 'detailed', '', '')", (tid, est, f"{ORG}||Regional office South,CoC"))
        for i, (firm, v, status, rank) in enumerate(bids):
            c.execute("INSERT INTO tender_bids (tender_id, bid_number, bidder, value_num,"
                      " status, rank) VALUES (?, ?, ?, ?, ?, ?)",
                      (tid, f"{tid}-{i}", firm, v, status, rank))
    c.commit()
    c.row_factory = sqlite3.Row
    return c


def test_a_tied_losing_group_is_told_apart_from_a_tie_for_lowest(tmp_path):
    """2026_CoC_689091_1: four firms tied at 4.99% below and lost to one at
    14.99% below. That is the shape cover bidding leaves, and it is a different
    claim from a tie for L1, which hands the choice of winner to the
    department."""
    c = _db(tmp_path, [
        ("T1", 210983, [("A", 200454.64, "Accepted", "L2"), ("B", 200454.64, "Accepted", "L2"),
                        ("C", 179356.38, "Accepted", "L1")]),
        ("T2", 105491, [("A", 100227.32, "Accepted", "L1"), ("B", 100227.32, "Accepted", "L1")]),
        ("T3", 100000, [("A", 95000, "Accepted", "L1"), ("D", 97000, "Accepted", "L2")]),
    ])
    d = pc.build(c, [ORG])
    s = d["stats"][0]
    assert (s["contested"], s["ident"], s["cover"], s["l1tie"], s["allsame"]) == (3, 2, 1, 1, 1)
    assert [(g["firms"], g["n"]) for g in d["groups"]] == [(["A", "B"], 2)], \
        "the same set tying in two tenders is a recurring group"
    assert {(p["a"], p["b"], p["n"]) for p in d["pairs"]} == {("A", "B", 2)}


def test_identical_quotes_land_on_the_threshold_bins(tmp_path):
    """-4.99% must fall in the bin labelled 5, or the threshold pile-up the
    chart exists to show is smeared across two bars."""
    c = _db(tmp_path, [("T1", 210983, [("A", 200454.64, "Accepted", "L1"),
                                       ("B", 200454.64, "Accepted", "L1")])])
    d = pc.build(c, [ORG])
    row = d["hist"]["rows"][0]
    i5 = int(round((5 - pc.HIST_LO) / pc.HIST_STEP))
    assert row["all"][i5] == 2 and row["ident"][i5] == 2


def test_a_unit_error_does_not_become_crores_of_rejected_savings(tmp_path):
    """One Corporation bid is recorded as its own tender number. Unfiltered it
    turned ₹2.9 crore of rejected-cheaper-bid difference into ₹205 crore."""
    c = _db(tmp_path, [
        ("T1", 463000, [("GRS", 377519.06, "Rejected-Technical", "L1"),
                        ("CAP", 393777.86, "Accepted-Finance", "L1")]),
        ("T2", 1149000, [("X", 1199808.9, "Rejected-Technical", "L1"),
                         ("Y", 2024479807.0, "Accepted-Finance", "L1")]),
    ])
    s = pc.build(c, [ORG])["stats"][0]
    assert s["with_rej"] == 2
    assert s["lowrej"] == 1
    assert s["lowrej_extra"] == round(393777.86 - 377519.06)


def test_the_typed_percentage_is_read_from_the_finance_summary():
    text = ("1.00J.P. CONSTRUCTION (GSTN-33AARFJ5420C1ZN) BID ID - 463213.57 -14.99 "
            "393777.86Three Lakh Ninety Three Thousand\n"
            "6.00GRS CONSTRUCTION (GSTN-NA) BID ID -1722358 463213.57 -18.50 377519.06Three")
    got = pc._quoted_pcts([text], [393777.86, 377519.06, 1.0])
    assert got[393777.86] == (463213.57, "-14.99")
    assert got[377519.06] == (463213.57, "-18.50")
    assert 1.0 not in got


def test_the_tax_id_parser_reads_numbered_rows_only():
    """The confirmed case, as the OCR text has it, plus the item-rate layout
    whose column headers interleave and produced two unconfirmable pairs."""
    from tenders.tax_ids import parse

    text = ("1.00 s.mahadevan(GSTN-33BAMPM7934C2ZP) 2046301.42 -11.00\n"
            "2.00dnconstruction(GSTN-33AASPE1312P2ZN) 2046301.42 -18.50\n"
            "3.00 sathiyaenterprises(GSTN-33AASPE1312P22N) 2046301.42 -4.99\n"
            "4.00 vidhya construction(GSTN-NA) 2046301.42 -4.99\n"
            "Item Code Mars Construction (GSTN- M Karthik (GSTN-33AAKFM7100R1ZZ)\n")
    got = [(n, p) for n, _, p in parse(text)]
    assert got == [("s.mahadevan", "BAMPM7934C"), ("dnconstruction", "AASPE1312P"),
                   ("sathiyaenterprises", "AASPE1312P")]


def test_a_shared_pan_needs_two_recorded_bidders(tmp_path):
    """A printed name counts only once it matches a bidder the portal recorded
    for the tender; OCR garbage around the same firm must not pair with it."""
    from tenders import tax_ids

    c = _db(tmp_path, [("T1", 2046301, [("dnconstruction", 1667735.66, "Accepted", "L1"),
                                        ("sathiyaenterprises", 1944190.98, "Accepted", "L2")])])
    c.executescript(tax_ids.SCHEMA)
    c.executemany("INSERT INTO bid_tax_ids VALUES (?,?,?,?,?)", [
        (9, "T1", "dnconstruction", "33AASPE1312P2ZN", "AASPE1312P"),
        (9, "T1", "sathiyaenterprises", "33AASPE1312P22N", "AASPE1312P"),
        (9, "T1", "Rate dnconstruction", "33AASPE1312P2ZN", "AASPE1312P"),
    ])
    got = tax_ids.shared(c)
    assert [(e["a"], e["b"], e["tenders"]) for e in got] == \
        [("dnconstruction", "sathiyaenterprises", ["T1"])]


def test_a_rejection_remark_is_classified_by_what_it_gives_as_a_reason():
    rc = pc._remark_class
    assert rc("Qualified") == "Says qualified"
    assert rc("L2") == "Names a price rank"
    assert rc("TECHNICALLY NOT QUALIFIED") == "Says not qualified"
    assert rc("Not Technically Eligible") == "Says not qualified"
    assert rc("document not submitted") == "Other reason"
    assert rc(None) == "No remark"


def test_turn_taking_counts_who_was_lowest(tmp_path):
    rows = []
    for i in range(16):
        a, b = (100, 101) if i % 2 else (101, 100)
        rows.append((f"T{i}", 110, [("A", a, "Accepted", ""), ("B", b, "Accepted", "")]))
    d = pc.build(_db(tmp_path, rows), [ORG])
    tot = {}
    for r in d["turns"]:
        for k in ("n", "wa", "wb", "two"):
            tot[k] = tot.get(k, 0) + r[k]
    assert tot == {"n": 16, "wa": 8, "wb": 8, "two": 16}


def test_a_gstin_misread_by_ocr_is_repaired_by_its_checksum():
    from tenders.gstin import repair, valid
    assert valid("33AASPE1312P2ZN")
    assert repair("33AASPE1312P22N") == ("33AASPE1312P2ZN", "corrected")
    assert repair("33BAMPM7934C2ZP")[1] == "invalid"


def test_every_scheme_in_the_catalogue_says_what_the_records_can_show():
    """The post's catalogue is its database. Each entry must state its status
    honestly and carry steps and a signal; a scheme marked as shown in the
    records must point at a live figure."""
    from tenders.web.blog_scams import PATTERNS
    ids = set()
    for p in PATTERNS:
        assert p["status"] in ("measured", "partial", "invisible", "not_found"), p["id"]
        assert p["steps"] and p["signal"] and p["name"], p["id"]
        assert p["id"] not in ids
        ids.add(p["id"])
        if p["status"] == "measured":
            assert p["metric"], f"{p['id']} is 'measured' but shows no figure"


def test_the_blog_never_cuts_a_label_short():
    """Front-end rule: labels wrap, they are not truncated with an ellipsis.
    Three figures shipped that way on the first draft of the post."""
    import pathlib
    import re
    js = (pathlib.Path(__file__).resolve().parents[1] / "src" / "tenders" / "web"
          / "static" / "blog1.js").read_text()
    code = re.sub(r"^\s*//.*$", "", js, flags=re.M)
    assert not re.search(r"\.slice\(0,\s*\d+\)\s*\+\s*\"…\"", code)
    assert "function wrapText(" in code


def test_display_names_agree_between_server_and_browser():
    """One table of named exceptions, in two languages. If they drift, a firm
    reads one way on its tender page and another on /db."""
    import json
    import pathlib
    import re
    from tenders.firm_names import ALIASES, display
    js = (pathlib.Path(__file__).resolve().parents[1] / "src" / "tenders" / "web"
          / "static" / "firmnames.js").read_text()
    block = re.search(r"var ALIASES = (\{.*?\});", js, re.S).group(1)
    assert json.loads(block) == ALIASES
    assert display("dnconstruction") == "D N CONSTRUCTION"
    assert display("P.RADHA KRISHNAN(INDIVIDUAL)") == "P. Radha Krishnan"
    assert display("SRI DURGA CONTRACTORS") == "Sri Durga Contractors"
    assert display("GRS CONSTRUCTION") == "GRS Construction"
