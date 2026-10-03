"""A derived contract value must never be mistakable for the portal's own.

Two separate promises are pinned here.

The first is arithmetic: the notice reader has to survive the traps that a naive
"first Rs N Lakhs in the file" parse walks into. All three fixtures below are
verbatim extracts of documents in the archive, and the PWD notice is the one
that matters most — a single byte-identical ``Tendernotice_1.pdf`` shared by
2026_PWD_693814_1, 2026_PWD_694166_1 and 2026_PWD_694175_1, listing all three
works and all three values. Getting one of those tenders right by reading the
first figure means getting the other two wrong.

The second is a boundary: nothing in this module may write ``tender_value_num``.
A figure this archive derived and a figure a department published are different
claims, and the archive is worth something only while a reader can tell which is
which.
"""

from __future__ import annotations

import sqlite3

import pytest

from tenders.db import init_db
from tenders.value_estimate import (
    estimate,
    is_lease_like,
    notice_ratios,
    values_from_notice,
)

# 2026_PWD_693814_1 / _694166_1 / _694175_1, Tendernotice_1.pdf, as pdfplumber
# flattens it. Note that "Lakhs" lands on the line *below* its own figure: the
# unit word is not usable, and the EMD ratio is what fixes the scale.
PWD_NOTICE = """\
Amount of
Approx.
Earnest Money
Sl. No. Name of Work value of work Eligible Contractors
Deposit & Period
of Completion
1 2 3 4 5
Single Cover System
1. Establishment of Administrative Office Rs.241.00 Rs.1,31,000/-
PWD Registered
facilities on the 10th Floor of Block 1 of Lakhs 3 (Three) contractors
Months
Namakkal Kavignar Maaligai, Secretariat, Class- III and
above (Revised
Chennai-09.
monetary limit)
2. Establishment of Administrative Office Rs.201.00 Rs.1,11,000/-
PWD Registered
facilities on the 10th Floor of Block 2 of Lakhs 3 (Three) contractors
Months
Namakkal Kavignar Maaligai, Secretariat, Class- III and
above (Revised
Chennai-09.
monetary limit)
3. Establishment of Administrative Office Rs.112.00 Rs.66,000/- PWD Registered
facilities on the 10th Floor of Block 3 of Lakhs 3 (Three) contractors
Months Class- IV and
Namakkal Kavignar Maaligai, Secretariat,
above (Revised
Chennai-09. monetary limit)
NOTES :-
1. For tender documents and further details visit "http://tntenders.gov.in"
2. Last date and time for submission of e-tender documents 01.09.2026 upto 3.00 PM
"""

# Boilerplate from the conditions PDF that ships with every PWD tender in that
# circle regardless of its value. Every figure here is a decoy.
PWD_CONDITIONS = """\
The tender is open to contractors registered in Public Works Department.
Up to Rs. 5.00 Lakhs the Assistant Executive Engineer is competent to accept.
A fee of Rs.50,000/- is payable for issue of the tender schedule.
Security deposit at 2.5% of the value of the work shall be recovered.
Disputes exceeding Rs. 1,00,000/- shall be referred to arbitration.
Liquidated damages of Rs.10,000/- per week of delay, up to Rs.5,00,000/-.
"""


def _pwd_docs(*, with_conditions: bool = True):
    docs = [("NIT Document", "Tendernotice_1.pdf", PWD_NOTICE)]
    if with_conditions:
        docs.append(("Work Item Documents", "Block1nkmschcondition.pdf",
                     PWD_CONDITIONS))
    return docs


@pytest.mark.parametrize("emd,expected", [
    ("1,31,000", 24_100_000.0),   # Rs 241.00 Lakhs
    ("1,11,000", 20_100_000.0),   # Rs 201.00 Lakhs
    ("66,000", 11_200_000.0),     # Rs 112.00 Lakhs
])
def test_shared_notice_resolves_by_emd(emd, expected):
    """The trap: one notice, three tenders, three different values."""
    got = estimate({"tender_value_num": None, "title": "Civil Works",
                    "work_description": "Civil Works", "emd_raw": emd},
                   _pwd_docs())
    assert got is not None
    assert got[0] == expected
    assert got[1] == "notice_emd_row:Tendernotice_1.pdf"


def test_lakh_scale_comes_from_the_ratio_not_the_word():
    """"Lakhs" is on the next line, so the scale has to be inferred.

    241 read as rupees would make the EMD 543x the contract; read as crore it
    would make it 0.005%. Only the lakh reading lands in the band.
    """
    assert values_from_notice(PWD_NOTICE, 131_000.0) == {24_100_000.0}


