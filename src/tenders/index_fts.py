"""(Re)build the FTS5 search indexes from the base tables.

Kept explicit (rather than trigger-driven) so bulk loads stay fast and the sync
point is obvious. Safe to run repeatedly.

Both indexes are synced **incrementally**. ``docs_fts`` always was: it covers
the full text of every captured document, and rewriting that on every scraper
cycle would hold SQLite's single write lock for minutes and lock out the live
capture pass.

``tenders_fts`` used to be rebuilt wholesale on every call, on the reasoning
that it was "a few thousand short rows" edited in place, so nothing cheaper
stayed correct. That reasoning expired: the archive reached 95,779 tenders, and
``scripts/extract_loop.py`` calls this function after every extraction slice.
With a steady trickle of 1-3 newly captured documents the slices returned in
~8s, so a full ``DELETE`` + re-``INSERT`` of all 95,779 rows ran roughly every
14 seconds, continuously. That single mistake took the public site down on
2026-08-15: it saturated disk I/O, held the write lock almost permanently (the
web app's own writes started failing with "database is locked"), and grew the
WAL to **44 GB against a 1.9 GB database** — SQLite reuses but never shrinks a
WAL, so the space stayed gone until a manual TRUNCATE checkpoint. The web
process stopped answering entirely while still looking healthy to systemd.

So the tender side is now watermarked on ``tenders.last_updated_at`` and
touches only rows that actually changed. A steady state where nothing changed
writes nothing at all, which is the property that matters: this function is
called on a loop, and it must be free when there is no work.

``docs_fts`` is an **external-content** FTS5 table reading through the
``docs_fts_source`` view. As a default (contentful) table it stored a second
verbatim copy of every extracted document — measured at 97.8 MB of
``docs_fts_content`` against 97.8 MB of ``doc_text``, and growing one-for-one
with the archive. External content keeps only the inverted index and fetches
text from ``doc_text`` when a snippet is needed. The cost is that FTS5 no longer
notices writes to ``doc_text``: every change has to be pushed in here (see
``index_document``), and a mismatch is repaired by ``rebuild_fts(full=True)``.

The incremental path relies on ``docs_fts.rowid == documents.id``, which makes
"which documents are missing from the index?" a cheap rowid lookup instead of a
full scan of the index content. Databases predating either invariant are
detected via ``fts_state`` and repaired by one full rebuild.

Column order is load-bearing: the web layer calls ``snippet(docs_fts, 3, ...)``,
so ``text`` must stay the fourth column.
"""

from __future__ import annotations

import logging
import sqlite3

from .config import load_config
from .db import connect, init_db

log = logging.getLogger("index_fts")

# db.connect() sets no busy_timeout and the live scraper holds write locks;
# without this an index refresh dies on "database is locked".
BUSY_TIMEOUT_MS = 30_000

_ALIGNED_KEY = "docs_fts_rowid_aligned"
# When the last count-mismatch full rebuild of tenders_fts ran.
_LAST_FULL_KEY = "tenders_fts_last_full_rebuild"

# Minimum gap between count-triggered full rebuilds of tenders_fts.
#
# The count check below is a safety net against a writer that bypasses the
# watermark, and it must stay. But `counted != indexed` is *permanently* true
# while a backfill is inserting tenders — and on 2026-09-06 that turned the net
# into a trap: the detail backfill added ~160,000 tenders, every rebuild_fts
# call full-rebuilt all 722,000 rows holding a write lock, more tenders landed
# during the rebuild, so the next call rebuilt again. Extraction sat inside
# that step for 42 minutes at a stretch and the write lock it held is what
# produced the lock contention, stale snapshots and WAL growth chased for days.
#
# A drift that a full rebuild fixes is not urgent — it costs some tenders being
# briefly unsearchable, not lost. Once every six hours corrects it without
# letting the correction consume the machine.
FULL_REBUILD_COOLDOWN_S = 6 * 3600

