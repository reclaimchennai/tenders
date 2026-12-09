"""FTS5 query building and search execution for the web app.

User input is sanitized into safe FTS5 MATCH syntax: quoted phrases are kept as
phrases, bare words become prefix terms ("term"*), and all FTS operator
characters are stripped so a stray quote or AND can never raise a syntax error.
"""

from __future__ import annotations

import re
from typing import Sequence

from .excerpt import Term, compile_terms, excerpt, matches, opening

_PHRASE = re.compile(r'"([^"]+)"')
# Characters with special meaning to FTS5 that we strip from bare terms.
_FTS_SPECIAL = re.compile(r'[\^\*\(\)\":\-+]')
# What the index's unicode61 tokenizer will make of a term once FTS5 has it.
_TOKENS = re.compile(r"[^\W_]+")


def _parse(query: str) -> list[tuple[str, Term]]:
    """Each part of the query as ``(FTS5 fragment, what it will match)``.

    Both halves come out of one pass on purpose. The excerpt builder has to
    search a document for exactly what FTS5 searched the index for, and the only
    way to be sure of that is for the two descriptions of a term to be produced
    together — a second parser over the user's string would be free to drift.
    """
    if not query or not query.strip():
        return []
    parts: list[tuple[str, Term]] = []

    # Pull out quoted phrases first.
    for m in _PHRASE.finditer(query):
        phrase = m.group(1).strip()
        phrase = phrase.replace('"', "")
        if phrase:
            parts.append((f'"{phrase}"', Term(tuple(_TOKENS.findall(phrase)), False)))
    rest = _PHRASE.sub(" ", query)

    # Every bare word is emitted quoted. Stripping punctuation is not enough to
    # make a word safe: AND, OR, NOT and NEAR are FTS5 operators as *barewords*,
    # so "road AND bridge" — an entirely reasonable thing to type into a search
    # box — compiled to `road* AND* bridge*` and raised a syntax error, which
    # the site served as a 500. Quoting turns each word back into a literal, and
    # "word"* is the phrase-prefix form, so matching is unchanged for every
    # query that already worked.
    for token in rest.split():
        clean = _FTS_SPECIAL.sub("", token).strip()
        tokens = tuple(_TOKENS.findall(clean))
        if len(clean) >= 2:
            parts.append((f'"{clean}"*', Term(tokens, True)))
        elif clean:
            parts.append((f'"{clean}"', Term(tokens, False)))

    return parts


# A GePNIC tender id — "2026_PWD_693814_1" — and the bare numeric core of one.
# Reference numbers are matched loosely: they are department-invented and vary
# ("PWD/BCMC1/05-1/2026-27", "4735/A2/2026"), but a slash plus a digit is not
# something a person types when they mean a keyword.
_TENDER_ID_RE = re.compile(r"^\s*(\d{4}_[A-Za-z]+_\d+_\d+)\s*$")
_ID_CORE_RE = re.compile(r"^\s*(\d{5,})\s*$")
_REF_RE = re.compile(r"^\s*([\w.-]+/[\w./-]*\d[\w./-]*)\s*$")


def identifier_filter(query: str) -> tuple[str, str] | None:
    """Route an identifier-shaped query to the field that can actually match it.

    ``tenders_fts`` declares ``tender_id UNINDEXED``, so the main search box —
    which is a full-text MATCH — could never find a tender by its id. Pasting
    "2026_PWD_693814_1" returned "0 found" on a tender that is sitting in the
    archive, which reads as "you do not have this" rather than "you searched
    the wrong field". The id is the single most natural thing to paste from a
    portal page, a notice or one of this site's own share links.

    Indexing the column instead would work, but an id is an exact key, not
    prose: a LIKE against the column is precise, needs no reindex, and matches
    the numeric core on its own so "693814" finds it too.

    Returns (field, value) for the caller to pass as a filter, or None when the
    query is ordinary text.
    """
    for rx, field in ((_TENDER_ID_RE, "tender_id"), (_ID_CORE_RE, "tender_id"),
                      (_REF_RE, "ref_number")):
        m = rx.match(query or "")
        if m:
            return field, m.group(1)
    return None


