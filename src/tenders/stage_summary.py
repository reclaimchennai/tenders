"""The tender's full lifecycle record: who bid, who judged, who won.

This is the surface the archive was missing, and it is the one that answers the
questions people actually ask. The tender detail page says what was advertised;
the AOC document says who eventually got it. Everything in between — how many
firms bid, what each quoted, who was rejected and on whose authority, which
committee sat, and the exact minute each verdict was entered — lives only on
the portal's "Tender Summary Reports" page, and only for as long as the portal
chooses to serve it.

Two public claims that circulated in August 2026 rested entirely on screenshots
of this page. Neither could be checked against this archive, because the
archive did not hold it.

**Reaching it costs two requests and no captcha.** The page hangs off
``WebTenderStatusLists`` behind a session-bound ``$DirectLink``, which looks
like it would need the captcha-gated status search to get to. It does not: the
``sp`` token in that link is the same opaque *tender* key already stored in
``tenders.sp_token`` for 134,694 of 142,531 rows (95%). So the chain is

    {host}/nicgep/app?component=view&page=WebTenderStatusLists&sp={sp_token}
        -> Tender Status  (stage list)
        -> follow $DirectLink_0
        -> Tender Summary Reports  (everything below)

Both hops must happen inside one session: the second link carries ``session=T``
and is minted per session, as are the stage documents' download links.

Seven sections, each introduced by a ``td.section_head``:

    Bids List                            who bid, when, accepted or rejected,
                                         the department's own one-line reason,
                                         and when that verdict was recorded
    Bid Opening Summary                  opening minutes, and who filed them
    Technical Evaluation Summary Details committee chair and members by name
    Financial Evaluation Bid List        every bid's value and rank (L1, L2 …)
    Finance Evaluation Summary Details   committee chair and members by name
    AOC                                  contract date, value, work period
    Awarded Bids List                    the winner and the amount awarded

Parsing is driven by those captions rather than by table position, because the
sections a tender has depend on how far it has progressed — a tender still in
technical evaluation has no AOC block at all, and one opened and cancelled has
neither evaluation block.
"""

from __future__ import annotations

import io
import logging
import re
import urllib.parse
from typing import Iterable

from bs4 import BeautifulSoup

log = logging.getLogger("stage_summary")

# The captions, in the order the portal emits them. Keys are what we store.
SECTIONS: dict[str, str] = {
    "Bids List": "bids",
    "Bid Opening Summary": "bid_opening",
    "Technical Evaluation Summary Details": "technical_evaluation",
    "Financial Evaluation Bid List": "financial_evaluation",
    "Finance Evaluation Summary Details": "finance_evaluation",
    "AOC": "aoc",
    "Awarded Bids List": "awarded",
}

_WS = re.compile(r"\s+")
# Sizes are appended to a document name as "name.pdf ( 457.00 KB )".
_DOC_SIZE = re.compile(r"^(?P<name>.+?)\s*\(\s*(?P<size>[\d.,]+)\s*KB\s*\)\s*$", re.I)


def _clean(text: str) -> str:
    """Collapse whitespace, including the non-breaking spaces the portal uses
    between a currency and its amount."""
    return _WS.sub(" ", (text or "").replace("\xa0", " ")).strip()


def _cells(row) -> list[str]:
    return [_clean(td.get_text(" ", strip=True)) for td in row.find_all(["td", "th"])]


def split_document(value: str) -> tuple[str | None, float | None]:
    """"aoc.pdf ( 457.00 KB )" -> ("aoc.pdf", 457.0). Size is often absent."""
    value = _clean(value)
    if not value:
        return None, None
    m = _DOC_SIZE.match(value)
    if not m:
        return value, None
    try:
        size = float(m.group("size").replace(",", ""))
    except ValueError:
        size = None
    return m.group("name").strip(), size


def _section_tables(soup) -> dict[str, object]:
    """Map each section key to the table that introduces it."""
    found: dict[str, object] = {}
    for td in soup.find_all("td", class_="section_head"):
        key = SECTIONS.get(_clean(td.get_text(" ", strip=True)))
        if key and key not in found:
            table = td.find_parent("table")
            if table is not None:
                found[key] = table
    return found


def _pairs(table) -> dict[str, str]:
    """Caption/value pairs from a section table.

    The portal marks them ``td.td_caption`` / ``td.td_field``, but not
    consistently across sections, so a row of exactly two non-empty cells whose
    first ends in ':' is accepted too.
    """
    out: dict[str, str] = {}
    for tr in table.find_all("tr"):
        tds = tr.find_all("td")
        caps = [td for td in tds if "td_caption" in (td.get("class") or [])]
        vals = [td for td in tds if "td_field" in (td.get("class") or [])]
        if len(caps) == 1 and len(vals) == 1:
            key = _clean(caps[0].get_text(" ", strip=True)).rstrip(":").strip()
            if key:
                out.setdefault(key, _clean(vals[0].get_text(" ", strip=True)))
            continue
        cells = [c for c in _cells(tr) if c]
        if len(cells) == 2 and cells[0].endswith(":"):
            key = cells[0].rstrip(":").strip()
            if key:
                out.setdefault(key, cells[1])
    return out


def _rows_under(table, header_startswith: str) -> list[list[str]]:
    """Data rows of the list table whose header row starts with the given cell."""
    header_seen = False
    out: list[list[str]] = []
    for tr in table.find_all("tr"):
        cells = _cells(tr)
        if not header_seen:
            if cells and cells[0] == header_startswith:
                header_seen = True
            continue
        # A serial number in the first cell marks a data row; anything else
        # means the list has ended and the next section has begun.
        if cells and cells[0].isdigit():
            out.append(cells)
        elif out:
            break
    return out


def parse_summary(html: str) -> dict:
    """Everything the Tender Summary Reports page states, as plain data.

    Sections absent from the page are absent here — a tender still in
    evaluation genuinely has no AOC, and inventing an empty one would let a
    template imply a contract that does not exist.
    """
    soup = BeautifulSoup(html, "html.parser")
    tables = _section_tables(soup)
    out: dict = {"tender_id": None, "reference_number": None,
                 "organisation_chain": None, "title": None,
                 "bids": [], "financial_evaluation": [], "awarded": [],
                 "stages": {}, "documents": []}

    # Header block: "Tender ID :", "Tender Ref No :", "Tender Title :".
    header = {}
    for tr in soup.find_all("tr"):
        cells = [c for c in _cells(tr) if c]
        if len(cells) == 2 and cells[0].endswith(":"):
            header.setdefault(cells[0].rstrip(":").strip(), cells[1])
    out["tender_id"] = header.get("Tender ID")
    out["reference_number"] = header.get("Tender Ref No")
    out["organisation_chain"] = header.get("Organisation Chain")
    out["title"] = header.get("Tender Title")

    if "bids" in tables:
        for c in _rows_under(tables["bids"], "S.No"):
            if len(c) < 7:
                continue
            out["bids"].append({
                "bid_number": c[1] or None, "bidder": c[2] or None,
                "submitted_at": c[3] or None, "status": c[4] or None,
                "remarks": c[5] or None, "status_updated_at": c[6] or None})
    if "financial_evaluation" in tables:
        for c in _rows_under(tables["financial_evaluation"], "S.No"):
            if len(c) < 5:
                continue
            out["financial_evaluation"].append({
                "bid_number": c[1] or None, "bidder": c[2] or None,
                "value": c[3] or None, "rank": c[4] or None})
    if "awarded" in tables:
        for c in _rows_under(tables["awarded"], "S.No"):
            if len(c) < 5:
                continue
            out["awarded"].append({
                "bid_number": c[1] or None, "bidder": c[2] or None,
                "currency": c[3] or None, "awarded_value": c[4] or None})

    for key in ("bid_opening", "technical_evaluation", "finance_evaluation", "aoc"):
        if key in tables:
            fields = _pairs(tables[key])
            if fields:
                out["stages"][key] = fields

    out["documents"] = list(_documents(soup))
    return out