# Tenders reindexed per transaction. Small enough that the exclusive write
# lock is released often — every other writer on this box waits behind it —
# and large enough that the per-transaction overhead stays negligible.
FTS_SYNC_CHUNK = 2_000
# Rows per transaction are sized by time, not count: 2,000 tenders take well
# under a second, 2,000 extracted documents (some of them megabytes of text)
# took long enough to make every other writer wait out its busy timeout.
FTS_TXN_TARGET_S = 1.0


def _timed_chunks(items: list, *, first: int = 50, most: int | None = None,
                  target_s: float = FTS_TXN_TARGET_S, clock=None):
    """Yield slices of ``items`` whose size adapts so that each one (the
    caller's whole transaction, timed from one yield to the next) takes about
    ``target_s``."""
    import time

    clock = clock or time.monotonic
    most = most or FTS_SYNC_CHUNK
    n, i = max(1, min(first, most)), 0
    while i < len(items):
        t0 = clock()
        chunk = items[i:i + n]
        yield chunk
        i += len(chunk)
        took = clock() - t0
        if took > 5 * target_s:
            log.warning("fts: a %d-row transaction held the write lock %.1fs",
                        len(chunk), took)
        if took < target_s / 2:
            n = min(most, n * 2)
        elif took > target_s * 2:
            n = max(1, n // 2)
_EXTERNAL_KEY = "docs_fts_external_content"
# Max tenders.last_updated_at that tenders_fts is known to cover.
_TENDERS_WATERMARK_KEY = "tenders_fts_synced_through"

_SOURCE_VIEW = "docs_fts_source"
# Stale index entries tolerated before a full rebuild (or 0.5% of the index).
STALE_REBUILD_MIN = 5000

# FTS5 external content matches the content table's columns by name, and
# doc_text has neither tender_id nor filename — hence a view rather than
# content='doc_text'. Restricting it to non-empty text is what keeps
# unextractable documents (zip bundles, RARs, failures) out of the index.
_SOURCE_VIEW_SQL = f"""
CREATE VIEW {_SOURCE_VIEW} AS
    SELECT t.document_id AS document_id,
           d.tender_id   AS tender_id,
           d.filename    AS filename,
           t.text        AS text
    FROM doc_text t
    JOIN documents d ON d.id = t.document_id
    WHERE t.text IS NOT NULL AND t.text != ''
"""

_DOCS_FTS_SQL = f"""
CREATE VIRTUAL TABLE docs_fts USING fts5(
    document_id UNINDEXED,
    tender_id UNINDEXED,
    filename,
    text,
    content='{_SOURCE_VIEW}',
    content_rowid='document_id',
    tokenize = 'porter unicode61 remove_diacritics 2'
)
"""

_FTS_COLUMNS = "rowid, document_id, tender_id, filename, text"
_SOURCE_SELECT = (
    f"SELECT document_id, document_id, tender_id, filename, text FROM {_SOURCE_VIEW}"
)


def open_writer(db_path):
    """Connection set up for write batches that share the DB with the scraper.

    Autocommit plus explicit BEGIN IMMEDIATE, because the default deferred
    transaction takes a read snapshot first and SQLite then refuses the upgrade
    to a write outright — busy_timeout does not apply to that case, so a passing
    scraper commit kills the batch after milliseconds. Grabbing the write lock
    up front turns the same contention into an ordinary, survivable wait.
    """
    conn = connect(db_path)
    conn.isolation_level = None
    conn.execute(f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}")
    return conn


def begin_immediate(conn, *, attempts: int = 5) -> None:
    """Open a write transaction, retrying briefly and then failing loudly."""
    import time

    if conn.in_transaction:
        return
    for attempt in range(attempts):
        try:
            conn.execute("BEGIN IMMEDIATE")
            return
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc) and "busy" not in str(exc):
                raise
            log.warning("write lock unavailable (attempt %d/%d): %s",
                        attempt + 1, attempts, exc)
            time.sleep(2 * (attempt + 1))
    raise sqlite3.OperationalError("could not acquire the write lock")