def test_conditions_boilerplate_yields_nothing():
    """"Up to Rs. 5.00 Lakhs", "Rs.50,000/-", "2.5% of the value" — these appear
    in every PWD tender in the circle and describe none of them."""
    assert values_from_notice(PWD_CONDITIONS, 131_000.0) == set()
    assert notice_ratios(PWD_CONDITIONS) == []


def test_serial_number_is_not_a_value():
    """2026_DTP_692416_1's notice flattens to "2 60,000/-", where the 2 is the
    Sl.No. Read as crores it satisfies every ratio test and would publish Rs 2
    crore against a true value of Rs 30 lakh."""
    text = ("1 Repairs to the office building , 40,000/-\n"
            "2 Deepening of Existing Open well 60,000/-\n"
            "3 Ward No.2 Rc Street works 20,000/-\n")
    assert values_from_notice(text, 60_000.0) == set()


def test_ocr_corrupted_row_is_rejected_by_its_neighbours():
    """Tesseract turns a leading 1 into a 4 on scanned Tamil notices —
    2026_DTP_694941_1's row reads "40.00 10000" where the printed figure is
    10.00 lakh. Alone it passes every ratio test at 0.25%; against the rest of
    its own table, which agrees on 1%, it does not."""
    text = ("6 Repair of the school compound wall 9.95 9950 3 months\n"
            "7 Providing bore well at the panchayat 12.50 12500 3 months\n"
            "8 Construction of a store room 40.00 10000 3 months\n")
    assert values_from_notice(text, 9_950.0) == {995_000.0}
    assert values_from_notice(text, 10_000.0) == set()


def test_lease_and_licence_tenders_are_declined():
    """2026_MAWS_689605_112 carries a Rs 5,00,000 deposit against a Rs 69,538
    monthly rent — an EMD seven times the "value". Everything this module
    assumes about the EMD/value relationship is false for these."""
    assert is_lease_like("Rental Charges for Cold Storage Block", None)
    assert is_lease_like(None, "LICENSING TO RUN THE COMMERICAL SHOP NO. 33")
    assert not is_lease_like("Civil Works", "Establishment of office facilities")
    assert estimate({"tender_value_num": None,
                     "title": "Rental Charges for Cold Storage Block",
                     "work_description": None, "emd_raw": "1,31,000"},
                    _pwd_docs()) is None


def test_award_documents_are_never_read():
    """An AOC states the accepted bid, which award_value_num already holds.
    Folding it into an estimate of the department's own estimate would erase
    the gap between the two."""
    aoc = [("Award of Contract", "AOC.pdf", PWD_NOTICE)]
    assert estimate({"tender_value_num": None, "title": "Civil Works",
                     "work_description": None, "emd_raw": "1,31,000"},
                    aoc) is None


def test_a_published_value_is_never_second_guessed():
    """The portal's own figure stands, whatever the notice says."""
    assert estimate({"tender_value_num": 1.0, "title": "Civil Works",
                     "work_description": None, "emd_raw": "1,31,000"},
                    _pwd_docs()) is None


def test_disagreeing_documents_extract_nothing():
    # 221.00 rather than 241.00 lakh: still a plausible 0.59% EMD, still backed
    # by the notice's other rows. The two documents are each individually
    # credible and contradict each other, which is exactly the case that must
    # produce no number at all.
    other = PWD_NOTICE.replace("Rs.241.00", "Rs.221.00")
    docs = [("NIT Document", "Tendernotice_1.pdf", PWD_NOTICE),
            ("NIT Document", "Tendernotice_2.pdf", other)]
    assert estimate({"tender_value_num": None, "title": "Civil Works",
                     "work_description": None, "emd_raw": "1,31,000"},
                    docs) is None


def test_missing_emd_extracts_nothing():
    for emd in (None, "", "NA", "0"):
        assert estimate({"tender_value_num": None, "title": "Civil Works",
                         "work_description": None, "emd_raw": emd},
                        _pwd_docs()) is None


def test_estimate_columns_exist_and_are_separate(tmp_path):
    """The migration must add the derived columns without touching the
    published one — nothing may write tender_value_num."""
    db = tmp_path / "t.db"
    init_db(db, backup=False)
    conn = sqlite3.connect(db)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(tenders)")}
    assert {"value_estimated_num", "value_estimated_source",
            "value_estimated_confidence", "value_estimated_at"} <= cols
    assert "tender_value_num" in cols
    conn.close()