def _documents(soup) -> Iterable[dict]:
    """Stage documents linked from the page: opening minutes, evaluation
    summaries, the AOC itself and the BOQ comparative chart.

    These are the papers that record *why* a bid was rejected, and they are not
    reachable from the tender's own document list — the only route to them is
    this page, inside the session that produced it.
    """
    seen: set[str] = set()
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if "FrontEndViewBidSummaryDetailsPrint" not in href and "Download" not in href:
            continue
        label = _clean(a.get_text(" ", strip=True))
        if not label:
            continue
        name, _size = split_document(label)
        # Each bid row links to the bid too, under a link text that is just the
        # bid number. Those are not documents, and treating them as documents
        # queued two dead downloads per tender.
        if not name or name in seen or not _looks_like_document(name):
            continue
        seen.add(name)
        yield {"name": name, "href": href, "label": label}


# Named links the portal uses for things that are documents but carry no
# filename in the link text.
_NAMED_DOCS = {"boq comparative chart"}


def _looks_like_document(name: str) -> bool:
    if name.lower() in _NAMED_DOCS:
        return True
    return bool(re.search(r"\.[A-Za-z0-9]{2,5}$", name))


def status_url(host: str, sp_token: str, app: str = "/nicgep/app") -> str:
    """The Tender Status page for a tender, from the token we already store."""
    return (f"{host}{app}?component=view&page=WebTenderStatusLists"
            f"&service=direct&session=T&sp={urllib.parse.quote(sp_token, safe='')}")


def summary_link(html: str) -> str | None:
    """The all-stage-summary link on a Tender Status page, if it has one.

    Absent for a tender that has not been opened yet, which is not an error —
    there is simply no summary to show.
    """
    soup = BeautifulSoup(html, "html.parser")
    for a in soup.find_all("a", href=True):
        if "DirectLink_0" in a["href"] and "WebTenderStatus" in a["href"]:
            return a["href"]
    return None


# ---------------------------------------------------------------------------
# Fetching and storing
# ---------------------------------------------------------------------------

# The portal writes these with the tender's own numbers, so a stage document is
# recognisable without guessing from the link.
STAGE_SECTION = "Stage summary"


def fetch_summary(client, cfg, sp_token: str) -> tuple[str | None, str | None]:
    """Return ``(summary_html, status_html)`` for one tender.

    Two hops, both inside the caller's session because the second link is
    minted per session. Returns ``(None, status_html)`` when the tender has no
    summary yet — a tender that has not been opened has no stages to report,
    which is an answer, not a failure.
    """
    resp = client.get(status_url(cfg.host, sp_token, cfg.app_path))
    if resp.status_code != 200:
        # An error page is not "no summary yet"; the caller records a failure
        # and the tender stays due.
        raise RuntimeError(f"status page HTTP {resp.status_code}")
    status_html = resp.text
    # During an outage the portal redirects every page to a 200 "Portal
    # Maintenance" announcement. That has no summary link either, and taking
    # it as "no summary yet" stamped 14,507 tenders as read on 2026-12-02.
    # On 2026-12-06 the portal's new UI answered with a 200 "session has
    # expired" page, which passed a check for the app frame and stamped
    # 118,964 more. So the test is positive: a genuine status page shows the
    # tender in its status table, and anything else is a failure, never "no
    # summary yet". (A page that only links to the status page is not one.)
    if 'id="tabList"' not in status_html or "Portal Maintenance" in status_html:
        raise RuntimeError(f"not a status page (maintenance or expired session?) at {resp.url}")
    href = summary_link(status_html)
    if not href:
        return None, status_html
    url = href if href.startswith("http") else cfg.host + href
    resp = client.get(url)
    if resp.status_code != 200:
        raise RuntimeError(f"summary page HTTP {resp.status_code}")
    return resp.text, status_html


def _num(raw: str | None) -> float | None:
    """Portal money to a float. Returns None rather than 0 for an unparseable
    value: a contract recorded as zero rupees is a claim, and a blank is not."""
    if not raw:
        return None
    cleaned = re.sub(r"[^\d.]", "", raw.replace(",", ""))
    if not cleaned or cleaned.count(".") > 1:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def merge_bids(summary: dict) -> list[dict]:
    """One row per bid number, merging the page's three separate bid lists.

    A bid can appear in any subset of them: rejected at the technical stage it
    is in the Bids List only; the winner is in all three.
    """
    rows: dict[str, dict] = {}

    def slot(bid_number: str | None, bidder: str | None) -> dict | None:
        if not bid_number:
            return None
        row = rows.setdefault(bid_number, {"bid_number": bid_number})
        if bidder and not row.get("bidder"):
            row["bidder"] = bidder
        return row

    for b in summary.get("bids") or []:
        row = slot(b.get("bid_number"), b.get("bidder"))
        if row is None:
            continue
        row.update({"submitted_at": b.get("submitted_at"),
                    "status": b.get("status"), "remarks": b.get("remarks"),
                    "status_updated_at": b.get("status_updated_at")})
    for f in summary.get("financial_evaluation") or []:
        row = slot(f.get("bid_number"), f.get("bidder"))
        if row is None:
            continue
        row["value_raw"] = f.get("value")
        row["value_num"] = _num(f.get("value"))
        row["rank"] = f.get("rank")
    for a in summary.get("awarded") or []:
        row = slot(a.get("bid_number"), a.get("bidder"))
        if row is None:
            continue
        row["awarded_value_raw"] = a.get("awarded_value")
        row["awarded_value_num"] = _num(a.get("awarded_value"))
        row["currency"] = a.get("currency")
    return list(rows.values())