def commit(conn, *, attempts: int = 5) -> None:
    """Commit, retrying on lock contention and raising loudly if it never
    succeeds — a swallowed lock error means silently discarded work."""
    import time

    for attempt in range(attempts):
        try:
            conn.commit()
            return
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc) and "busy" not in str(exc):
                raise
            log.warning("commit blocked by lock (attempt %d/%d): %s",
                        attempt + 1, attempts, exc)
            time.sleep(2 * (attempt + 1))
    raise sqlite3.OperationalError("could not commit: database stayed locked")


def _ensure_state_table(conn) -> None:
    begin_immediate(conn)
    conn.execute("CREATE TABLE IF NOT EXISTS fts_state (key TEXT PRIMARY KEY, value TEXT)")
    commit(conn)


def _flag(conn, key: str) -> bool:
    row = conn.execute("SELECT value FROM fts_state WHERE key=?", (key,)).fetchone()
    return bool(row and row[0] == "1")


def _set_flag(conn, key: str) -> None:
    conn.execute("INSERT OR REPLACE INTO fts_state (key, value) VALUES (?, '1')", (key,))


def _state_get(conn, key: str) -> str | None:
    """Read an arbitrary fts_state value (``_flag`` only answers the '1' case)."""
    row = conn.execute("SELECT value FROM fts_state WHERE key=?", (key,)).fetchone()
    return row[0] if row else None


def _state_set(conn, key: str, value: str) -> None:
    conn.execute("INSERT OR REPLACE INTO fts_state (key, value) VALUES (?, ?)",
                 (key, value))


_TENDER_FTS_COLUMNS = ("tender_id, title, work_description, organisation_chain,"
                       " location, reference_number")


def _rebuild_tenders_full(conn) -> int:
    conn.execute("DELETE FROM tenders_fts")
    conn.execute(f"INSERT INTO tenders_fts ({_TENDER_FTS_COLUMNS})"
                 f" SELECT {_TENDER_FTS_COLUMNS} FROM tenders")
    return conn.execute("SELECT count(*) FROM tenders_fts").fetchone()[0]


def _tender_fts_rowids(conn, tender_ids) -> dict:
    """Map tender_id -> tenders_fts rowid, in a single scan.

    ``DELETE FROM tenders_fts WHERE tender_id = ?`` looks harmless and is the
    single most expensive statement in this module. tender_id is declared
    UNINDEXED, so fts5 cannot use the index to find the row and SQLite scans
    the whole table for every delete — 45,086 scans of a 721,929-row index in
    one pass on 2026-09-07, which pinned a core at 100% and held the write
    lock for as long as it ran. Chunking the transaction did not help: the
    work itself was quadratic, so the pass simply never finished.

    Resolving the rowids up front turns that into one scan for the whole pass,
    after which each delete is an ordinary O(log n) rowid lookup.

    Reads the %_content shadow table, whose layout is not contractual — hence
    the fallback to the slow-but-correct form if it is not shaped as expected.
    _snapshot_rowids reads %_docsize for the same reason and hedges the same
    way. c0 is the first declared column, tender_id.
    """
    if not tender_ids:
        return {}
    wanted = set(tender_ids)
    try:
        rows = conn.execute("SELECT id, c0 FROM tenders_fts_content").fetchall()
    except Exception:  # noqa: BLE001 - shadow table layout is not contractual
        log.warning("tenders_fts_content not readable; falling back to "
                    "per-id deletes, which are slow but correct")
        return {}
    out = {}
    for rid, tid in rows:
        if tid in wanted:
            out[tid] = rid
    return out


def _delete_tender_fts_rows(conn, tender_ids, rowids) -> None:
    """Remove index entries for ``tender_ids``, by rowid where it is known."""
    by_rowid = [(rowids[t],) for t in tender_ids if t in rowids]
    if by_rowid:
        conn.executemany("DELETE FROM tenders_fts WHERE rowid = ?", by_rowid)
    # Anything the map did not cover (never indexed, or no shadow table) still
    # has to go through the scanning form, so a missing map degrades to the
    # old behaviour rather than to a silently under-maintained index.
    missing = [(t,) for t in tender_ids if t not in rowids]
    if missing:
        conn.executemany("DELETE FROM tenders_fts WHERE tender_id = ?", missing)