def _seed(db, *, emd="1,31,000", notice=PWD_NOTICE, value=None):
    """A one-tender archive with a captured, extracted notice."""
    from tenders.util import now_iso

    init_db(db, backup=False)
    conn = sqlite3.connect(db)
    conn.execute(
        "INSERT INTO tenders (tender_id, title, work_description, emd_raw,"
        " tender_value_num, status, first_seen_at, last_updated_at)"
        " VALUES ('2026_PWD_693814_1','Civil Works','Civil Works',?,?,"
        "'detailed',?,?)", (emd, value, now_iso(), now_iso()))
    conn.execute(
        "INSERT INTO documents (id, tender_id, filename, section, status,"
        " stored_path, downloaded_at) VALUES (1,'2026_PWD_693814_1',"
        "'Tendernotice_1.pdf','NIT Document','captured','x.pdf',?)", (now_iso(),))
    conn.execute(
        "INSERT INTO doc_text (document_id, text, method, char_count,"
        " extracted_at) VALUES (1, ?, 'pdf_layer', ?, ?)",
        (notice, len(notice), now_iso()))
    conn.commit()
    conn.close()


def test_scan_writes_only_the_derived_columns(tmp_path):
    from tenders.value_estimate import scan_all

    db = tmp_path / "t.db"
    _seed(db)
    assert scan_all(db) == {"examined": 1, "estimated": 1, "withdrawn": 0, "unchanged_skipped": 0}
    conn = sqlite3.connect(db)
    row = conn.execute(
        "SELECT tender_value_num, value_estimated_num, value_estimated_source,"
        " value_estimated_confidence, value_estimated_at FROM tenders").fetchone()
    conn.close()
    assert row[0] is None, "the portal's own column must stay untouched"
    assert row[1] == 24_100_000.0
    assert row[2] == "notice_emd_row:Tendernotice_1.pdf"
    assert row[3] == "derived"
    assert row[4]


def test_scan_skips_tenders_the_portal_did_publish(tmp_path):
    from tenders.value_estimate import scan_all

    db = tmp_path / "t.db"
    _seed(db, value=999.0)
    assert scan_all(db)["estimated"] == 0
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT tender_value_num, value_estimated_num "
                        "FROM tenders").fetchone() == (999.0, None)
    conn.close()


def test_an_estimate_is_withdrawn_when_its_evidence_goes(tmp_path):
    """The rule redflags.check_and_flag follows: a derived claim the archive can
    no longer justify is deleted, not left standing."""
    from tenders.value_estimate import scan_all

    db = tmp_path / "t.db"
    _seed(db)
    assert scan_all(db)["estimated"] == 1
    conn = sqlite3.connect(db)
    # The detail page is re-read and the EMD turns out to be a different work's.
    conn.execute("UPDATE tenders SET emd_raw='9,99,999'")
    conn.commit()
    conn.close()
    assert scan_all(db, refresh=True) == {"examined": 1, "estimated": 0,
                                          "withdrawn": 1, "unchanged_skipped": 0}
    conn = sqlite3.connect(db)
    assert conn.execute("SELECT value_estimated_num, value_estimated_source "
                        "FROM tenders").fetchone() == (None, None)
    conn.close()


def test_scan_is_idempotent(tmp_path):
    from tenders.value_estimate import scan_all

    db = tmp_path / "t.db"
    _seed(db)
    scan_all(db)
    # Without --refresh an already-estimated tender is not re-read at all.
    assert scan_all(db) == {"examined": 0, "estimated": 0, "withdrawn": 0, "unchanged_skipped": 0}
    # With it, the same evidence yields the same number.
    assert scan_all(db, refresh=True)["estimated"] == 1
    conn = sqlite3.connect(db)
    assert conn.execute(
        "SELECT value_estimated_num FROM tenders").fetchone()[0] == 24_100_000.0
    conn.close()


def test_module_never_writes_the_published_column():
    """A grep is the honest test here: the guarantee is about the whole file,
    not about whichever code path a fixture happens to reach."""
    from pathlib import Path

    import tenders.value_estimate as mod

    src = Path(mod.__file__).read_text(encoding="utf-8")
    for statement in ("UPDATE tenders SET tender_value_num",
                      "tender_value_num=", "tender_value_num ="):
        assert statement not in src


def test_the_reader_is_reopened_so_a_long_pass_cannot_pin_the_wal(tmp_path, monkeypatch):
    """The 2026-08-31 outage, as a test.

    This job reads for ~13 minutes while the scraper and the extract loop commit
    beside it. Holding one read connection across all of that keeps a snapshot
    alive, and SQLite cannot rewind the WAL while any connection is on an older
    snapshot — so the file only grows. The WAL reached 1.2 GB and /browse went
    from 0.4s to 9s; stopping this one job dropped it to 4 MB with nothing else
    changed.

    Asserted by counting connections rather than by measuring a WAL, because the
    property that matters is "this pass does not hold one snapshot open from the
    first tender to the last" — which is true regardless of how much anything
    else happens to be writing at the time.
    """
    import tenders.value_estimate as mod

    db = tmp_path / "t.db"
    _seed(db)
    # One seeded tender is not enough to cross the reopen interval, so shorten it.
    monkeypatch.setattr(mod, "REOPEN_READER_EVERY", 1)

    opened = []
    real_connect = mod.connect

    def counting_connect(path, **kw):
        conn = real_connect(path, **kw)
        if kw.get("read_only"):
            opened.append(conn)
        return conn

    monkeypatch.setattr(mod, "connect", counting_connect)
    mod.scan_all(db)

    assert len(opened) >= 2, "the read connection must be reopened during a pass"
    # And the ones it finished with must actually be closed, or reopening them
    # would leave the very snapshots this exists to release.
    for conn in opened:
        try:
            conn.execute("SELECT 1")
        except sqlite3.ProgrammingError:
            continue
        conn.close()