def store_summary(conn, tender_id: str, summary: dict, *, now: str) -> int:
    """Persist the summary and its bids. Returns the number of bids stored.

    Bid rows are upserted, never deleted and re-inserted: ``first_seen_at`` is
    when this archive first saw the bid, and rewriting the row would lose it.
    A status that changes between reads — Rejected-Technical becoming
    Accepted-AOC — updates in place, which is exactly the movement worth
    watching.
    """
    import json

    conn.execute(
        "UPDATE tenders SET stage_summary_json=?, stage_summary_at=?,"
        " stage_probed_at=? WHERE tender_id=?",
        (json.dumps(summary, ensure_ascii=False), now, now, tender_id))
    n = 0
    for row in merge_bids(summary):
        conn.execute(
            """
            INSERT INTO tender_bids (tender_id, bid_number, bidder, submitted_at,
                status, remarks, status_updated_at, value_num, value_raw, rank,
                awarded_value_num, awarded_value_raw, currency,
                first_seen_at, last_updated_at)
            VALUES (:tid, :bid, :bidder, :submitted, :status, :remarks, :supd,
                    :vnum, :vraw, :rank, :anum, :araw, :cur, :now, :now)
            ON CONFLICT(tender_id, bid_number) DO UPDATE SET
                bidder            = COALESCE(excluded.bidder, tender_bids.bidder),
                submitted_at      = COALESCE(excluded.submitted_at, tender_bids.submitted_at),
                status            = COALESCE(excluded.status, tender_bids.status),
                remarks           = COALESCE(excluded.remarks, tender_bids.remarks),
                status_updated_at = COALESCE(excluded.status_updated_at, tender_bids.status_updated_at),
                value_num         = COALESCE(excluded.value_num, tender_bids.value_num),
                value_raw         = COALESCE(excluded.value_raw, tender_bids.value_raw),
                rank              = COALESCE(excluded.rank, tender_bids.rank),
                awarded_value_num = COALESCE(excluded.awarded_value_num, tender_bids.awarded_value_num),
                awarded_value_raw = COALESCE(excluded.awarded_value_raw, tender_bids.awarded_value_raw),
                currency          = COALESCE(excluded.currency, tender_bids.currency),
                last_updated_at   = excluded.last_updated_at
            """,
            {"tid": tender_id, "bid": row["bid_number"], "bidder": row.get("bidder"),
             "submitted": row.get("submitted_at"), "status": row.get("status"),
             "remarks": row.get("remarks"), "supd": row.get("status_updated_at"),
             "vnum": row.get("value_num"), "vraw": row.get("value_raw"),
             "rank": row.get("rank"), "anum": row.get("awarded_value_num"),
             "araw": row.get("awarded_value_raw"), "cur": row.get("currency"),
             "now": now})
        n += 1
    return n


# A read that failed (network, portal error) is not a read: stage_probed_at
# used to be stamped on errors too, so a tender that failed counted as checked
# for its whole interval. A failure is noted here instead and the tender is
# left due, held back only for ERROR_BACKOFF_H so that one that always fails
# cannot take the head of every pass.
#
# A tender the portal's search cannot find (only possible for one known by an
# old sp token: the 2026-12-06 rebuild's ids cannot be derived from those) is
# held back NOT_FOUND_BACKOFF_DAYS. It is not stamped as read with no summary:
# the status search was seen omitting an open tender, so a miss says nothing
# certain about the tender. Every queue honours the backoff; the never-read
# queue did not, and a failing tender sat at its head on every pass.
ERROR_BACKOFF_H = 6
NOT_FOUND_BACKOFF_DAYS = 7
NOT_FOUND_ERROR = "not found by the portal's tender search"
_ERRORS_SCHEMA = """
    CREATE TABLE IF NOT EXISTS stage_errors (
        tender_id TEXT PRIMARY KEY,
        failed_at TEXT NOT NULL,
        attempts INTEGER NOT NULL DEFAULT 1,
        error TEXT
    )
"""

_NOT_BACKING_OFF = f"""
      AND tender_id NOT IN (SELECT tender_id FROM stage_errors
                            WHERE datetime(failed_at) > CASE WHEN error = '{NOT_FOUND_ERROR.replace("'", "''")}'
                                THEN datetime('now', '-{NOT_FOUND_BACKOFF_DAYS} days')
                                ELSE datetime('now', '-{ERROR_BACKOFF_H} hours') END)
"""

# Already-awarded tenders first, then the rest by how recently they closed.
#
# This is not the award sweep's ordering, and the difference is measured. That
# sweep asks a question whose answer never changes, so recency is all that
# matters. This one asks for a record that only *fills in* as a tender
# progresses: a tender that closed this morning has no bids opened, no
# committee, no award, and probing it returns an empty page that has to be
# probed again later anyway. Measured on the first run: 17 tenders probed
# newest-closing-first yielded 2 lifecycle records.
#
# An awarded tender, by contrast, has the complete and final record — every
# bid, both evaluation committees, the contract — and there are 78,964 of them
# waiting. Highest information per request, and they are also what people come
# here to research: who got the contract, and who lost.
_QUEUE_SQL = f"""
    SELECT tender_id, COALESCE(work_item_id, sp_token) AS sp_token FROM tenders
    WHERE stage_probed_at IS NULL
      AND sp_token IS NOT NULL
      AND (closing_date IS NULL
           OR datetime(closing_date) < datetime('now', '+5 hours', '+30 minutes'))
      {_NOT_BACKING_OFF}
    ORDER BY (awarded_at IS NULL),
             (closing_date IS NULL), closing_date DESC, tender_id
    LIMIT ?
"""

# Re-read a tender whose summary we already hold when it is this stale. Stages
# move: a bid sitting at Rejected-Technical today can be the accepted bid three
# months later, and the archive is only useful if it notices.
RESTALE_DAYS = 30

_RESWEEP_SQL = f"""
    SELECT tender_id, COALESCE(work_item_id, sp_token) AS sp_token FROM tenders
    WHERE sp_token IS NOT NULL
      AND stage_probed_at IS NOT NULL
      AND awarded_at IS NULL
      AND cancelled_at IS NULL
      AND datetime(stage_probed_at) < datetime('now', '-{RESTALE_DAYS} days')
      AND closing_date IS NOT NULL
      AND datetime(closing_date) < datetime('now', '+5 hours', '+30 minutes')
      {_NOT_BACKING_OFF}
    ORDER BY stage_probed_at ASC
    LIMIT ?
"""


# A tender whose bids were opened after we last read its summary. The summary
# fills in at opening (bids, ranks, the committee), so this is the read that
# matters most, and the never-probed queue alone could not reach it: a tender
# probed once was never probed again by the always-running service, which did
# not use the resweep. On 2026-10-08 7,792 tenders opened in the previous 60
# days had no read since opening, among them 2026_MTC_668581_1, probed on
# 21 September before thirteen deadline extensions moved its opening to
# 7 October. Times are IST on the portal and UTC here, hence the offsets.
_OPENED_SQL = f"""
    SELECT tender_id, COALESCE(work_item_id, sp_token) AS sp_token FROM tenders INDEXED BY idx_tenders_stage_inflight
    WHERE sp_token IS NOT NULL AND awarded_at IS NULL AND cancelled_at IS NULL
      AND opening_date IS NOT NULL
      AND datetime(opening_date) < datetime('now', '+5 hours', '+30 minutes')
      AND stage_probed_at IS NOT NULL
      AND datetime(stage_probed_at) < datetime(opening_date, '-5 hours', '-30 minutes')
      {_NOT_BACKING_OFF}
    ORDER BY opening_date DESC
    LIMIT ?
"""

