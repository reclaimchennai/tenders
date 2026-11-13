"""Recover a tender's contract value from its own notice when the portal hides it.

**14,337 of the archive's 47,426 detailed tenders (30%) carry no
``tender_value_num``** — the portal renders "Tender Value in ₹" as the literal
string "NA". It is not random: whole departments do it as policy. TNPL Unit-2
(1,458 of 1,462 tenders), TANGEDCO's CE-TTPS circle (1,201 of 1,208) and
Nagercoil Municipality (297 of 301) publish essentially no values at all. A
value-range search silently skips every one of them, and the dashboard's "live
tenders worth Rs N Cr" undercounts by the same margin.

The number is usually still in the archive, because the department printed it
in the tender notice it uploaded.

**The estimate never touches ``tender_value_num``.** It is written to
``value_estimated_num`` with the document it came from, and the two are never
merged — for the same reason ``award_value_num`` is a separate column from
``tender_value_num`` (see ``db._MIGRATIONS``): a figure this archive derived and
a figure the department published are different claims, and a reader must be
able to tell which one they are looking at. A wrong contract value is worse than
a missing one, because a missing one is visibly missing and a wrong one gets
quoted. ``redflags.available_from`` exists because this project once published
an accusation its own stored data disproved; this module is written to the same
rule, and where the evidence is ambiguous it extracts nothing.

How it reads a notice
---------------------
A GePNIC tender notice is a table: *Sl.No | Name of Work | Approximate value |
EMD | Eligible contractors*. pdfplumber flattens it to text but keeps a work's
value and its EMD adjacent on one line::

    1. Establishment of Administrative Office     Rs.241.00  Rs.1,31,000/-
    facilities on the 10th Floor of Block 1 of    Lakhs  3 (Three) Months

The **EMD is the disambiguator, and it is essential**, because one notice PDF
routinely covers several tenders. ``Tendernotice_1.pdf`` is byte-identical
across 2026_PWD_693814_1, 2026_PWD_694166_1 and 2026_PWD_694175_1 and lists all
three works — Rs 241.00 / 201.00 / 112.00 Lakhs. A "first Rs N Lakhs in the
file" parse gives all three tenders Rs 2.41 crore, and two of the three archive
pages would then be wrong. Each tender's own EMD (1,31,000 / 1,11,000 / 66,000)
is already stored from the detail page, and the notice prints it on the same row
as that work's value, so anchoring on the EMD picks out the right row.

Why the unit word is not needed
-------------------------------
"Rs.241.00" means 241 lakh here and 241 rupees elsewhere, and the word "Lakhs"
lands on the *next* line once the table is flattened, so it cannot be relied on.
It does not have to be: measured over the 32,679 tenders where the portal
published both figures, the EMD is between 0.2% and 5% of the value for 98.0% of
them (median exactly 1.00%). That band is 25x wide and the unit steps are 100x,
so **at most one of rupees / lakh / crore can ever satisfy it** — the ratio
picks the unit, arithmetically, with no second interpretation available. Read as
rupees, 241 against an EMD of 1,31,000 implies an EMD 543 times the contract;
read as crore it implies 0.005%. Only the lakh reading survives.

What it refuses to do
---------------------
Three sources were built, measured against the portal's own figures, and two
were thrown away, both for reasons that will not go away with better parsing:

* **Award-of-Contract documents are not used.** 9,636 of the value-less tenders
  have an AOC or work order and nothing else, so this is by far the biggest
  block of recoverable-looking text — and it is the wrong number. An AOC states
  the accepted bid, which is what ``award_value_num`` already records. Merging
  the accepted bid into an estimate of the department's estimate would erase the
  gap between them, and that gap is frequently the only visible sign that
  something went wrong.
* **BOQ spreadsheets are not used**, despite being the single most authoritative
  document in principle (a priced bill for exactly one tender). Where a BOQ
  carries a total at all, it agrees with the portal exactly 246 times out of 271
  — 90.8%, below the bar this module holds itself to. The disagreements are
  structural, not noise: six sit at exactly 1.18x (the BOQ total is ex-GST), and
  2026_TWAD_691972_1 and 2026_TWAD_691983_1 have each other's BOQ attached. And
  it would buy almost nothing: of 6,047 BOQ spreadsheets in the archive only 194
  carry a non-zero total, because the item-rate template the departments use
  ships with its "Estimated Rate" column deliberately blank for the bidder to
  fill in.

Measured accuracy, and where it is still wrong
----------------------------------------------
Run blind against the 32,848 tenders where the portal did publish a value —
5,984 of which have a captured notice — this extracts **1,754 and gets 1,728 of
them within 1% of the portal's own figure (98.5%; 1,664 are exact)**. It
declines 31,094, the overwhelming majority (26,588) because the tender has no
captured notice at all.

The 26 misses are not random, and one shape of them is worth naming because it
will recur. Rural Development's "Mini CSC" notices print the value split across
its funding sources — ``657000 | 210000 | 447000 | 6570`` is total, SBM(G)
share, general-fund share, EMD — and the cell next to the EMD is the *last
share*, not the total, so 2026_RDTN_689315_1 comes out at Rs 4.47 lakh against a
true Rs 6.57 lakh. Six of the 26 are that form. A "this cell is a component of a
total printed further left" guard was written and measured: it removes 3 of the
6 and costs 21 correct extractions, moving precision 98.52% -> 98.67%. That is
inside the noise for a rule fitted to one department's stationery, so it is not
here — but a reader comparing an RDTN estimate against the notice should know
the estimate can be a share rather than the whole.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re

from .config import load_config
from .db import connect, init_db
from .index_fts import begin_immediate, commit, open_writer
from .site_guard import checkpoint_if_large
from .util import now_iso, parse_money

log = logging.getLogger("value_estimate")

SOURCE_NOTICE = "notice_emd_row"

# Document sections worth reading. "Award of Contract" is excluded on purpose —
# see the module docstring. Everything else a tender carries (corrigenda,
# pre-bid minutes) is either absent or restates the notice.
NOTICE_SECTIONS = ("NIT Document", "Work Item Documents")

# The EMD/value band. Derived from the 32,679 tenders where the portal published
# both: p1 = 0.51%, median 1.00%, p95 = 2.00%. The band is deliberately tighter
# than the 0.2%-5% span that covers 98% of them, because widening it does not
# find more tenders (only 27 of 5,984 ground-truth tenders produced a candidate
# that the wide band accepted and this one rejected) while it does let through
# rows the OCR mangled: 2026_MAWS_689204_6's notice reads "17.0 3,400 /-" where
# the printed figure is 1.70 lakh, and the resulting 0.2% ratio only looks
# plausible under the wide band.
MIN_RATIO = 0.0045
MAX_RATIO = 0.026

# The only scales an Indian tender notice uses. See "Why the unit word is not
# needed" above: the ratio band is narrower than the gap between these, so they
# can never both fit.
SCALES = (1.0, 1e5, 1e7)

# Below this a "value" is not a contract sum, it is a page number the ratio test
# happened to like.
MIN_VALUE = 1000.0

# How far back from the EMD the value cell may sit. A notice row is one line of
# flattened text; 110 characters covers a long work description running into the
# money columns without reaching the previous row.
ROW_WINDOW = 110

# Rows of the same notice that must corroborate the ratio before it is believed,
# and how far apart their ratios may be. This is the check that catches OCR
# digit corruption, which is the dominant failure mode: on scanned Tamil notices
# Tesseract turns a leading 1 into a 4 with some regularity — "40.00" for
# "10.00" in 2026_DTP_694941_1, "45.00" for "15.00" in 2026_DMA_694046_1,
# "48.60" for "18.60" in 2026_DMA_691566_1 — and each of those alone yields a
# value 3-4x too large that still passes every ratio test. It does not survive
# comparison with the other rows of its own table, which agree on 1%.
#
# The tolerance is wide (25%) because a department's EMD is often slab-based
# rather than a flat percentage: the three PWD works above are 0.544%, 0.552%
# and 0.589% of their values. A tight tolerance rejects the third of them, which
# is the worked example this module exists for.
MIN_ROW_SUPPORT = 2
RATIO_SPREAD = 0.25

# Tenders whose "value" is not a contract sum at all: a monthly rent, a licence
# fee, a reserve price. The EMD-to-value relationship this module depends on
# simply does not hold for them — 2026_MAWS_689605_112 ("Rental Charges for Cold
# Storage Block") carries a Rs 5,00,000 deposit against a Rs 69,538 monthly
# rent, an EMD *seven times* the stated value. Left in, the three
# 2026_MAWS_689605_* tenders were this module's only order-of-magnitude errors,
# at 1,400x and 4,000x. Excluding them costs 5 extractions out of 1,759 and
# removes every catastrophic case; nothing else in the measured error set is
# more than 43% out.
_LEASE = re.compile(
    r"\b(rent|rental|renting|lease|leasing|licen[cs]|auction|sale of|shop no|"
    r"kiosk|toll|parking fee|advertisement right)", re.I)

# Money-shaped runs of digits, with their offsets — which is why this cannot
# reuse util.parse_money: that answers "what number is this string", and the
# whole method here is about *where* the numbers sit relative to each other.
# The lookbehinds refuse a match that starts mid-number ("31,000" inside
# "1,31,000") but must still allow the "." in "Rs.241.00", which is a currency
# prefix and not a decimal point — omitting the digit from that lookbehind was a
# real bug here, and it silently dropped every "Rs.NNN" figure in the corpus,
# including all three PWD works.
_MONEY = re.compile(r"(?<!\d)(?<!\d\.)(?<!\d,)(\d[\d,]*(?:\.\d+)?)")

# What may legally sit between a value cell and its EMD cell. Anything else —
# a word, a newline — means they are not neighbouring cells of one row. Without
# this the parser reaches across the row for whatever number is nearest.
_CELL_GAP = re.compile(
    r"^[\s/\-.,:|()\[\]]*(?:rs|rs\.|inr|₹|rupees)?[\s/\-.,:|()\[\]]*$", re.I)


def _tokens(text: str) -> list[tuple[int, int, float, str]]:
    """Every money-shaped number as ``(start, end, value, literal)``."""
    out = []
    for m in _MONEY.finditer(text):
        literal = m.group(1).rstrip(",").rstrip(".")
        if not literal:
            continue
        try:
            value = float(literal.replace(",", ""))
        except ValueError:
            continue
        out.append((m.start(1), m.start(1) + len(literal), value, literal))
    return out


def _is_amount(token) -> bool:
    """Does this token look like a currency amount rather than a row number?

    A bare small integer is nearly always a serial number or a count.
    2026_DTP_692416_1's notice row flattens to "2 60,000/-", where the 2 is the
    Sl.No; read as crores it satisfies every ratio test and yields Rs 2 crore
    against a true value of Rs 30 lakh. Requiring a decimal point, a thousands
    comma or five digits is worth more than any other single rule here: against
    the ground-truth set it drops 226 extractions and 41 of the wrong answers
    among them, moving precision from 96.5% to 98.4%.
    """
    literal = token[3]
    return "." in literal or "," in literal or len(literal.replace(",", "")) >= 5


def _scaled(raw: float, emd: float) -> list[float]:
    """Readings of one figure that the EMD ratio band admits. Never more than
    one, by construction — see the module docstring.

    Rounded to paise because the scaling is binary floating point: 9.95 lakh
    comes out of ``9.95 * 1e5`` as 994999.9999999999, which would be stored as
    the archive's stated value and, worse, would not compare equal to the same
    figure reached from a second document — turning agreement into a spurious
    "the documents disagree" decline.
    """
    out = []
    for scale in SCALES:
        value = round(raw * scale, 2)
        if value < MIN_VALUE:
            continue
        if MIN_RATIO <= emd / value <= MAX_RATIO:
            out.append(value)
    return out


def _row_neighbour(text: str, tokens, anchor):
    """The money cell immediately left of ``anchor`` in the same table row."""
    best = None
    for token in tokens:
        if token[1] > anchor[0]:
            break
        gap = text[token[1]:anchor[0]]
        if anchor[0] - token[1] > ROW_WINDOW or "\n" in gap:
            continue
        if not _CELL_GAP.match(gap):
            continue
        best = token
    return best


def notice_ratios(text: str) -> list[float]:
    """EMD/value ratios implied by every readable row of this notice's table.

    The document's other rows are the only independent witness available to a
    single tender's row, and they are what catches an OCR-corrupted figure —
    see MIN_ROW_SUPPORT.
    """
    tokens = _tokens(text)
    ratios = []
    for i, right in enumerate(tokens):
        left = None
        for token in reversed(tokens[:i]):
            gap = text[token[1]:right[0]]
            if right[0] - token[1] > ROW_WINDOW or "\n" in gap or not _CELL_GAP.match(gap):
                break
            left = token
            break
        if left is None or not _is_amount(left):
            continue
        hits = [right[2] / (left[2] * s) for s in SCALES
                if left[2] * s >= MIN_VALUE
                and MIN_RATIO <= right[2] / (left[2] * s) <= MAX_RATIO]
        if len(hits) == 1:
            ratios.append(hits[0])
    return ratios


def values_from_notice(text: str, emd: float) -> set[float]:
    """Contract values this notice states for the work whose EMD is ``emd``.

    More than one means the document contradicts itself and the caller must
    extract nothing; an empty set means it said nothing usable.
    """
    if not text or not emd or emd <= 0:
        return set()
    tokens = _tokens(text)
    anchors = [t for t in tokens if abs(t[2] - emd) < 0.5]
    if not anchors:
        return set()
    ratios = None
    found: set[float] = set()
    for anchor in anchors:
        neighbour = _row_neighbour(text, tokens, anchor)
        if neighbour is None or abs(neighbour[2] - emd) < 0.5:
            continue
        if not _is_amount(neighbour):
            continue
        readings = _scaled(neighbour[2], emd)
        if len(readings) != 1:
            continue
        value = readings[0]
        ratio = emd / value
        if ratios is None:
            ratios = notice_ratios(text)
        support = sum(1 for r in ratios if abs(r - ratio) <= RATIO_SPREAD * ratio)
        if support < MIN_ROW_SUPPORT:
            continue
        found.add(value)
    return found


def is_lease_like(title: str | None, work_description: str | None) -> bool:
    """True for rentals, licences and auctions, where the portal's "value" is a
    rent or a reserve price rather than a contract sum."""
    return bool(_LEASE.search(f"{title or ''} {work_description or ''}"))


def estimate(tender: dict, documents) -> tuple[float, str] | None:
    """``(value, source)`` for one tender, or None when the evidence is not
    unambiguous.

    ``documents`` is an iterable of ``(section, filename, text)``. Every
    readable notice is consulted and they must agree: a tender whose two notices
    state different values is one this archive has nothing confident to say
    about.
    """
    if tender.get("tender_value_num") is not None:
        return None
    if is_lease_like(tender.get("title"), tender.get("work_description")):
        return None
    emd = parse_money(tender.get("emd_raw"))
    if not emd or emd <= 0:
        return None
    found: dict[float, str] = {}
    for section, filename, text in documents:
        if section not in NOTICE_SECTIONS:
            continue
        for value in values_from_notice(text, emd):
            found.setdefault(value, filename)
    if len(found) != 1:
        return None
    value, filename = next(iter(found.items()))
    return value, f"{SOURCE_NOTICE}:{filename}"


def _tender_emd(row) -> str | None:
    """The EMD as stored. ``emd_raw`` is the promoted column; raw_json is the
    fallback for rows imported before that column existed."""
    if row["emd_raw"]:
        return row["emd_raw"]
    try:
        raw = json.loads(row["raw_json"] or "{}")
    except (TypeError, ValueError):
        return None
    return raw.get("EMD Amount in ₹") if isinstance(raw, dict) else None


# Rows written per transaction. The database has three other live writers and a
# long transaction starves them, so the reading and parsing happen outside the
# lock and only the UPDATEs are batched — see index_fts.open_writer for why a
# deferred transaction is not an option here.
BATCH = 200

# ...but a batch that only closes when it is full would almost never close: a
# full pass reads 14,337 tenders in ~13 minutes and finds just 205 estimates, so
# waiting for 200 of them means one commit at the very end and everything lost
# if the run is interrupted. Committing whatever is pending every so many
# tenders *examined* bounds that, and the commit is skipped when there is
# nothing to write, so it costs no lock at all on the long barren stretches.
COMMIT_EVERY_EXAMINED = 1000

# How often the read connection is closed and reopened.
#
# This is not a tuning knob, it is the fix for an outage this module caused on
# 2026-08-31. In WAL mode a checkpoint can copy frames back into the database
# while readers are active, but it can only *reset* the WAL — rewind it and
# reuse the file from the start — when no connection is still on an older
# snapshot. A connection held open across a long batch keeps one alive, so the
# WAL can never rewind and simply grows.
#
# This job reads for ~13 minutes while the scraper and the extract loop commit
# continuously beside it, and that is exactly what happened: the WAL reached
# 1.2 GB, every checkpoint reported all 57,432 frames written back but "a
# writer was mid-transaction so it could not fully truncate", and /browse went
# from 0.4s to 9s. Stopping this one job dropped the WAL to 4 MB on its own,
# with nothing else changed — the frames had always been checkpointed, this
# connection was the only reason the space could not be reused.
#
# Reopening bounds how long any snapshot this job holds can outlive a
# checkpoint. It is safe precisely because the work is per-tender and
# order-independent: each tender is read, decided and written on its own, so a
# reader that sees a slightly newer database halfway through a pass changes
# nothing about the tender in front of it.
REOPEN_READER_EVERY = 500


def scan_all(db_path=None, *, limit: int = 0, refresh: bool = False) -> dict:
    """Estimate a value for every detailed tender the portal left blank.

    ``refresh`` re-reads tenders that already carry an estimate; by default they
    are skipped, so a rerun after new documents arrive is cheap.

    An estimate is *withdrawn* if a rerun can no longer justify it — a corrected
    EMD or a re-extracted document may remove the evidence, and a derived number
    left standing after its evidence is gone is the failure mode
    ``redflags.check_and_flag`` retracts for.
    """
    cfg = load_config()
    db_path = db_path or cfg.db_path
    init_db(db_path)
    reader = connect(db_path, read_only=True)
    writer = open_writer(db_path)
    examined = estimated = withdrawn = 0
    try:
        # A tender with no readable notice cannot produce an estimate, and
        # filtering that in SQL rather than discovering it per-tender is the
        # difference between a job worth running hourly and one that is not.
        #
        # This runs on a timer because its input is the text-extraction
        # backlog, so the overwhelming majority of the queue is the same
        # tenders as last hour, still waiting for the same documents: the first
        # scheduled pass examined 18,951 tenders, spent 42 minutes of CPU at
        # 99%, and found nothing, because 25,000 documents were still queued
        # for extraction ahead of them. Hourly is the right cadence; hourly at
        # that cost is not, and it was competing for I/O with the extraction it
        # is waiting on.
        #
        # A tender that already carries an estimate is queued regardless of
        # what it has now — otherwise a tender whose documents were removed
        # could never be re-examined, and scan_all's job of *withdrawing* an
        # estimate whose evidence is gone would silently stop happening.
        #
        # Written as an uncorrelated IN, not as EXISTS, and the difference is
        # 300 seconds against 3. As EXISTS the planner reads it per tender and
        # picks idx_docs_status for the inner lookup — 'captured' is nearly
        # every row, so each of the 19,000 tenders scanned essentially all
        # 554,000 captured documents. An uncorrelated subquery is materialised
        # once (EXPLAIN says LIST SUBQUERY, not CORRELATED SCALAR SUBQUERY),
        # which is the whole difference. If this is ever edited back into a
        # correlated form it will look identical and be unusably slow.
        sql = ("SELECT tender_id, title, work_description, emd_raw, raw_json,"
               " tender_value_num, value_estimated_num FROM tenders t"
               " WHERE status='detailed' AND tender_value_num IS NULL"
               "   AND (value_estimated_num IS NOT NULL OR t.tender_id IN ("
               "     SELECT d.tender_id FROM documents d"
               "     JOIN doc_text x INDEXED BY idx_doc_text_meta"
               "       ON x.document_id = d.id"
               "     WHERE d.status='captured' AND x.char_count > 50"
               f"      AND d.section IN ({','.join('?' * len(NOTICE_SECTIONS))})))")
        params: tuple = NOTICE_SECTIONS
        if not refresh:
            sql += " AND value_estimated_num IS NULL"
        sql += " ORDER BY tender_id"
        if limit:
            sql += f" LIMIT {int(limit)}"
        # Only the identifiers are carried across the pass. The original held
        # every queued row — 19,000 of them, each with raw_json — for the whole
        # run, which is both the memory cost and, more importantly, a reason to
        # keep one connection alive from the first read to the last.
        queued = [r["tender_id"] for r in reader.execute(sql, params).fetchall()]
        log.info("value estimate: %d tender(s) queued", len(queued))

        # Verdicts of "nothing to estimate from", keyed by a signature of
        # every input estimate() reads. Without this the job could never
        # finish: on 2026-10-03 each two-hour run examined the same 7,420
        # tenders, estimated none of them, spent 1h50m of CPU doing it, and the
        # third run hit TimeoutStartSec. The queue is mostly tenders whose
        # notices genuinely state no value; re-reading their text every two
        # hours changes nothing until their inputs do, and the signature is
        # what notices when they do.
        writer.execute("CREATE TABLE IF NOT EXISTS value_estimate_misses ("
                       " tender_id TEXT PRIMARY KEY, sig TEXT, checked_at TEXT)")
        writer.commit()
        misses = dict(reader.execute(
            "SELECT tender_id, sig FROM value_estimate_misses").fetchall()) \
            if reader.execute("SELECT 1 FROM sqlite_master WHERE name="
                              "'value_estimate_misses'").fetchone() else {}
        pending_misses: list[tuple] = []
        skipped = 0

        pending: list[tuple] = []
        for tender_id in queued:
            examined += 1
            if examined % REOPEN_READER_EVERY == 0:
                # Flush before dropping the snapshot so the pending writes and
                # the reads that justified them belong to the same view of the
                # database, then let the WAL rewind — see REOPEN_READER_EVERY.
                _flush(writer, pending, pending_misses)
                reader.close()
                reader = connect(db_path, read_only=True)
                checkpoint_if_large(db_path, progress=log.info)
                # The pass is long and silent otherwise: the first scheduled
                # run logged its queue size and then nothing for 42 minutes,
                # which left no way to tell progress from a hang.
                log.info("  %d/%d examined, %d estimated, %d withdrawn",
                         examined, len(queued), estimated, withdrawn)
            row = reader.execute(
                "SELECT tender_id, title, work_description, emd_raw, raw_json,"
                " tender_value_num, value_estimated_num FROM tenders"
                " WHERE tender_id=?", (tender_id,)).fetchone()
            if row is None:
                continue
            # From the index alone (idx_doc_text_meta). Reading these columns
            # from the row walks the document's whole text first, since text
            # is stored before them: ~1.4 s a tender, and the hourly run timed
            # out at 4,500 of 11,963 on 2026-11-13, every run.
            # documents by tender, named: unprompted the planner took
            # idx_docs_status, where 'captured' is nearly every row.
            stat = reader.execute(
                "SELECT count(*), max(x.extracted_at) FROM documents d INDEXED BY idx_docs_tender"
                " JOIN doc_text x INDEXED BY idx_doc_text_meta ON x.document_id = d.id"
                " WHERE d.tender_id=? AND d.status='captured' AND x.char_count > 50"
                f"   AND d.section IN ({','.join('?' * len(NOTICE_SECTIONS))})",
                (row["tender_id"], *NOTICE_SECTIONS)).fetchone()
            sig = _input_sig(row, stat)
            if row["value_estimated_num"] is None and misses.get(tender_id) == sig:
                skipped += 1
                continue
            # Sections are filtered in SQL, not in estimate(), because the
            # rejected ones are the bulky ones: 9,636 of these tenders have an
            # Award of Contract document and nothing else, and pulling those
            # text blobs across only to drop them is the difference between
            # reading a few MB and reading a few GB.
            docs = reader.execute(
                "SELECT d.section, d.filename, x.text FROM documents d INDEXED BY idx_docs_tender"
                " JOIN doc_text x ON x.document_id = d.id"
                " WHERE d.tender_id=? AND d.status='captured' AND x.char_count > 50"
                f"   AND d.section IN ({','.join('?' * len(NOTICE_SECTIONS))})",
                (row["tender_id"], *NOTICE_SECTIONS)).fetchall()
            tender = {"tender_value_num": row["tender_value_num"],
                      "title": row["title"],
                      "work_description": row["work_description"],
                      "emd_raw": _tender_emd(row)}
            got = estimate(tender, [(d["section"], d["filename"], d["text"])
                                    for d in docs])
            if got is None:
                if row["value_estimated_num"] is not None:
                    pending.append((None, None, None, None, row["tender_id"]))
                    withdrawn += 1
                pending_misses.append((row["tender_id"], sig, now_iso()))
            else:
                value, source = got
                pending.append(
                    (value, source, "derived", now_iso(), row["tender_id"]))
                estimated += 1
            if len(pending) + len(pending_misses) >= BATCH \
                    or examined % COMMIT_EVERY_EXAMINED == 0:
                _flush(writer, pending, pending_misses)
        _flush(writer, pending, pending_misses)
    finally:
        reader.close()
        writer.close()
    result = {"examined": examined, "estimated": estimated, "withdrawn": withdrawn,
              "unchanged_skipped": skipped}
    log.info("value estimate done: %s", result)
    return result


def _input_sig(row, doc_stat) -> str:
    """Everything estimate() reads, reduced to a string that changes with it."""
    h = hashlib.sha1()
    for part in (row["title"], row["work_description"], _tender_emd(row),
                 doc_stat[0], doc_stat[1]):
        h.update(repr(part).encode())
        h.update(b"\0")
    return h.hexdigest()


def _flush(conn, pending: list[tuple], misses: list[tuple] | None = None) -> None:
    if not pending and not misses:
        return
    begin_immediate(conn)
    if pending:
        conn.executemany(
            "UPDATE tenders SET value_estimated_num=?, value_estimated_source=?,"
            " value_estimated_confidence=?, value_estimated_at=? WHERE tender_id=?",
            pending)
    if misses:
        conn.executemany(
            "INSERT INTO value_estimate_misses (tender_id, sig, checked_at)"
            " VALUES (?, ?, ?) ON CONFLICT (tender_id) DO UPDATE"
            " SET sig = excluded.sig, checked_at = excluded.checked_at", misses)
    commit(conn)
    pending.clear()
    if misses:
        misses.clear()