def _sync_tenders_incremental(conn, *, full: bool = False) -> int:
    """Index only the tenders that changed since the last sync.

    Watermarked on ``tenders.last_updated_at``, which every write path already
    maintains (pipeline._store, latest_active.record_row, the enumerators).

    Two conditions fall back to a full rebuild rather than trusting the
    watermark, because a silently under-indexed archive is the one failure a
    search mirror must never have:

    * no watermark stored — a database from before this change, or a fresh one;
    * the index and the table disagree on row count, which means something was
      inserted by a path that did not come through here.

    The comparison is ``>=`` rather than ``>`` on purpose. The watermark is the
    max ``last_updated_at`` observed at sync time, and a writer committing in
    that same second would otherwise be skipped forever. Re-syncing the
    boundary row on the next pass costs one delete+insert and is idempotent;
    missing it costs a tender that can never be found again.

    Both sides of that comparison go through SQLite's ``datetime()`` rather than
    comparing the stored strings directly. Every writer here happens to use
    ``util.now_iso`` today (all 95,798 rows are ``...THH:MM:SS+00:00``), but a
    plain string compare silently depends on that: a row written as
    ``'2026-08-15 17:00:00'`` sorts *before* a watermark of
    ``'2026-08-15T16:59:00'``, because ``' ' < 'T'`` — so it would be skipped
    forever and that tender would never appear in search again. A test caught
    exactly this. ``datetime()`` normalises both formats to a common form, so
    the invariant no longer rests on every future writer picking the same
    string format. NULLs are swept in for the same reason: they can never
    satisfy a ``>=`` and would otherwise be indexed once and never refreshed.
    """
    counted = conn.execute("SELECT count(*) FROM tenders").fetchone()[0]
    indexed = conn.execute("SELECT count(*) FROM tenders_fts").fetchone()[0]
    watermark = _state_get(conn, _TENDERS_WATERMARK_KEY)

    drifted = counted != indexed
    if drifted and not full and watermark is not None:
        # Only let a count mismatch force a full rebuild if one has not run
        # recently — see FULL_REBUILD_COOLDOWN_S. During a backfill the counts
        # never agree, and obeying that literally rebuilds forever.
        import time as _time
        last = _state_get(conn, _LAST_FULL_KEY)
        try:
            since = _time.time() - float(last) if last else None
        except (TypeError, ValueError):
            since = None
        if since is not None and since < FULL_REBUILD_COOLDOWN_S:
            log.info("tenders_fts has %d rows against %d tenders, but a full "
                     "rebuild ran %.0f min ago; syncing incrementally instead",
                     indexed, counted, since / 60)
            drifted = False

    if full or watermark is None or drifted:
        if not full and watermark is not None and drifted:
            log.info("tenders_fts has %d rows against %d tenders; rebuilding",
                     indexed, counted)
        begin_immediate(conn)
        n = _rebuild_tenders_full(conn)
        import time as _time
        _state_set(conn, _LAST_FULL_KEY, str(_time.time()))
        commit(conn)
    else:
        # Chunked, committing as it goes. The comment this replaces said "the
        # set is small (what changed since the last pass, seconds ago)" — true
        # when the only writer was the live scraper, and badly false once the
        # detail backfill started changing tens of thousands of tenders. On
        # 2026-09-07 one pass had 45,086 tenders to reindex, and doing that in
        # a single transaction holds the exclusive write lock for minutes while
        # every other writer on the box blocks. That was the contention behind
        # a week of "database is locked" failures.
        #
        # Worse, it compounded: a pass killed before its single commit advanced
        # nothing, so the next pass had even more to do and held the lock even
        # longer. The watermark had not moved in over a day.
        #
        # Committing per chunk releases the lock repeatedly and makes progress
        # durable, so an interrupted pass resumes rather than restarting.
        changed = conn.execute(
            "SELECT tender_id, last_updated_at FROM tenders"
            " WHERE last_updated_at IS NULL"
            "    OR datetime(last_updated_at) >= datetime(?)"
            " ORDER BY datetime(last_updated_at)", (watermark,)).fetchall()
        rowids = _tender_fts_rowids(conn, [r[0] for r in changed])
        for chunk in _timed_chunks(changed, first=500):
            ids = [(r[0],) for r in chunk]
            begin_immediate(conn)
            _delete_tender_fts_rows(conn, [r[0] for r in chunk], rowids)
            conn.executemany(
                f"INSERT INTO tenders_fts ({_TENDER_FTS_COLUMNS})"
                f" SELECT {_TENDER_FTS_COLUMNS} FROM tenders WHERE tender_id = ?",
                ids)
            # Advance the watermark with each chunk so the work just committed
            # is not repeated if this pass is interrupted. NULLs sort first and
            # carry no timestamp to advance to, so they only move it once a
            # dated row appears in the chunk.
            high = max((r[1] for r in chunk if r[1]), default=None)
            if high:
                _state_set(conn, _TENDERS_WATERMARK_KEY, high)
            commit(conn)
        n = (indexed if not changed
             else conn.execute("SELECT count(*) FROM tenders_fts").fetchone()[0])

    # Stored already normalised, so the watermark itself is never the thing
    # that reintroduces a format mismatch.
    high = conn.execute("SELECT max(datetime(last_updated_at)) FROM tenders").fetchone()[0]
    if high:
        begin_immediate(conn)
        _state_set(conn, _TENDERS_WATERMARK_KEY, high)
        commit(conn)
    return n