# Both queries name their index (db.py): without statistics the planner picks
# idx_tenders_awarded and then visits half a million table rows at random.

# Every tender that is not final is re-read on a schedule set by how long ago
# its bids were opened, until it is awarded or cancelled. Evaluation and award
# move fastest in the first weeks; a tender open for years with no award still
# changes (a late AOC, a retender), only rarely. "Due" is the time since the
# last read over the tier's interval, and the queue takes the most overdue
# first, so a backlog is worked off oldest-relative-to-its-tier first and a
# tender that opened yesterday is never stuck behind half a million old ones.
#
# Load at these intervals, measured 2026-11-13 on 476,631 non-final tenders:
# 11,403 opened <30 d (22.8k reads/day), 31,592 30-180 d (15.8k), 27,986
# 180-365 d (4.0k), 60,193 1-2 y (4.3k), 345,457 older (11.5k): ~58k a day,
# inside what the sweep manages once it stops re-downloading what it has.
STAGE_TIERS = (          # (opened within N days, re-read every D days)
    (30, 0.5),
    (180, 2),
    (365, 7),
    (730, 14),
    (None, 30),
)
# The old names, kept for anything that reads them.
RECENT_OPENING_DAYS = 30
RECENT_RESTALE_DAYS = 0.5


def _tier_case() -> str:
    parts = []
    for within, every in STAGE_TIERS:
        if within is None:
            parts.append(f"ELSE {every} END")
        else:
            parts.append(f"WHEN opening_date >= date('now', '-{within} days') THEN {every}")
    return "CASE " + " ".join(parts)


_INFLIGHT_SQL = f"""
    SELECT tender_id, COALESCE(work_item_id, sp_token) AS sp_token,
           (julianday('now') - julianday(stage_probed_at)) / ({_tier_case()}) AS overdue
    FROM tenders INDEXED BY idx_tenders_stage_inflight
    WHERE sp_token IS NOT NULL AND awarded_at IS NULL AND cancelled_at IS NULL
      AND stage_probed_at IS NOT NULL AND opening_date IS NOT NULL
      AND datetime(opening_date) < datetime('now', '+5 hours', '+30 minutes')
      AND overdue >= 1
      {_NOT_BACKING_OFF}
    ORDER BY overdue DESC
    LIMIT ?
"""

# Final, but not yet read since it became final: one more read takes the
# complete record (every bid's last status, the AOC on the summary page).
# Bounded to awards of the last year: all 370 waiting on 2026-11-13 were
# from the last three months, and the unbounded scan took 19 s against 1 s.
_CONFIRM_SQL = f"""
    SELECT tender_id, COALESCE(work_item_id, sp_token) AS sp_token FROM tenders INDEXED BY idx_tenders_awarded
    WHERE awarded_at >= date('now', '-365 days') AND sp_token IS NOT NULL
      AND stage_probed_at IS NOT NULL
      AND datetime(stage_probed_at) < datetime(awarded_at)
      {_NOT_BACKING_OFF}
    ORDER BY awarded_at DESC
    LIMIT ?
"""


def ensure_tables(conn) -> None:
    conn.execute(_ERRORS_SCHEMA)
    conn.commit()


def stage_queue(conn, limit: int) -> list[tuple[str, str]]:
    """What the sweep reads next, most informative first: tenders opened since
    their last read, then never-read ones, then final ones not read since,
    then the most overdue of the rest."""
    ensure_tables(conn)
    out, seen = [], set()
    for sql in (_OPENED_SQL, _QUEUE_SQL, _CONFIRM_SQL, _INFLIGHT_SQL):
        if len(out) >= limit:
            break
        for r in conn.execute(sql, (limit - len(out),)).fetchall():
            if r["tender_id"] not in seen:
                seen.add(r["tender_id"])
                out.append((r["tender_id"], r["sp_token"]))
    return out


def stage_backlog(conn) -> dict:
    """How far behind the schedule the sweep is: overdue counts per tier."""
    ensure_tables(conn)
    rows = conn.execute(f"""
        SELECT ({_tier_case()}) AS every,
               count(*) AS total,
               sum((julianday('now') - julianday(stage_probed_at)) / ({_tier_case()}) >= 1) AS due,
               sum((julianday('now') - julianday(stage_probed_at)) / ({_tier_case()}) >= 2) AS late
        FROM tenders INDEXED BY idx_tenders_stage_inflight
        WHERE sp_token IS NOT NULL AND awarded_at IS NULL AND cancelled_at IS NULL
          AND stage_probed_at IS NOT NULL AND opening_date IS NOT NULL
          AND datetime(opening_date) < datetime('now', '+5 hours', '+30 minutes')
        GROUP BY every ORDER BY every""").fetchall()
    return {"tiers": [dict(r) for r in rows],
            "never_read": conn.execute(
                "SELECT count(*) FROM tenders WHERE stage_probed_at IS NULL AND sp_token IS NOT NULL"
                " AND closing_date IS NOT NULL"
                " AND datetime(closing_date) < datetime('now', '+5 hours', '+30 minutes')").fetchone()[0],
            "erroring": conn.execute("SELECT count(*) FROM stage_errors").fetchone()[0]}


def _download_stage_documents(conn, cfg, client, tender_id: str,
                              summary: dict, progress) -> int:
    """Capture the papers the summary links to, in the caller's session.

    These are the opening minutes and the technical and financial evaluation
    summaries — the documents that state *why* each bid was accepted or
    rejected. They are reachable from nowhere else: the tender's own document
    list does not carry them, and their links are minted per session, so they
    have to be fetched now or not at all.
    """
    from .download_docs import safe_filename, store_document

    dest = cfg.docs_dir / tender_id / "stages"
    added = 0
    for doc in summary.get("documents") or []:
        href = doc["href"]
        url = href if href.startswith("http") else cfg.host + href
        try:
            resp = client.get(url)
            content = resp.content
        except Exception as exc:  # noqa: BLE001 - one document must not lose the rest
            log.warning("stage doc %s for %s failed: %s", doc["name"], tender_id, exc)
            continue
        if not content or len(content) < 64:
            continue
        name = safe_filename(doc["name"])
        if "." not in name:
            name += _extension_for(content)
        # Match on filename alone first. The AOC document is published on both
        # this page and under ResultOfTenders, so keying on (filename, section)
        # listed the same paper twice on the tender page — once as an award
        # document and once as a stage document.
        row = conn.execute(
            "SELECT id FROM documents WHERE tender_id=? AND filename=?"
            " ORDER BY (section=?) DESC LIMIT 1",
            (tender_id, doc["name"], STAGE_SECTION)).fetchone()
        if row is None:
            conn.execute(
                "INSERT OR IGNORE INTO documents (tender_id, filename, section,"
                " status, source, first_seen_at) VALUES (?, ?, ?, 'pending',"
                " 'scraped', datetime('now'))",
                (tender_id, doc["name"], STAGE_SECTION))
            row = conn.execute(
                "SELECT id FROM documents WHERE tender_id=? AND filename=? AND section=?",
                (tender_id, doc["name"], STAGE_SECTION)).fetchone()
            if row is None:
                continue
        dest.mkdir(parents=True, exist_ok=True)
        target = dest / name
        store_document(conn, cfg, row["id"], target, content,
                       resp.headers.get("Content-Type"))
        added += 1
        progress(f"    ↳ stage doc {doc['name']} ({len(content)//1024} KB)")
        # The comparative chart carries the ranking before the page itself
        # does, so read it the moment it lands rather than waiting for the
        # portal to publish a Financial Evaluation section.
        if _extension_for(content) in (".xlsx", ".xls"):
            try:
                # From the bytes, not the path: an existing document row keeps
                # its original stored_path, so the file on disk may still carry
                # whatever extension an earlier capture gave it.
                chart = parse_comparative_chart(io.BytesIO(content))
            except Exception as exc:  # noqa: BLE001 - a chart we cannot read
                log.warning("comparative chart %s unreadable: %s", target.name, exc)
                chart = []
            if chart:
                from .util import now_iso

                n = apply_chart(conn, tender_id, chart, now=now_iso())
                progress(f"    ↳ ranked {n} bid(s) from the comparative chart")
    return added