def build_match(query: str) -> str | None:
    """Turn free text into a safe FTS5 MATCH expression (implicit AND)."""
    parts = [fragment for fragment, _ in _parse(query)]
    return " ".join(parts) if parts else None


def parse_terms(query: str) -> list[Term]:
    """What ``build_match(query)`` will actually match, for the excerpt builder."""
    return [term for _, term in _parse(query)]


# Ranking an FTS5 match in the same SELECT that joins the base table defeats
# FTS5's own ordering: SQLite cannot push `ORDER BY rank` into the virtual table
# across a join, so it falls back to a temp b-tree — and because snippet() is in
# the select list, it builds a snippet for *every* match before throwing all but
# 25 away. Ranking and paginating against the FTS table alone lets FTS5 consume
# the ORDER BY, so snippet() runs on one page's worth of rows. Measured on a
# 15,341-document corpus, a query matching 5,818 documents: 203 ms -> 6 ms, and
# flat instead of linear in the offset (page 100 was 624 ms, now still ~6 ms).
_TENDER_HITS = """
    SELECT tender_id,
           snippet(tenders_fts, 2, '<mark>', '</mark>', ' … ', 12) AS snip,
           rank AS rank
    FROM tenders_fts WHERE tenders_fts MATCH ? ORDER BY rank LIMIT ? OFFSET ?
"""

# work_description/product_category/tender_category are here for the headline
# composer, not for display: a tender titled "OT 44/25-26" can only be named
# from them (see shortnames.headline). They cost nothing — same row, no join.
_TENDER_COLUMNS = """
    t.tender_id, t.title, t.short_name, t.organisation_chain, t.location,
    t.tender_value_raw, t.tender_type, t.published_date, t.closing_date,
    t.status, t.source, t.cancelled_at, t.awarded_at, t.awarded_to,
    t.award_value_num, t.work_description, t.product_category, t.tender_category
"""


def search_tenders(conn, match: str, limit: int, offset: int) -> tuple[list[dict], int]:
    total = conn.execute(
        "SELECT count(*) FROM tenders_fts WHERE tenders_fts MATCH ?", (match,)
    ).fetchone()[0]
    rows = conn.execute(
        f"""
        WITH hits AS MATERIALIZED ({_TENDER_HITS})
        SELECT {_TENDER_COLUMNS}, h.snip AS snip, h.rank AS rank
        FROM hits h JOIN tenders t ON t.tender_id = h.tender_id
        ORDER BY h.rank
        """,
        (match, limit, offset),
    ).fetchall()
    return [dict(r) for r in rows], total


def distinct_values(conn, column: str) -> list[str]:
    """Distinct non-empty values of a whitelisted column, for filter dropdowns."""
    allowed = {"tender_type", "tender_category", "product_category"}
    if column not in allowed:
        return []
    rows = conn.execute(
        f"SELECT DISTINCT {column} FROM tenders WHERE {column} IS NOT NULL "
        f"AND {column} <> '' ORDER BY {column}").fetchall()
    return [r[0] for r in rows]


# GePNIC detail-page fields kept verbatim in raw_json — every one is searchable
# via json_extract. Whitelisted here to keep paths injection-safe.
RAW_KEYS = {
    "form_of_contract": "Form Of Contract",
    "payment_mode": "Payment Mode",
    "contract_type": "Contract Type",
    "sub_category": "Sub category",
}
# GePNIC "Selection Criteria" yes/no flags.
CRITERIA = {
    "two_stage": "Allow Two Stage Bidding",
    "nda": "Should Allow NDA Tender",
    "preferential": "Allow Preferential Bidder",
    "gte": "General Technical Evaluation Allowed",
    "ite": "ItemWise Technical Evaluation Allowed",
    "fee_exempt": "Tender Fee Exemption Allowed",
    "emd_exempt": "EMD Exemption Allowed",
    "withdrawal": "Withdrawal Allowed",
}