def _ensure_external_content(conn) -> None:
    """Convert a legacy contentful docs_fts to external content, once.

    db.py still declares the contentful form with CREATE ... IF NOT EXISTS, so a
    freshly created database arrives here needing the same conversion; keying
    off the stored DDL rather than a flag makes that self-healing.
    """
    ddl = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='docs_fts'"
    ).fetchone()
    sql = (ddl[0] if ddl else "") or ""
    # `porter` is checked here too: a tokenizer cannot be altered in place, so a
    # stemmer change is the same operation as the content change — drop and
    # rebuild — and keying both off the stored DDL keeps it self-healing.
    if f"content='{_SOURCE_VIEW}'" in sql and "porter" in sql:
        return
    log.info("converting docs_fts to external content (drops the duplicate text copy)")
    begin_immediate(conn)
    conn.execute("DROP TABLE IF EXISTS docs_fts")
    conn.execute(f"DROP VIEW IF EXISTS {_SOURCE_VIEW}")
    conn.execute(_SOURCE_VIEW_SQL)
    conn.execute(_DOCS_FTS_SQL)
    conn.execute("INSERT INTO docs_fts(docs_fts) VALUES('rebuild')")
    _set_flag(conn, _ALIGNED_KEY)
    _set_flag(conn, _EXTERNAL_KEY)
    commit(conn)


_TENDERS_FTS_SQL = """
CREATE VIRTUAL TABLE tenders_fts USING fts5(
    tender_id UNINDEXED,
    title,
    work_description,
    organisation_chain,
    location,
    reference_number,
    tokenize = 'porter unicode61 remove_diacritics 2'
)
"""


def _ensure_tenders_tokenizer(conn) -> None:
    """Rebuild tenders_fts if it predates the Porter stemmer.

    FTS5 tokenizers are fixed at creation, so adding stemming means dropping the
    index and building it again — there is no ALTER. Detected from the stored
    DDL rather than a flag so that any database, however old, repairs itself on
    the next indexing pass. The watermark is cleared so the sync that follows
    treats every tender as unseen.
    """
    ddl = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='tenders_fts'"
    ).fetchone()
    if ddl and "porter" in ((ddl[0] or "")):
        return
    log.info("rebuilding tenders_fts with the porter stemmer "
             "(searches for 'bollard' and 'bollards' will converge)")
    begin_immediate(conn)
    conn.execute("DROP TABLE IF EXISTS tenders_fts")
    conn.execute(_TENDERS_FTS_SQL)
    conn.execute("DELETE FROM fts_state WHERE key = ?", (_TENDERS_WATERMARK_KEY,))
    commit(conn)