# Some stage links carry no filename at all — "BOQ Comparative Chart" is a
# label, not a file — and the portal serves them as text/plain regardless of
# what they are. Guessing .pdf put an Excel workbook on disk named .pdf, which
# the viewer then refused to preview because it keys off the extension. The
# bytes decide.
_MAGIC = (
    (b"PK\x03\x04", ".xlsx", "application/vnd.openxmlformats-officedocument"
                              ".spreadsheetml.sheet"),
    (b"%PDF", ".pdf", "application/pdf"),
    (b"\xd0\xcf\x11\xe0", ".xls", "application/vnd.ms-excel"),
    (b"Rar!\x1a\x07", ".rar", "application/vnd.rar"),
    (b"\x1f\x8b", ".gz", "application/gzip"),
)


def _extension_for(content: bytes) -> str:
    """Extension implied by the file's own magic bytes, defaulting to .pdf."""
    for magic, ext, _ctype in _MAGIC:
        if content.startswith(magic):
            return ext
    return ".pdf"


def content_type_for(content: bytes, declared: str | None = None) -> str | None:
    """What the file actually is, in preference to what the portal called it.

    The portal serves every stage document as ``text/plain;charset=ISO-8859-1``
    whatever it holds. Stored verbatim, that made the browser render 7 KB of
    binary spreadsheet inline instead of saving it — which is what "download
    does nothing" looked like from the outside. The bytes are the authority;
    the declared type is kept only when they say nothing.
    """
    for magic, _ext, ctype in _MAGIC:
        if content.startswith(magic):
            return ctype
    return declared


def run_stage_sweep(db_path=None, *, limit: int = 50, tender_id: str | None = None,
                    resweep: bool = False, documents: bool = True,
                    progress=None) -> dict:
    """Read the Tender Summary Reports page for un-probed tenders.

    Resumable and idempotent: ``stage_probed_at`` is stamped whether or not a
    summary came back, so a tender is never re-probed by accident and an
    interrupted sweep resumes where it stopped — the same discipline
    enrich_awards uses.
    """
    from .config import load_config
    from .db import init_db
    from .http_client import HttpClient, RequestCapExceeded
    from .index_fts import begin_immediate, commit, open_writer
    from .site_guard import (BACKFILL_MIN_FREE_MB, disk_ok,
                             extraction_keeping_up)
    from .util import now_iso

    _p = progress or (lambda m: log.info("%s", m))
    cfg = load_config()
    db_path = db_path or cfg.db_path
    init_db(db_path)
    conn = open_writer(db_path)
    client = HttpClient(cfg, backfill=True)
    stats = {"probed": 0, "summaries": 0, "bids": 0, "documents": 0,
             "no_summary": 0, "errors": 0}
    try:
        if tender_id:
            rows = conn.execute(
                "SELECT tender_id, COALESCE(work_item_id, sp_token) AS sp_token FROM tenders WHERE tender_id=?"
                " AND sp_token IS NOT NULL", (tender_id,)).fetchall()
        else:
            rows = conn.execute(_RESWEEP_SQL if resweep else _QUEUE_SQL,
                                (limit,)).fetchall()
        _p(f"stage sweep: {len(rows)} tender(s)")
        from .gepnic import is_tntenders
        if is_tntenders(cfg):
            # The JSON service's chain (summary and its documents) is one
            # call; store it through the same writer the parallel sweep uses.
            for row in rows:
                res = _fetch_one(client, cfg, row["tender_id"], row["sp_token"],
                                 documents=True)
                counts = _store_result(conn, cfg, res, now=now_iso(), progress=_p)
                stats["probed"] += 1
                if res.get("error"):
                    stats["errors"] += 1
                elif res.get("summary") is None:
                    stats["no_summary"] += 1
                else:
                    stats["summaries"] += 1
                stats["bids"] += counts["bids"]
                stats["documents"] += counts["documents"]
            return stats
        for row in rows:
            tid = row["tender_id"]
            try:
                html, _status = fetch_summary(client, cfg, row["sp_token"])
            except RequestCapExceeded:
                _p("  request cap reached; stopping sweep")
                break
            except Exception as exc:  # noqa: BLE001
                log.warning("stage summary failed for %s: %s", tid, exc)
                stats["errors"] += 1
                # A failure is not a read: noted, and the tender stays due.
                _store_result(conn, cfg, {"tender_id": tid, "error": str(exc)[:200]},
                              now=now_iso(), progress=_p)
                continue
            if not extraction_keeping_up(db_path, progress=_p):
                stats["aborted"] = True
                break
            if not disk_ok(min_free_mb=BACKFILL_MIN_FREE_MB):
                _p("  disk below the safety floor; stopping this run cleanly"
                   " (documents already stored are safe; resume when space frees up)")
                stats["aborted"] = True
                break
            stats["probed"] += 1
            now = now_iso()
            if html is None:
                stats["no_summary"] += 1
                begin_immediate(conn)
                conn.execute("UPDATE tenders SET stage_probed_at=? WHERE tender_id=?",
                             (now, tid))
                commit(conn)
                continue
            summary = parse_summary(html)
            begin_immediate(conn)
            n = store_summary(conn, tid, summary, now=now)
            commit(conn)
            stats["summaries"] += 1
            stats["bids"] += n
            _p(f"  {tid}: {n} bid(s), stages {sorted(summary['stages'])}")
            if documents and summary.get("documents"):
                begin_immediate(conn)
                stats["documents"] += _download_stage_documents(
                    conn, cfg, client, tid, summary, _p)
                commit(conn)
    finally:
        conn.close()
    stats["requests"] = client.request_count
    return stats