def test_a_tender_deleted_mid_pass_does_not_abort_the_run(tmp_path, monkeypatch):
    """Reopening the reader means the queue can name a tender that is no longer
    there. It is skipped; a vanished row is not a reason to stop estimating the
    other 19,000."""
    import tenders.value_estimate as mod

    db = tmp_path / "t.db"
    _seed(db)
    monkeypatch.setattr(mod, "REOPEN_READER_EVERY", 1)

    real_connect = mod.connect
    dropped = {"done": False}

    def dropping_connect(path, **kw):
        if kw.get("read_only") and not dropped["done"]:
            dropped["done"] = True
            w = sqlite3.connect(db)
            w.execute("DELETE FROM tenders")
            w.commit()
            w.close()
        return real_connect(path, **kw)

    monkeypatch.setattr(mod, "connect", dropping_connect)
    assert mod.scan_all(db)["estimated"] == 0


def test_a_tender_with_no_readable_notice_is_never_queued(tmp_path):
    """The hourly job's cost is the queue, and its input is the extraction
    backlog — so the queue must not be "every value-less tender" when most of
    them are still waiting for their documents to be read.

    The first scheduled pass examined 18,951 tenders, spent 42 minutes of CPU
    at 99% and found nothing, because the notices it needed were still queued
    behind 25,000 documents. Filtering in SQL is what makes hourly affordable.
    """
    from tenders.value_estimate import scan_all

    db = tmp_path / "t.db"
    _seed(db)
    conn = sqlite3.connect(db)
    # The document is captured, but its text has not been extracted yet — the
    # state every freshly captured tender is in for hours.
    conn.execute("DELETE FROM doc_text")
    conn.commit()
    conn.close()
    assert scan_all(db) == {"examined": 0, "estimated": 0, "withdrawn": 0, "unchanged_skipped": 0}


def test_an_estimate_is_still_re_examined_after_its_document_is_gone(tmp_path):
    """The filter above must not cost the withdrawal path.

    A tender whose evidence has been removed has, by definition, no readable
    notice — so a naive "only queue tenders with a readable notice" filter
    would make it permanently unreachable and leave a derived figure standing
    with nothing behind it. That is the exact failure redflags.check_and_flag
    retracts for, so the estimate itself keeps the tender in the queue.
    """
    from tenders.value_estimate import scan_all

    db = tmp_path / "t.db"
    _seed(db)
    assert scan_all(db)["estimated"] == 1
    conn = sqlite3.connect(db)
    conn.execute("DELETE FROM doc_text")
    conn.commit()
    conn.close()
    assert scan_all(db, refresh=True) == {"examined": 1, "estimated": 0,
                                          "withdrawn": 1, "unchanged_skipped": 0}
    conn = sqlite3.connect(db)
    assert conn.execute(
        "SELECT value_estimated_num FROM tenders").fetchone()[0] is None
    conn.close()


def test_a_tender_with_nothing_to_estimate_is_not_reread_until_its_inputs_change(tmp_path):
    """A job that can never finish.

    On 2026-10-03 every two-hour run examined the same 7,420 tenders, estimated
    none, spent 1h50m of CPU doing it, and the third hit its start timeout.
    A "nothing here" verdict is remembered against a signature of the inputs,
    and only a change to those inputs brings the tender back.
    """
    from tenders.value_estimate import scan_all

    db = tmp_path / "t.db"
    _seed(db, emd="NA", notice="This notice states no value and no EMD at all. " * 3)
    first = scan_all(db)
    assert first["examined"] == 1 and first["estimated"] == 0
    assert scan_all(db)["unchanged_skipped"] == 1, "unchanged inputs: not re-read"

    conn = sqlite3.connect(db)
    conn.execute("UPDATE doc_text SET text = ?, extracted_at = '2099-01-01T00:00:00+00:00'",
                 (PWD_NOTICE,))
    conn.execute("UPDATE tenders SET emd_raw = '1,31,000'")
    conn.commit(); conn.close()
    again = scan_all(db)
    assert again["unchanged_skipped"] == 0 and again["estimated"] == 1, \
        "a re-extracted notice must be read again"