def _indexed_count(conn) -> int:
    """Rows in the index, counted from the docsize shadow table.

    ``count(*)`` on an external-content table joins back to the content view for
    every row; the shadow table answers the same question from an integer index.
    """
    try:
        return conn.execute("SELECT count(*) FROM docs_fts_docsize").fetchone()[0]
    except Exception:  # noqa: BLE001 - shadow table layout is not contractual
        return conn.execute("SELECT count(*) FROM docs_fts").fetchone()[0]


def _rebuild_docs_full(conn) -> int:
    conn.execute("INSERT INTO docs_fts(docs_fts) VALUES('rebuild')")
    _set_flag(conn, _ALIGNED_KEY)
    return _indexed_count(conn)


def _snapshot_rowids(conn) -> None:
    """Copy the indexed document ids into temp._fts_have.

    Reads fts5's ``%_docsize`` shadow table, whose primary key is the rowid, so
    this is an index-only scan. The obvious ``SELECT rowid FROM docs_fts`` is a
    full scan that decodes the stored text of every row — tolerable at 5k
    documents, ruinous as the archive grows.
    """
    conn.execute("DROP TABLE IF EXISTS temp._fts_have")
    conn.execute("CREATE TEMP TABLE _fts_have (doc_id INTEGER PRIMARY KEY)")
    try:
        conn.execute("INSERT INTO temp._fts_have SELECT id FROM docs_fts_docsize")
    except Exception:  # noqa: BLE001 - shadow table layout is not contractual
        conn.execute("INSERT INTO temp._fts_have SELECT rowid FROM docs_fts")