# ---------------------------------------------------------------------------
# The BOQ comparative chart
# ---------------------------------------------------------------------------

_BID_ID = re.compile(r"\(\s*BID\s*ID\s*-?\s*(\d+)\s*\)", re.I)
_RANK = re.compile(r"^L\s*(\d+)$", re.I)


def parse_comparative_chart(path) -> list[dict]:
    """Bidder, amount and rank from the portal's BOQ Comparative Chart workbook.

    Worth parsing separately from the page's own Financial Evaluation Bid List
    because the chart appears *first*. The portal publishes the comparative
    chart as soon as financial bids are opened, and only adds the Financial
    Evaluation section later — so for a tender mid-evaluation this workbook is
    the only place the ranking exists. Measured on 2026_TNMSC_685559_1: eleven
    bidders all sitting at "Admitted-Finance" with no rank on the page, while
    the chart already gave the full L1..L11 order.

    The "BOQ Summary" sheet is the one to read. The BoQ sheets beside it are
    the item-by-item rate tables, one column pair per bidder, and reading a
    ranking out of those means re-deriving what this sheet already states.
    """
    import openpyxl

    # Not read_only: the portal writes these with Apache POI, which omits the
    # sheet dimension record, and openpyxl's read-only reader trusts it and
    # returns the first row alone. The files are a few KB, so the ordinary
    # reader costs nothing.
    wb = openpyxl.load_workbook(path, data_only=True)
    try:
        sheet = None
        for ws in wb.worksheets:
            if "summary" in (ws.title or "").lower():
                sheet = ws
                break
        if sheet is None:
            # The 2025 and 2026 chart formats have no summary sheet. Rank
            # from the item-wise sheet instead: each bidder's total across
            # items, for bidders who quoted every item. Without this a tender
            # mid-evaluation showed its bidders with no rank or value
            # (2026_DBCW_698548_1, three bidders "Admitted-Finance").
            from .series import bidder_totals, parse_itemwise
            wb.close()
            return [r for r in bidder_totals(parse_itemwise(path)) if r.get("bid_number")]
        out: list[dict] = []
        header_seen = False
        for row in sheet.iter_rows(values_only=True):
            cells = [("" if c is None else str(c).strip()) for c in row]
            joined = [c for c in cells if c]
            if not joined:
                continue
            if not header_seen:
                # "Sheet Name | Sl.No | Bidder Name | Amount | Bid Rank"
                if any(c.lower() == "bidder name" for c in joined):
                    header_seen = True
                continue
            rank = next((c for c in joined if _RANK.match(c)), None)
            if not rank:
                continue
            name = next((c for c in joined if _BID_ID.search(c)), None)
            if not name:
                continue
            amount = None
            for c in joined:
                if c is name or c == rank:
                    continue
                v = _num(c)
                # The serial number column is also numeric; the amount is the
                # one that is not the row's own index.
                if v is not None and not re.fullmatch(r"\d+\.0", c):
                    amount = v
            m = _BID_ID.search(name)
            out.append({
                "bid_number": m.group(1),
                "bidder": _clean(_BID_ID.sub("", name)).rstrip("(,").strip(),
                "value_num": amount,
                "rank": "L" + _RANK.match(rank).group(1)})
        return out
    finally:
        wb.close()


def apply_chart(conn, tender_id: str, rows: Iterable[dict], *, now: str) -> int:
    """Fill in rank and quoted value from the comparative chart.

    COALESCE keeps whatever the summary page already stated: the page is the
    portal's own final word, the chart is the earliest sighting of the same
    fact, and where both exist they agree.
    """
    n = 0
    for r in rows:
        if not r.get("bid_number"):
            continue
        conn.execute(
            """
            INSERT INTO tender_bids (tender_id, bid_number, bidder, rank,
                value_num, first_seen_at, last_updated_at)
            VALUES (:tid, :bid, :bidder, :rank, :val, :now, :now)
            ON CONFLICT(tender_id, bid_number) DO UPDATE SET
                bidder    = COALESCE(tender_bids.bidder, excluded.bidder),
                rank      = COALESCE(tender_bids.rank, excluded.rank),
                value_num = COALESCE(tender_bids.value_num, excluded.value_num),
                last_updated_at = excluded.last_updated_at
            """,
            {"tid": tender_id, "bid": r["bid_number"], "bidder": r.get("bidder"),
             "rank": r.get("rank"), "val": r.get("value_num"), "now": now})
        n += 1
    return n


# ---------------------------------------------------------------------------
# Parallel backfill
# ---------------------------------------------------------------------------
#
# Shape: N fetcher threads, one writer thread.
#
# The fetchers are entirely network-bound — two HTTP hops, a parse, and the
# stage documents — so threads are the right primitive and the GIL costs
# nothing. Each owns its own HttpClient, which means its own session and its
# own rate limiter; that is not an optimisation but a requirement, because the
# summary link is minted per session and a shared session would have workers
# following each other's links.
#
# Every database write goes through one writer thread. SQLite admits a single
# writer regardless, so fanning writes out across threads converts parallelism
# into lock contention and "database is locked" retries — the failure this
# project has already hit three times. One writer, one transaction per tender,
# and the fetchers never touch the database at all.
#
# Resumability is unchanged: stage_probed_at is stamped hit or miss, so an
# interrupted run costs at most the tenders in flight.

# Abort a run when this fraction of the last ERROR_WINDOW tenders failed.
ERROR_WINDOW = 40
ERROR_ABORT_RATE = 0.5


# A stage document already held is fetched again only when the page declares
# a different size, or, for a link with no size ("BOQ Comparative Chart"),
# when our copy is older than this. Re-downloading every held document was
# about 60% of the sweep's requests on 2026-11-13.
STAGE_DOC_REFRESH_DAYS = 7


def held_stage_docs(conn, tender_ids) -> dict[str, dict[str, tuple]]:
    """tender_id -> {filename: (byte_size, downloaded_at)} for captured
    documents, so the fetchers can skip what has not changed."""
    out: dict[str, dict[str, tuple]] = {}
    ids = list(tender_ids)
    for i in range(0, len(ids), 500):
        part = ids[i:i + 500]
        for r in conn.execute(
                "SELECT tender_id, filename, byte_size, downloaded_at FROM documents"
                f" WHERE tender_id IN ({','.join('?' * len(part))})"
                " AND status='captured' AND byte_size IS NOT NULL", part):
            out.setdefault(r[0], {})[r[1]] = (r[2], r[3])
    return out


def doc_unchanged(doc: dict, held: dict[str, tuple] | None, *, now=None) -> bool:
    """True when ``doc`` (a summary link) is a copy we already hold."""
    from datetime import datetime, timedelta, timezone

    if not held:
        return False
    name = doc["name"]
    have = held.get(name) or next(
        (v for k, v in held.items() if k.startswith(name + ".")), None)
    if not have:
        return False
    size_b, got_at = have
    _, kb = split_document(doc.get("label") or "")
    if kb is not None:
        # The page prints KB to two decimals; allow for its rounding.
        return abs(size_b / 1024 - kb) <= 1.0
    try:
        got = datetime.fromisoformat(str(got_at).replace("Z", "+00:00"))
        if got.tzinfo is None:
            got = got.replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    now = now or datetime.now(timezone.utc)
    return now - got < timedelta(days=STAGE_DOC_REFRESH_DAYS)