def raw_json_options(conn, key: str) -> list[str]:
    """Distinct values of a whitelisted raw_json field, for a dropdown."""
    json_key = RAW_KEYS.get(key)
    if not json_key:
        return []
    path = '$."' + json_key.replace('"', '') + '"'
    rows = conn.execute(
        "SELECT DISTINCT json_extract(raw_json, ?) v FROM tenders "
        "WHERE v IS NOT NULL AND v <> '' AND v <> 'NA' ORDER BY v", (path,)).fetchall()
    return [r[0] for r in rows]


def organisation_options(conn) -> list[str]:
    """Distinct top-level departments (first segment of the ``||`` org chain)."""
    rows = conn.execute(
        """
        SELECT DISTINCT
          TRIM(substr(organisation_chain, 1,
               CASE WHEN instr(organisation_chain, '||') > 0
                    THEN instr(organisation_chain, '||') - 1
                    ELSE length(organisation_chain) END)) AS dept
        FROM tenders
        WHERE organisation_chain IS NOT NULL AND organisation_chain <> ''
        ORDER BY dept
        """
    ).fetchall()
    return [r[0] for r in rows if r[0]]


def _many(value: str | Sequence[str] | None) -> list[str]:
    """Normalise a filter argument to a list of wanted values.

    Every one of these fields accepts either a single string — which is what an
    old ``?org=X`` link and every pre-existing caller passes — or a sequence of
    them meaning "any of these". Blanks are dropped rather than matched: the
    dropdowns submit an empty value for "Any", and a filter for the empty string
    would return nothing at all.
    """
    if not value:
        return []
    if isinstance(value, str):
        value = (value,)
    return [v for v in (str(x).strip() for x in value) if v]


def _prefix_range(prefix: str) -> tuple[str, str]:
    """Half-open ``[prefix, next)`` bounds equivalent to ``LIKE 'prefix%'``.

    A range is what ``idx_tenders_org`` can actually seek. ``LIKE`` cannot use it
    at all — SQLite only considers an index for LIKE when the pattern is
    case-sensitive, and the default is not — so every organisation filter used to
    scan the whole index: 8.6 ms for one department, 15.8 ms for three, growing
    with the archive. As bounds it is 0.8 ms and 2.6 ms, on identical result
    counts (13,674 and 16,087 measured against 77,321 tenders).

    Two behaviour changes come with it, both wanted. The match is now
    case-sensitive, which is what the values are: every organisation link on this
    site is built from a stored chain or picked from a list of them. And ``_`` and
    ``%`` stop being wildcards — under LIKE, filtering by the real department
    "Dean_VCRI_Theni" quietly matched any character where the underscores were.

    UTF-8 orders codepoints, so incrementing the last one bounds the range for
    non-ASCII names too.
    """
    return prefix, prefix[:-1] + chr(ord(prefix[-1]) + 1)


def _any_of(column: str, values: list[str]) -> str:
    """``col IN (?,?,?)`` — placeholders counted, never a user value spliced in."""
    return f"{column} IN ({','.join('?' * len(values))})"


# ---------------------------------------------------------------------------
# Status and sort
# ---------------------------------------------------------------------------

# SQLite's datetime('now') is UTC; the portal's dates are naive IST wall clock
# (see util.parse_date). Comparing them directly mislabels every tender for the
# 5.5 hours around its deadline, which is exactly the window a reader cares
# about most. Shifting "now" into IST is the same correction dashboard.py makes
# in Python.
_IST_NOW = "datetime('now','+5 hours','+30 minutes')"
# The same instant in the stored format. Every closing_date and published_date
# is written as YYYY-MM-DDTHH:MM:SS (util.parse_date; all 736,303 checked on
# 2026-10-16), so comparing the column itself orders exactly as datetime()
# does, and unlike datetime(column) it can use the date indexes: "live" went
# from a 1.1 s walk of every unawarded tender, twice per page, to a range seek.
_IST_NOW_STORED = "strftime('%Y-%m-%dT%H:%M:%S','now','+5 hours','+30 minutes')"