def _sync_docs_incremental(conn) -> int:
    """Add newly extracted documents; return the resulting row count.

    Retiring an entry needs the text that was indexed, and for a document that
    has already lost its doc_text row that text is simply gone — so stale
    entries are repaired by a full rebuild instead. In normal operation there
    are none: index_document removes an entry at the moment its text changes.
    """
    _snapshot_rowids(conn)

    stale = conn.execute(
        f"SELECT count(*) FROM temp._fts_have "
        f"WHERE doc_id NOT IN (SELECT document_id FROM {_SOURCE_VIEW})"
    ).fetchone()[0]
    # A full rebuild holds the write lock for as long as it takes to re-index
    # 1.9 GB of text: on 2026-11-13 one stale entry set it off at 08:22, and
    # for twenty minutes the scraper, the stage sweep and every other writer
    # failed on "database is locked" while the WAL grew past 4 GB. A stale
    # entry only costs a search an excerpt it cannot explain (results join
    # back to documents), so a handful are tolerated and the rebuild waits
    # until they are a real share of the index.
    indexed = _indexed_count(conn)
    if stale and stale < max(STALE_REBUILD_MIN, indexed // 200):
        log.info("docs_fts has %d stale entr(ies); tolerated below %d, no rebuild", stale,
                 max(STALE_REBUILD_MIN, indexed // 200))
        stale = 0
    if stale:
        log.info("docs_fts has %d stale entr(ies); rebuilding", stale)
        conn.execute("DROP TABLE temp._fts_have")
        begin_immediate(conn)
        try:
            n = _rebuild_docs_full(conn)
            commit(conn)
        except Exception:
            conn.rollback()
            raise
        return n

    # Chunked and committed as it goes, for the same reason the tenders sync
    # is: one INSERT..SELECT covering everything newly extracted is a single
    # statement holding the exclusive write lock for as long as it takes, and
    # "everything newly extracted" is not small during a backfill — extraction
    # is adding 3,000 documents every 15 minutes and had 490,537 still queued
    # on 2026-09-07. Committing per chunk keeps the lock available to the live
    # scraper and the detail backfill, and makes the work durable: a pass that
    # is interrupted keeps what it indexed instead of redoing it next time.
    #
    # Correctness does not depend on the id list staying accurate while we go:
    # each chunk re-checks the index, so a document that index_document
    # happened to index in between is skipped rather than double-inserted.
    #
    # The re-check reads the %_docsize shadow table, NOT docs_fts. On an
    # external-content table a query against docs_fts is answered from the
    # *content view*, so "WHERE rowid NOT IN (SELECT rowid FROM docs_fts)" is
    # always empty and would silently skip every row — which is precisely what
    # it did on the first attempt at this, indexing nothing while reporting
    # success. _snapshot_rowids reads the same shadow table for the same
    # reason.
    pending = [r[0] for r in conn.execute(
        f"SELECT document_id FROM {_SOURCE_VIEW}"
        " WHERE document_id NOT IN (SELECT doc_id FROM temp._fts_have)"
        " ORDER BY document_id").fetchall()]
    conn.execute("DROP TABLE temp._fts_have")

    for chunk in _timed_chunks(pending, first=20):
        marks = ",".join("?" * len(chunk))
        begin_immediate(conn)
        conn.execute(
            f"INSERT INTO docs_fts ({_FTS_COLUMNS}) {_SOURCE_SELECT}"
            f" WHERE document_id IN ({marks})"
            "  AND document_id NOT IN (SELECT id FROM docs_fts_docsize"
            f"                         WHERE id IN ({marks}))",
            chunk + chunk)
        commit(conn)

    return _indexed_count(conn)


def ensure_docs_fts_aligned(conn) -> None:
    """Bring docs_fts to the shape index_document() requires, repairing once.

    Callers that write index rows themselves (extract_text) need external
    content in place and ``rowid == documents.id``; inserting at
    rowid=document_id against a legacy index would collide with an unrelated row.
    """
    _ensure_state_table(conn)
    _ensure_external_content(conn)
    if _flag(conn, _ALIGNED_KEY):
        return
    log.info("docs_fts rowids not aligned; rebuilding once")
    _rebuild_docs_full(conn)
    conn.commit()


def index_document(conn, doc_id: int, tender_id, filename, text,
                   old_text: str | None = None) -> None:
    """Refresh one document's entry in docs_fts.

    Called as each document is extracted so the site becomes searchable
    continuously rather than only after a whole catch-up pass finishes — an
    interrupted multi-hour run must still leave everything it did index behind.

    ``old_text`` is the text currently indexed for this document, if any.
    External content means FTS5 cannot look the old terms up itself: they have
    to be handed back verbatim for it to unpick them, and this is the only
    moment they are still available. Callers must pass it whenever they are
    replacing text (re-extraction, a re-published document); omitting it for a
    document that was indexed leaves stale terms that only a full rebuild clears.
    Requires ensure_docs_fts_aligned() to have run on this database.
    """
    if old_text:
        conn.execute(
            f"INSERT INTO docs_fts (docs_fts, {_FTS_COLUMNS}) "
            "VALUES ('delete', ?, ?, ?, ?, ?)",
            (doc_id, doc_id, tender_id, filename, old_text),
        )
    if text:
        conn.execute(
            f"INSERT INTO docs_fts ({_FTS_COLUMNS}) VALUES (?, ?, ?, ?, ?)",
            (doc_id, doc_id, tender_id, filename, text),
        )


def rebuild_fts(db_path=None, *, full: bool = False) -> dict:
    cfg = load_config()
    db_path = db_path or cfg.db_path
    init_db(db_path)
    conn = open_writer(db_path)
    try:
        _ensure_state_table(conn)
        _ensure_tenders_tokenizer(conn)
        _ensure_external_content(conn)

        # No transaction here: _sync_tenders_incremental manages its own, in
        # chunks, committing as it goes. Wrapping it in one would defeat that
        # entirely — a single transaction around 45,086 tenders is what held
        # the exclusive write lock for minutes and blocked every other writer.
        n_meta = _sync_tenders_incremental(conn, full=full)

        # Same as above: the incremental path commits in chunks and must not
        # be wrapped. Only the full rebuild — which is all-or-nothing by
        # nature, since it empties the index first — takes a transaction.
        if full or not _flag(conn, _ALIGNED_KEY):
            begin_immediate(conn)
            n_docs = _rebuild_docs_full(conn)
            commit(conn)
        else:
            n_docs = _sync_docs_incremental(conn)
    finally:
        conn.close()

    result = {"tenders_indexed": n_meta, "docs_indexed": n_docs}
    log.info("FTS rebuilt: %s", result)
    return result