def _fetch_one(client, cfg, tender_id: str, sp_token: str, *, documents: bool,
               held: dict | None = None):
    """One tender's whole chain, in this worker's session. Never raises.

    Returns the parsed summary plus the stage documents' bytes, because the
    links that produced them die with the session — the writer thread cannot go
    back for them later.
    """
    from .gepnic import is_tntenders
    if is_tntenders(cfg):
        return _fetch_one_api(client, cfg, tender_id, sp_token,
                              documents=documents, held=held)
    try:
        html, _status = fetch_summary(client, cfg, sp_token)
    except Exception as exc:  # noqa: BLE001
        return {"tender_id": tender_id, "error": str(exc)[:200]}
    if html is None:
        return {"tender_id": tender_id, "summary": None}
    summary = parse_summary(html)
    blobs: list[tuple[str, bytes, str | None]] = []
    skipped = 0
    if documents:
        for doc in summary.get("documents") or []:
            if doc_unchanged(doc, held):
                skipped += 1
                continue
            href = doc["href"]
            url = href if href.startswith("http") else cfg.host + href
            try:
                resp = client.get(url)
            except Exception as exc:  # noqa: BLE001
                log.warning("stage doc %s for %s failed: %s",
                            doc["name"], tender_id, exc)
                continue
            if resp.content and len(resp.content) >= 64:
                blobs.append((doc["name"], resp.content,
                              resp.headers.get("Content-Type")))
    return {"tender_id": tender_id, "summary": summary, "blobs": blobs,
            "skipped_docs": skipped}


def _fetch_one_api(client, cfg, tender_id: str, handle: str | None, *,
                   documents: bool, held: dict | None = None) -> dict:
    """_fetch_one for tntenders' JSON service (since 2026-12-06). Never raises.

    "No summary" is only ever the portal's own answer: a summary JSON for this
    very tender with nothing in it, or a tender search that positively returns
    no such tender. Anything else — an error page, a lapsed session, a
    different tender — is an error, and the tender stays due. (The HTML path
    took a maintenance page and then a session-expired page as "no summary"
    and stamped 133,471 tenders read; see fetch_summary.)
    """
    from .gepnic import Api, PortalError, fetch_document, parsed_summary, work_item_for
    api = Api(client)
    try:
        wid = work_item_for(api, tender_id, handle)
        if not wid:
            return {"tender_id": tender_id, "error": NOT_FOUND_ERROR, "not_found": True}
        data = api.summary(wid)
    except Exception as exc:  # noqa: BLE001 - never raises into the pool
        return {"tender_id": tender_id, "error": str(exc)[:200]}
    got = (data.get("tenderDetailListDTO") or {}).get("tenderId")
    if got != tender_id:
        return {"tender_id": tender_id, "error": f"summary names {got!r}"}
    summary = parsed_summary(data, cfg.host)
    if summary is None:
        return {"tender_id": tender_id, "summary": None, "work_item_id": wid}
    blobs: list[tuple[str, bytes, str | None]] = []
    skipped = 0
    if documents:
        for doc in summary.get("documents") or []:
            if doc_unchanged(doc, held):
                skipped += 1
                continue
            try:
                content, ctype = fetch_document(api, doc["href"])
            except Exception as exc:  # noqa: BLE001
                log.warning("stage doc %s for %s failed: %s", doc["name"], tender_id, exc)
                continue
            if len(content) >= 64:
                blobs.append((doc["name"], content, ctype))
    return {"tender_id": tender_id, "summary": summary, "blobs": blobs,
            "skipped_docs": skipped, "work_item_id": wid}


def _store_result(conn, cfg, result: dict, *, now: str, progress) -> dict:
    """Write one fetched tender. Runs only on the writer thread."""
    from .download_docs import safe_filename, store_document
    from .index_fts import begin_immediate, commit

    tid = result["tender_id"]
    counts = {"bids": 0, "documents": 0}
    begin_immediate(conn)
    try:
        if result.get("error"):
            # Not a read: the tender stays due (see ERROR_BACKOFF_H).
            conn.execute(
                "INSERT INTO stage_errors (tender_id, failed_at, error) VALUES (?,?,?)"
                " ON CONFLICT (tender_id) DO UPDATE SET failed_at=excluded.failed_at,"
                " attempts=attempts+1, error=excluded.error",
                (tid, now, result["error"]))
            commit(conn)
            return counts
        conn.execute("DELETE FROM stage_errors WHERE tender_id=?", (tid,))
        if result.get("work_item_id"):
            conn.execute("UPDATE tenders SET work_item_id=? WHERE tender_id=?"
                         " AND work_item_id IS NULL", (result["work_item_id"], tid))
        if result.get("summary") is None:
            conn.execute("UPDATE tenders SET stage_probed_at=? WHERE tender_id=?",
                         (now, tid))
            commit(conn)
            return counts
        summary = result["summary"]
        counts["bids"] = store_summary(conn, tid, summary, now=now)
        dest = cfg.docs_dir / tid / "stages"
        for name, content, ctype in result.get("blobs") or []:
            # The *recorded filename* gets the extension too, not just the
            # path. "BOQ Comparative Chart" is a label with no suffix, and the
            # viewer decides what it can preview from the filename — so a row
            # named without one gets no View button at all, however readable
            # the file is.
            fname = safe_filename(name)
            if "." not in fname:
                fname += _extension_for(content)
            # The row already carrying the extended name first. A tender
            # can hold both "BOQ Comparative Chart" and "BOQ Comparative
            # Chart.xlsx"; renaming the first onto the second broke the
            # UNIQUE(tender_id, filename, section) key, rolled back the whole
            # tender, bids included, and did so again on every sweep (2,210
            # of 2,995 tenders a pass on 2026-11-13).
            row = conn.execute(
                "SELECT id, filename, section FROM documents WHERE tender_id=? AND filename=?"
                " ORDER BY (section=?) DESC LIMIT 1", (tid, fname, STAGE_SECTION)).fetchone() \
                or conn.execute(
                "SELECT id, filename, section FROM documents WHERE tender_id=? AND filename=?"
                " ORDER BY (section=?) DESC LIMIT 1", (tid, name, STAGE_SECTION)).fetchone()
            if row is None:
                conn.execute(
                    "INSERT OR IGNORE INTO documents (tender_id, filename, section,"
                    " status, source, first_seen_at) VALUES (?, ?, ?, 'pending',"
                    " 'scraped', ?)", (tid, fname, STAGE_SECTION, now))
                row = conn.execute(
                    "SELECT id FROM documents WHERE tender_id=? AND filename=?"
                    " AND section=?", (tid, fname, STAGE_SECTION)).fetchone()
                if row is None:
                    continue
            elif row["filename"] != fname and not conn.execute(
                    "SELECT 1 FROM documents WHERE tender_id=? AND filename=? AND section=?",
                    (tid, fname, row["section"])).fetchone():
                conn.execute("UPDATE documents SET filename=? WHERE id=?",
                             (fname, row["id"]))
            dest.mkdir(parents=True, exist_ok=True)
            store_document(conn, cfg, row["id"], dest / fname, content,
                           content_type_for(content, ctype))
            counts["documents"] += 1
            if _extension_for(content) in (".xlsx", ".xls"):
                try:
                    chart = parse_comparative_chart(io.BytesIO(content))
                except Exception as exc:  # noqa: BLE001
                    log.warning("comparative chart for %s unreadable: %s", tid, exc)
                    chart = []
                if chart:
                    apply_chart(conn, tid, chart, now=now)
        commit(conn)
    except Exception:
        conn.rollback()
        raise
    return counts