# These MUST mirror dashboard.tender_state's precedence, because that function
# paints the pill on the very card this filter selects. If they drift, the
# archive filters to "Cancelled" and shows a row labelled "Awarded", and a
# reader has no way to tell which of the two the site actually believes.
#
#   cancelled outranks everything, award included — a cancelled tender's
#   closing date still arrives on schedule;
#   awarded outranks every date-derived state — the award is a signed document,
#   the dates are only a schedule.
#
# "Not cancelled" and "not awarded" are never a narrow way in: they hold for
# 99% and 70% of the archive. Without table statistics the planner takes them
# anyway, over the closing-date range (5,385 live tenders: 1.5 s against
# 0.01 s) and over a bidder's own tenders (279 awarded to one firm: 1.76 s
# against 0.00 s to count, and the API page took 83 s). The `+` keeps those
# two tests out of index selection; they are still checked on every row.
_NOT_SETTLED_ROWWISE = "+t.cancelled_at IS NULL AND +t.awarded_at IS NULL"
_NOT_SETTLED = _NOT_SETTLED_ROWWISE
STATUS_FILTERS: dict[str, str] = {
    "cancelled": "t.cancelled_at IS NOT NULL",
    "awarded": "+t.cancelled_at IS NULL AND t.awarded_at IS NOT NULL",
    # "Live" here means live to a bidder: open now and accepting bids. It
    # deliberately covers tender_state's "Closing today" too, which is a
    # sub-case of live wearing an amber pill, not a separate state.
    "live": (f"{_NOT_SETTLED_ROWWISE} AND t.closing_date IS NOT NULL"
             f" AND t.closing_date > {_IST_NOW_STORED}"
             f" AND (t.published_date IS NULL"
             f"      OR t.published_date <= {_IST_NOW_STORED})"),
    "upcoming": (f"{_NOT_SETTLED_ROWWISE} AND t.closing_date IS NOT NULL"
                 f" AND t.closing_date > {_IST_NOW_STORED}"
                 f" AND t.published_date IS NOT NULL"
                 f" AND t.published_date > {_IST_NOW_STORED}"),
    "closed": (f"{_NOT_SETTLED} AND t.closing_date IS NOT NULL"
               f" AND t.closing_date <= {_IST_NOW_STORED}"),
    # Not a defect in the archive: the portal's status lists publish no dates at
    # all, and tens of thousands of recovered tenders legitimately have none.
    "undated": f"{_NOT_SETTLED} AND t.closing_date IS NULL",
}

# Ordering. Every one ends in tender_id because none of these columns is
# unique — 4,079 tenders share a NULL closing_date and 337 share one timestamp
# — and an ORDER BY with ties is not an order at all under LIMIT/OFFSET: the
# sequence within a tie is whatever the plan emits, so an insert by the scraper
# shifts rows under the offset and page 3 skips what page 2 never showed.
#
# NULLs are pushed last in every sort rather than being left to SQLite's
# "NULLs first on ASC": a page of undated rows is a useless first page whichever
# direction was asked for.
SORTS: dict[str, str] = {
    "closing_desc": "t.closing_date IS NULL, t.closing_date DESC, t.tender_id DESC",
    "closing_asc": "t.closing_date IS NULL, t.closing_date ASC, t.tender_id ASC",
    "published_desc": "t.published_date IS NULL, t.published_date DESC, t.tender_id DESC",
    "published_asc": "t.published_date IS NULL, t.published_date ASC, t.tender_id ASC",
    "value_desc": "t.tender_value_num IS NULL, t.tender_value_num DESC, t.tender_id DESC",
    "value_asc": "t.tender_value_num IS NULL, t.tender_value_num ASC, t.tender_id ASC",
    # Sorted on the title the reader is actually shown. COLLATE NOCASE so
    # "Widening" and "widening" sit together instead of in two alphabets.
    "name_asc": "t.title IS NULL, t.title COLLATE NOCASE ASC, t.tender_id ASC",
    "name_desc": "t.title IS NULL, t.title COLLATE NOCASE DESC, t.tender_id DESC",
}
DEFAULT_SORT = "closing_desc"
# Orders with an index of their own (db.py), used when a filter is broad.
_ORDER_INDEX = {
    SORTS["closing_desc"]: "idx_tenders_closing_order",
    SORTS["published_desc"]: "idx_tenders_published_order",
}


