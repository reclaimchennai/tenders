"""/db — the competition and contractor aggregates.

This page names private firms next to numbers about how often they win, in an
archive whose readers are looking for corruption. Getting a denominator wrong
here is not a rendering bug, it is an accusation. Both fixtures below are
modelled on real rows that made the first version of this page wrong.
"""

from __future__ import annotations

import sqlite3

import pytest

from tenders.db import init_db
from tenders.web import procurement as p


@pytest.fixture()
def conn(tmp_path):
    db = tmp_path / "t.db"
    init_db(db)
    c = sqlite3.connect(db)
    c.row_factory = sqlite3.Row
    return c


def _tender(c, tid, *, est=None, award=None, published="2026-01-01T00:00:00",
            org="Highways||Chennai"):
    c.execute("INSERT INTO tenders (tender_id, title, source, status,"
              " organisation_chain, published_date, tender_value_num,"
              " award_value_num, first_seen_at, last_updated_at)"
              " VALUES (?,?, 'scraped','detailed', ?,?,?,?, ?,?)",
              (tid, tid, org, published, est, award, published, published))


def _bid(c, tid, bidder, rank=None):
    c.execute("INSERT INTO tender_bids (tender_id, bid_number, bidder, rank)"
              " VALUES (?,?,?,?)", (tid, f"{tid}-{bidder}", bidder, rank))


# ---------------------------------------------------------------------------
# Win rate: the distinction that matters most
# ---------------------------------------------------------------------------

def test_a_sole_bidder_is_not_counted_as_winning(conn):
    """The real case this was built from.

    VENKATESWARATRAVELS showed 46 ranked bids and 46 firsts — every one of them
    unopposed. Ranked first out of one is a fact about how few firms wanted the
    work, not about the firm, and putting it at the top of a table headed "win
    rate" beside genuinely dominant bidders is a smear by adjacency.
    """
    for i in range(30):
        _tender(conn, f"SOLO{i}")
        _bid(conn, f"SOLO{i}", "ONLY FIRM", rank="L1")
    conn.commit()
    assert p.win_rates(conn) == []


def test_a_firm_winning_every_contested_tender_is_reported(conn):
    """The opposite case, which the same bug was hiding.

    K MOKKARAJA had 45 ranked bids, none unopposed, and was first in all of
    them. That is the finding; it must survive the filter that removes the
    sole-bidder case.
    """
    for i in range(30):
        _tender(conn, f"C{i}")
        _bid(conn, f"C{i}", "ALWAYS WINS", rank="L1")
        _bid(conn, f"C{i}", f"RUNNER {i}", rank="L2")
    conn.commit()
    rows = p.win_rates(conn)
    top = next(r for r in rows if r["bidder"] == "ALWAYS WINS")
    assert top["bids"] == 30 and top["wins"] == 30
    assert top["pct"] == 100.0
    assert top["avg_field"] == 2.0, "the field faced must be reported alongside"


def test_lease_lots_are_not_folded_into_works_win_rates(conn):
    """H1 means the highest bid won — a lease or scrap sale. Counting that as
    losing a works tender would understate a firm; counting it as winning one
    would overstate it. Neither: those rows are dropped."""
    for i in range(30):
        _tender(conn, f"H{i}")
        _bid(conn, f"H{i}", "LEASE FIRM", rank="H1")
        _bid(conn, f"H{i}", "OTHER", rank="H2")
    conn.commit()
    assert p.win_rates(conn) == []


def test_a_firm_with_too_few_bids_is_not_ranked(conn):
    """Two wins from three bids is not a 67% win rate, it is a coin toss."""
    for i in range(3):
        _tender(conn, f"F{i}")
        _bid(conn, f"F{i}", "TINY", rank="L1")
        _bid(conn, f"F{i}", "OTHER", rank="L2")
    conn.commit()
    assert p.win_rates(conn) == []


# ---------------------------------------------------------------------------
# Savings: median, and what gets excluded
# ---------------------------------------------------------------------------

def test_a_unit_error_does_not_become_a_finding(conn):
    """One real row had a Rs 1,513 estimate against a Rs 14.1 lakh award — a
    ratio of 935. Twenty such rows pulled the mean of the whole corpus to
    -13.5%, which reads as "costs routinely exceed estimates". The median is
    +14.9%. The outlier is a source-data mistake and is excluded and counted,
    not averaged in."""
    for i in range(10):
        _tender(conn, f"OK{i}", est=100.0, award=85.0)     # a clean 15% saving
    _tender(conn, "BAD", est=1513.0, award=1414589.0)      # the 935x row
    conn.commit()
    out = p.savings(conn)
    assert out["dropped"] == 1
    assert out["n"] == 10
    assert out["median"] == pytest.approx(15.0)