def run_stage_sweep_parallel(db_path=None, *, limit: int = 5000, workers: int = 6,
                             interval: float = 1.0, jitter: float = 0.5,
                             resweep: bool = False, documents: bool = True,
                             yield_to_site: bool = True, progress=None) -> dict:
    """Backfill the lifecycle record with a pool of fetchers and one writer.

    ``interval`` is per worker, so the pool's request rate is roughly
    ``workers / interval`` per second. Raising workers and lowering interval
    both make it faster; they are separate knobs because they fail differently
    — too many workers exhausts sockets locally, too short an interval is what
    a server notices.
    """
    import queue
    import threading

    from .config import load_config
    from .db import init_db, retry_locked
    from .http_client import HttpClient
    from .index_fts import open_writer
    from .site_guard import (BACKFILL_MIN_FREE_MB, checkpoint_if_large,
                             disk_ok, extraction_keeping_up,
                             wait_until_healthy)
    from .util import now_iso

    _p = progress or (lambda m: log.info("%s", m))
    cfg = load_config()
    db_path = db_path or cfg.db_path
    init_db(db_path)

    reader = open_writer(db_path)
    try:
        ensure_tables(reader)
        if resweep:
            rows = reader.execute(_RESWEEP_SQL, (limit,)).fetchall()
            todo = [(r["tender_id"], r["sp_token"]) for r in rows]
        else:
            todo = stage_queue(reader, limit)
        held = held_stage_docs(reader, [t for t, _ in todo]) if documents else {}
    finally:
        reader.close()
    if not todo:
        return {"probed": 0, "summaries": 0, "bids": 0, "documents": 0,
                "no_summary": 0, "errors": 0, "workers": workers}

    _p(f"stage sweep: {len(todo)} tender(s), {workers} worker(s) at "
       f"{interval}s+{jitter}s each (~{workers / max(interval, .01):.1f} req/s)")

    work: queue.Queue = queue.Queue()
    results: queue.Queue = queue.Queue(maxsize=workers * 4)
    for item in todo:
        work.put(item)
    stats = {"probed": 0, "summaries": 0, "bids": 0, "documents": 0,
             "docs_skipped": 0, "no_summary": 0, "errors": 0, "workers": workers,
             "aborted": False}
    stop = threading.Event()
    # Circuit breaker. A run this long is unattended, and the failure mode that
    # matters is not a slow portal but a portal that has started refusing us —
    # at which point continuing is both useless and the surest way to be
    # blocked outright. Errors are counted over a moving window rather than in
    # total, so a bad patch early on cannot poison a run that has recovered.
    window: list[bool] = []

    def fetcher() -> None:
        client = HttpClient(cfg, min_interval=interval, jitter=jitter, backfill=True)
        try:
            while not stop.is_set():
                try:
                    tid, sp = work.get_nowait()
                except queue.Empty:
                    return
                results.put(_fetch_one(client, cfg, tid, sp, documents=documents,
                                       held=held.get(tid)))
        finally:
            client.close()   # the shared backfill slot (portal_guard)

    threads = [threading.Thread(target=fetcher, daemon=True, name=f"stage-{i}")
               for i in range(workers)]
    for t in threads:
        t.start()

    conn = open_writer(db_path)
    done = 0
    try:
        while done < len(todo):
            if not any(t.is_alive() for t in threads) and results.empty():
                break
            try:
                res = results.get(timeout=5)
            except queue.Empty:
                continue
            if not extraction_keeping_up(db_path, progress=_p):
                stats["aborted"] = True
                break
            if not disk_ok(min_free_mb=BACKFILL_MIN_FREE_MB):
                stats["aborted"] = True
                _p("  disk below the safety floor; stopping this run cleanly"
                   " (documents already stored are safe; resume when space frees up)")
                break
            done += 1
            stats["probed"] += 1
            # A tender the search does not know is the portal answering, not
            # the portal refusing us; it must not count toward the abort.
            window.append(bool(res.get("error")) and not res.get("not_found"))
            if len(window) > ERROR_WINDOW:
                window.pop(0)
            if (len(window) == ERROR_WINDOW
                    and sum(window) / ERROR_WINDOW > ERROR_ABORT_RATE):
                stats["aborted"] = True
                _p(f"ABORTING: {sum(window)} of the last {ERROR_WINDOW} tenders"
                   f" failed. The portal is refusing or failing; continuing"
                   f" would not collect anything and risks being blocked."
                   f" {done} tenders were stored. Re-run to resume.")
                break
            stats["docs_skipped"] += res.get("skipped_docs", 0)
            if res.get("error"):
                stats["errors"] += 1
            elif res.get("summary") is None:
                stats["no_summary"] += 1
            else:
                stats["summaries"] += 1
            try:
                # The fetched page and documents cannot be fetched again
                # without another round of requests, so a busy database is
                # waited out rather than costing them.
                counts = retry_locked(
                    conn, lambda: _store_result(conn, cfg, res, now=now_iso(), progress=_p),
                    what=f"storing {res['tender_id']}")
            except Exception as exc:  # noqa: BLE001 - one bad tender, not the run
                log.warning("storing %s failed: %s", res["tender_id"], exc)
                stats["errors"] += 1
                continue
            stats["bids"] += counts["bids"]
            stats["documents"] += counts["documents"]
            if done % 50 == 0 or done == len(todo):
                _p(f"  {done}/{len(todo)} probed | {stats['summaries']} summaries,"
                   f" {stats['bids']} bids, {stats['documents']} docs,"
                   f" {stats['errors']} errors")
                # Yield to the readers. This sweep once drove the public site
                # to a 30-second timeout while every service still reported
                # itself active — not a crash, just starvation behind the
                # writes. The archive can finish a day later; a reader who
                # finds the site down does not come back.
                if yield_to_site:
                    wait_until_healthy(progress=_p)
                checkpoint_if_large(db_path, progress=_p)
    except KeyboardInterrupt:
        _p("interrupted; finishing the tender in hand")
    finally:
        stop.set()
        conn.close()
    return stats