def _broad_filter_rows(conn) -> int:
    """1% of the archive, at least 5,000: past this, walking the ordering
    index finds 25 matches sooner than sorting every match."""
    from .cache import cached
    n = cached(("tender_rows",), 3600.0,
               lambda: conn.execute("SELECT max(rowid) FROM tenders").fetchone()[0] or 0)
    return max(5000, n // 100)


def _no_index(expr: str) -> str:
    """Prefix each ordering column with `+` so SQLite will not use an index for it.

    Explained at the ORDER BY in search_tenders_advanced: with a filter applied,
    letting the planner satisfy the order from an index makes it walk the whole
    index discarding non-matching rows, which costs 32 ms for a filter that
    matches nothing and grows with the archive. Sorting the filtered set instead
    is bounded by how much the filter kept.
    """
    return re.sub(r"\bt\.(\w+)", r"+t.\1", expr)

# Shown in the sort menu, in this order.
SORT_LABELS: tuple[tuple[str, str], ...] = (
    ("relevance", "Best match"),
    ("closing_desc", "Closing date — latest first"),
    ("closing_asc", "Closing date — earliest first"),
    ("published_desc", "Published — newest first"),
    ("published_asc", "Published — oldest first"),
    ("value_desc", "Value — highest first"),
    ("value_asc", "Value — lowest first"),
    ("name_asc", "Name — A to Z"),
    ("name_desc", "Name — Z to A"),
)
# (value, label, css). The css is dashboard.tender_state's own class for that
# state, so the filter chip is painted by the existing palette rather than a
# parallel one — a filter that does not look like the pill it selects invites
# the reader to wonder whether they are the same thing.
STATUS_LABELS: tuple[tuple[str, str, str], ...] = (
    ("live", "Live", "st-live"),
    ("upcoming", "Not yet open", "st-pending"),
    ("closed", "Closed", "st-closed"),
    ("awarded", "Awarded", "st-awarded"),
    ("cancelled", "Cancelled", "st-cancelled"),
    ("undated", "No dates", "st-unknown"),
)


def status_clause(statuses: Sequence[str]) -> tuple[str, list]:
    """SQL for a set of statuses, OR-ed together. Empty means no restriction."""
    picked = [s for s in statuses if s in STATUS_FILTERS]
    if not picked:
        return "", []
    return "(" + " OR ".join(f"({STATUS_FILTERS[s]})" for s in picked) + ")", []


def search_tenders_advanced(conn, match: str | None,
                            org: str | Sequence[str] = "", date_from: str = "",
                            date_to: str = "", category: str | Sequence[str] = "",
                            captured: str = "",
                            tender_type: str | Sequence[str] = "",
                            product_category: str | Sequence[str] = "",
                            tender_id: str = "", ref_number: str = "", pincode: str = "",
                            value_min: str = "", value_max: str = "",
                            form_of_contract: str | Sequence[str] = "",
                            payment_mode: str | Sequence[str] = "",
                            criteria: tuple = (),
                            bidder: str = "",
                            status: str | Sequence[str] = "",
                            sort: str = "",
                            limit: int = 25, offset: int = 0
                            ) -> tuple[list[dict], int]:
    """Search tenders by any combination of the GePNIC advanced-search fields we
    hold data for (keyword FTS, organisation, date range, category, product
    category, tender type, tender id, reference number, pincode, value range,
    captured-docs). Any subset may be empty.

    The six list-valued fields OR *within* themselves and AND *across* — picking
    two departments and two categories asks for "either department, and either
    category", which is what a set of tag chips looks like it should mean.
    """
    where: list[str] = []
    params: list = []
    if match:
        joins = "JOIN tenders_fts ON tenders_fts.tender_id = t.tender_id"
        where.append("tenders_fts MATCH ?")
        params.append(match)
        select_snip = ("snippet(tenders_fts, 2, '<mark>', '</mark>', ' … ', 12) AS snip, "
                       "bm25(tenders_fts) AS rank")
    else:
        joins = ""
        select_snip = "NULL AS snip, 0 AS rank"
    # Organisation is a prefix match, not equality: the chips in a listing filter
    # by the chain up to and including themselves, so "this department and
    # everything under it".
    orgs = _many(org)
    if orgs:
        where.append("(" + " OR ".join(
            ["(t.organisation_chain >= ? AND t.organisation_chain < ?)"] * len(orgs)) + ")")
        for o in orgs:
            lo, hi = _prefix_range(o)
            params.extend((lo, hi))
    # Bidder is an EXISTS against tender_bids rather than a join, so a firm that
    # bid twice on one tender still yields one row. Matched exactly and
    # case-insensitively against the stored name: /db shows a cleaned-up label
    # but links with the raw string, so the two always agree on which firm is
    # meant. idx_bids_bidder is declared COLLATE NOCASE, so this uses it.
    if bidder:
        # IN, not EXISTS. The EXISTS form drives from tenders and probes the bid
        # table once per row — 725,019 probes, which did not return inside three
        # minutes. This resolves the bidder first through idx_bids_bidder
        # (declared COLLATE NOCASE) and hands the planner a small id set: 4,518
        # ids for the largest bidder in the archive, in 0.02s.
        #
        # Matched exactly rather than by prefix or LIKE: /db renders a cleaned
        # label but links with the raw stored string, so the two always agree on
        # which firm is meant, and two firms differing only in punctuation stay
        # distinct.
        where.append("t.tender_id IN (SELECT tb.tender_id FROM tender_bids tb"
                     "                 WHERE tb.bidder = ? COLLATE NOCASE)")
        params.append(bidder)
    if date_from:
        where.append("substr(t.published_date, 1, 10) >= ?")
        params.append(date_from)
    if date_to:
        where.append("substr(t.published_date, 1, 10) <= ?")
        params.append(date_to)
    # Category has three values and its smallest (Services) is 27,673
    # tenders, so its index is never the best way in: alone, the filter is
    # broad and the ordering index serves it; with "live" or an organisation,
    # theirs is narrower. The `+` keeps it from winning by default (live +
    # Works sorted 604,907 rows, 3.7 s).
    for column, wanted in (("+t.tender_category", category),
                           ("t.tender_type", tender_type),
                           ("t.product_category", product_category)):
        values = _many(wanted)
        if values:
            where.append(_any_of(column, values))
            params.extend(values)
    if tender_id:
        where.append("t.tender_id LIKE ?")
        params.append(f"%{tender_id}%")
    if ref_number:
        where.append("t.reference_number LIKE ?")
        params.append(f"%{ref_number}%")
    if pincode:
        where.append("t.pincode = ?")
        params.append(pincode)
    if value_min:
        try:
            where.append("t.tender_value_num >= ?")
            params.append(float(value_min))
        except ValueError:
            where.pop()
    if value_max:
        try:
            where.append("t.tender_value_num <= ?")
            params.append(float(value_max))
        except ValueError:
            where.pop()
    # The json_extract expressions are spelled exactly as idx_tenders_form_of_contract
    # and idx_tenders_payment_mode declare them; SQLite only matches an expression
    # index on a byte-identical expression, so reformatting these silently drops
    # them to a full scan.
    for expr, wanted in (
            ("json_extract(t.raw_json, '$.\"Form Of Contract\"')", form_of_contract),
            ("json_extract(t.raw_json, '$.\"Payment Mode\"')", payment_mode)):
        values = _many(wanted)
        if values:
            where.append(_any_of(expr, values))
            params.extend(values)
    for crit in criteria:
        json_key = CRITERIA.get(crit)
        if json_key:
            where.append(f"json_extract(t.raw_json, '$.\"{json_key}\"') = 'Yes'")
    stat_sql, _ = status_clause(_many(status))
    if stat_sql:
        where.append(stat_sql)
    if captured == "yes":
        # Deliberately IN and not EXISTS: the list subquery is built once off
        # idx_docs_status, while the correlated EXISTS re-probes per tender
        # (measured at 10x corpus: 3.9 ms vs 45.4 ms).
        where.append("t.tender_id IN (SELECT tender_id FROM documents WHERE status='captured')")
    clause = " AND ".join(where) if where else "1=1"

    # Date order needs a tiebreaker to be an order at all: closing_date is far
    # from unique (4,079 tenders share NULL, 337 share a single timestamp), so
    # without tender_id the sequence within a tie is whatever the plan happens
    # to emit. That is what makes paging lossy — the scraper inserts a row, the
    # arbitrary order shifts under the offset, and page 3 skips a tender page 2
    # never showed. On (closing_date, tender_id) the order is total, so walking
    # the pages visits every tender exactly once.
    #
    # Which plan should produce that order depends on whether anything is
    # filtered, and getting it wrong is expensive in one specific direction.
    # Unfiltered, idx_tenders_closing_id yields the first 25 rows by walking 25
    # index entries. Filtered, the planner still reaches for that index and then
    # discards rows that fail the filter — so a filter that matches *nothing*
    # walks the entire index before admitting defeat (32 ms, and it grows with
    # the archive). The `+` disables the index for ordering and sorts the
    # filtered set instead, which is bounded by how much the filter kept:
    #   filter            index-ordered   sorted
    #   none                     0.0 ms   10.9 ms
    #   category=Goods           2.1 ms    1.2 ms
    #   criteria, 0 matches     32.5 ms   12.8 ms
    #   EMD-exempt, 2,297       8.9 ms    3.4 ms
    #
    # An explicit sort overrides all of that: the reader asked for an order, so
    # they get it even where relevance would otherwise win. The `+` trick still
    # applies whenever anything is filtered, for the same reason.
    explicit = sort if sort in SORTS else None
    order_expr = None
    if explicit:
        order_expr = SORTS[explicit]
        order = "ORDER BY " + (_no_index(order_expr) if where else order_expr)
    elif match and sort != "closing_desc":
        order = "ORDER BY rank"
    elif where:
        order_expr = SORTS[DEFAULT_SORT]
        order = "ORDER BY " + _no_index(order_expr)
    else:
        order_expr = SORTS[DEFAULT_SORT]
        order = "ORDER BY " + order_expr

    # A bare keyword search — no other filter — is the common case, and it is the
    # one FTS5 can rank and paginate entirely by itself. See _TENDER_HITS: doing
    # it that way keeps snippet() off every match. It only works when nothing
    # outside the FTS index has to be consulted before the LIMIT, so anything
    # touching `tenders` falls through to the general query below. Applying the
    # same shape to the filtered path measured *slower* (39 ms -> 63 ms at 10x):
    # SQLite re-runs the match to attach snippets instead of seeking by rowid.
    if match and len(where) == 1 and not explicit:
        total = conn.execute(
            "SELECT count(*) FROM tenders_fts WHERE tenders_fts MATCH ?", (match,)
        ).fetchone()[0]
        rows = conn.execute(
            f"""
            WITH hits AS MATERIALIZED ({_TENDER_HITS})
            SELECT {_TENDER_COLUMNS}, h.snip AS snip, h.rank AS rank
            FROM hits h JOIN tenders t ON t.tender_id = h.tender_id
            ORDER BY h.rank
            """,
            (match, limit, offset),
        ).fetchall()
        return [dict(r) for r in rows], total

    total = conn.execute(
        f"SELECT count(*) FROM tenders t {joins} WHERE {clause}", params
    ).fetchone()[0]
    # The `+` above is right for a narrow filter and wrong for a broad one:
    # sorting the filtered set costs what the filter kept, and "Works" keeps
    # 604,900 of 736,303 tenders (1.6 s a page, measured 2026-10-16). With the
    # count in hand the choice is cheap: a filter keeping at least 1% of the
    # archive lets the ordering index find a page in a short walk, so it uses
    # it. Same rows, same order; only the plan changes.
    from_t = "tenders t"
    if where and order_expr and not match and total >= _broad_filter_rows(conn):
        order = "ORDER BY " + order_expr
        # Left to itself the planner still takes the filter's index and sorts
        # every match; for the two orders that have an index, name it.
        idx = _ORDER_INDEX.get(order_expr)
        if idx and not joins:
            from_t = f"tenders AS t INDEXED BY {idx}"
    rows = conn.execute(
        f"""
        SELECT t.tender_id, t.title, t.short_name, t.organisation_chain, t.location,
               t.tender_value_raw, t.tender_type, t.closing_date, t.published_date,
               t.status, t.source, t.cancelled_at, t.awarded_at,
               t.awarded_to, t.award_value_num, t.work_description,
               t.product_category, t.tender_category, {select_snip}
        FROM {from_t} {joins}
        WHERE {clause}
        {order}
        LIMIT ? OFFSET ?
        """,
        params + [limit, offset],
    ).fetchall()
    return [dict(r) for r in rows], total


def search_documents(conn, match: str, limit: int, offset: int,
                     terms: Sequence[Term] = ()) -> tuple[list[dict], int]:
    """One page of document hits, each with an excerpt showing why it matched.

    The excerpt is built in Python (see excerpt.py) rather than by
    ``snippet()``, which was 3,778 ms of the 3,859 ms this function used to
    take. Matching, ranking and paging are untouched — same rows, same order,
    same total; only the text of ``snip`` changes.
    """
    total = conn.execute(
        "SELECT count(*) FROM docs_fts WHERE docs_fts MATCH ?", (match,)
    ).fetchone()[0]
    # Same rank-then-join shape as search_tenders: FTS5 can only consume the
    # ORDER BY when it ranks and paginates against the index alone.
    rows = conn.execute(
        """
        WITH hits AS MATERIALIZED (
            SELECT document_id, rank AS rank
            FROM docs_fts WHERE docs_fts MATCH ? ORDER BY rank LIMIT ? OFFSET ?
        )
        SELECT d.id AS document_id, d.tender_id, d.filename, d.section, d.status,
               t.title, t.organisation_chain, h.rank AS rank
        FROM hits h
        JOIN documents d ON d.id = h.document_id
        JOIN tenders t ON t.tender_id = d.tender_id
        ORDER BY h.rank
        """,
        (match, limit, offset),
    ).fetchall()
    docs = [dict(r) for r in rows]
    _attach_excerpts(conn, docs, terms)
    return docs, total


def _attach_excerpts(conn, docs: list[dict], terms: Sequence[Term]) -> None:
    """Fill in ``snip`` and ``snip_kind`` for one page of document hits.

    ``snip_kind`` is what keeps this honest. A result whose terms are nowhere in
    its text still has to say why it is here — it matched on the filename, which
    is the other indexed column — and a result we cannot explain at all has to
    admit that the text below is only the start of the document. ``snippet()``
    returned the opening of the document in both cases with nothing to
    distinguish it from a real hit, so a search that found nothing deep inside a
    scan looked exactly like one that did.
    """
    if not docs:
        return
    scans = compile_terms(terms)

    def describe(doc: dict, text: str) -> None:
        snip, kind = excerpt(text, scans), "text"
        if snip is None:
            if matches(doc.get("filename") or "", scans):
                snip, kind = None, "filename"
            else:
                snip, kind = opening(text), "opening"
        doc["snip"], doc["snip_kind"] = snip, kind

    by_id = {d["document_id"]: d for d in docs}
    # Extraction runs continuously against this database, so a row can be
    # rewritten between the match and the fetch. Defaulting every hit to
    # "no text" first means a document that disappears mid-request is described
    # by its filename rather than left with no explanation at all.
    for doc in docs:
        describe(doc, "")
    ids = list(by_id)
    # Streamed rather than collected into a dict: one page of results for a
    # common word is 9 MB of OCR, and holding all 25 texts at once for the sake
    # of 25 short excerpts was the peak this request was measured at — it cost
    # 17 ms of p95 on the rare-term shape.
    rows = conn.execute(
        f"SELECT document_id, text FROM doc_text "
        f"WHERE document_id IN ({','.join('?' * len(ids))})", ids)
    for doc_id, text in rows:
        describe(by_id[doc_id], text or "")