def test_a_year_with_too_little_data_is_flagged_not_hidden(conn):
    """2021 has two comparable tenders. The row still appears — a reader must
    see the denominator — but it is marked so no one draws a trend through
    it."""
    _tender(conn, "Y1", est=100.0, award=90.0, published="2021-05-01T00:00:00")
    _tender(conn, "Y2", est=100.0, award=90.0, published="2021-06-01T00:00:00")
    for i in range(40):
        _tender(conn, f"Y26_{i}", est=100.0, award=85.0,
                published="2026-02-01T00:00:00")
    conn.commit()
    years = {y["year"]: y for y in p.savings(conn)["years"]}
    assert years["2021"]["thin"] is True and years["2021"]["n"] == 2
    assert years["2026"]["thin"] is False


# ---------------------------------------------------------------------------
# Competition spread and pairs
# ---------------------------------------------------------------------------

def test_the_two_or_fewer_bidders_share_is_counted(conn):
    """The headline number the reporting is about."""
    for i in range(7):
        _tender(conn, f"T{i}")
        _bid(conn, f"T{i}", "A")
        if i < 4:
            _bid(conn, f"T{i}", "B")       # 4 tenders with 2 bidders
        if i >= 4:
            _bid(conn, f"T{i}", "B")
            _bid(conn, f"T{i}", "C")       # 3 tenders with 3 bidders
    conn.commit()
    out = p.bidder_spread(conn)
    assert out["total"] == 7
    assert out["thin"] == 4
    assert out["thin_pct"] == pytest.approx(400.0 / 7)


def test_pairs_below_the_threshold_are_not_named(conn):
    """Naming two firms as frequent co-bidders on the strength of three shared
    tenders would be an accusation built on noise."""
    for i in range(3):
        _tender(conn, f"P{i}")
        _bid(conn, f"P{i}", "FIRM A")
        _bid(conn, f"P{i}", "FIRM B")
    conn.commit()
    assert p.repeat_pairs(conn) == []


def test_sub_offices_of_the_same_department_are_one_row(conn):
    """The real bug this was found from: the page showed "Corporation of
    Chennai" five times with five different tender counts, because
    organisation_chain is "Department||Regional Office||Zone||Ward" and every
    level varies independently. Grouping on the whole chain put each
    combination in its own row while the template displayed only the first
    segment, so five distinct, individually-correct rows all rendered with the
    identical label."""
    for i in range(30):
        _tender(conn, f"HQ{i}", org="Corporation of Chennai||Head Quarters,CoC")
        _bid(conn, f"HQ{i}", "A")
        _bid(conn, f"HQ{i}", "B")
    for i in range(30):
        _tender(conn, f"Z{i}", org="Corporation of Chennai||Regional Office North,CoC")
        _bid(conn, f"Z{i}", "A")
        _bid(conn, f"Z{i}", "B")
    conn.commit()
    rows = p.by_organisation(conn)
    # One row for the department, whichever of its offices placed the tender —
    # and labelled with the full name plus its initialism, since the portal's
    # own labels ("MAWS", "PWD") mean nothing to a reader outside Tamil Nadu.
    assert [r["org"] for r in rows] == ["Corporation of Chennai (CoC)"]
    assert rows[0]["tenders"] == 60


def test_a_department_with_no_sub_office_is_not_dropped(conn):
    """organisation_chain with no '||' at all must still match and yield the
    whole string, not an empty one — the instr() search appends '||' first for
    exactly this case."""
    for i in range(50):
        _tender(conn, f"S{i}", org="Standalone Department")
        _bid(conn, f"S{i}", "A")
        _bid(conn, f"S{i}", "B")
    conn.commit()
    assert p.by_organisation(conn)[0]["org"] == "Standalone Department"


def test_department_initialisms_are_expanded_for_the_reader():
    """"MAWS" is the second-largest publisher in the archive and reads as
    nothing outside Tamil Nadu. The expansion lives next to the query rather
    than in a template so every page naming a department gets one string."""
    from tenders.web.procurement import org_full_name

    assert org_full_name("MAWS") == "Municipal Administration and Water Supply (MAWS)"
    assert org_full_name("PWD") == "Public Works Department (PWD)"
    assert org_full_name("Corporation of Chennai") == "Corporation of Chennai (CoC)"
    # Anything unmapped passes through unchanged rather than being mangled.
    assert org_full_name("Department of Sugar") == "Department of Sugar"
    assert org_full_name("") == ""
    assert org_full_name(None) is None
