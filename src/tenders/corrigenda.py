"""Full corrigendum history: every amendment a tender went through.

The detail page's "Latest Corrigendum List" shows at most the newest entry of
each type, and sometimes nothing at all: 2026_MTC_668581_1 went through
thirteen deadline extensions between March and September 2026, and its detail
page listed none of them. The complete record is the portal's "Published
Corrigendum Details" popup, reached from the detail page's "View Corrigendum
History" links (one per corrigendum type). The links are session-bound, so
they are followed straight after the detail page, on the same client.

Each corrigendum is stored with its title, description, published time,
document name and size, and the critical dates it set; the block headed
"Details Before Corrigendum" is stored as number 0, the original dates. That
is what lets the tender page show how far a deadline was pushed and how many
times, which a single "closing date" column overwrites.

Derived data in its own tables (created here, not in db.SCHEMA, so adding them
needs no migration snapshot).
"""

from __future__ import annotations

import html as _html
import json
import logging
import re
from datetime import datetime

from bs4 import BeautifulSoup

log = logging.getLogger("corrigenda")

SCHEMA = """
CREATE TABLE IF NOT EXISTS tender_corrigenda (
    tender_id   TEXT NOT NULL,
    kind        NOT NULL,           -- the corrigendum type whose history page this came from
    num         INTEGER NOT NULL,   -- the portal's "Corrigendum:N"; 0 = before any
    title       TEXT,
    description TEXT,
    reason      TEXT,
    published_raw TEXT,
    published_at  TEXT,
    document    TEXT,
    doc_size_kb REAL,
    dates_json  TEXT,               -- the critical dates this corrigendum set
    seen_at     TEXT NOT NULL,
    PRIMARY KEY (tender_id, kind, num)
);
CREATE TABLE IF NOT EXISTS tender_corrigenda_fetch (
    tender_id  TEXT PRIMARY KEY,
    fetched_at TEXT NOT NULL,
    count      INTEGER NOT NULL
);
"""

HISTORY_LINK = re.compile(r'title="View Corrigendum History"\s+href="([^"]+)"')


def history_links(detail_html: str, base: str = "https://tntenders.gov.in") -> list[str]:
    out = []
    for h in HISTORY_LINK.findall(detail_html or ""):
        u = _html.unescape(h)
        out.append(u if u.startswith("http") else base.rstrip("/") + u)
    return out


def _iso(raw: str | None) -> str | None:
    try:
        return datetime.strptime(raw.strip(), "%d-%b-%Y %I:%M %p").isoformat(timespec="minutes")
    except (AttributeError, ValueError):
        return None


def _text(el) -> str:
    return re.sub(r"\s+", " ", el.get_text(" ", strip=True)).replace("\xa0", " ").strip()


def _href(td) -> str | None:
    """The document link in a history cell. Present only while the tender is
    open: the same popup for a closed tender names the file and links nothing."""
    # The file's own link carries its name; the digital-signature popup beside
    # it points at the same page but is an icon with no text.
    for a in (td.find_all("a", href=True) if td is not None else []):
        if "CorrViewDetailsPrint" in a["href"] and _text(a):
            return _html.unescape(a["href"])
    return None


def _dates(table) -> dict:
    """A Critical Dates table: caption/field pairs."""
    out = {}
    for tr in table.find_all("tr"):
        tds = tr.find_all("td")
        for i in range(0, len(tds) - 1, 2):
            k, v = _text(tds[i]), _text(tds[i + 1])
            if k and k != "Critical Dates":
                out[k] = v
    return out


def parse_history(html: str) -> list[dict]:
    """Every corrigendum block on a "Published Corrigendum Details" page."""
    soup = BeautifulSoup(html or "", "html.parser")
    out = []
    for head in soup.find_all("td", class_="sub_section_head"):
        label = _text(head)
        m = re.match(r"Corrigendum\s*:\s*(\d+)", label)
        before = label.lower().startswith("details before corrigendum")
        if not m and not before:
            continue
        block = head.find_parent("table")
        rec = {"num": int(m.group(1)) if m else 0, "title": None, "description": None,
               "published_raw": None, "document": None, "doc_size_kb": None, "dates": {},
               "doc_href": None}
        for t in block.find_all("table", class_="list_table"):
            caps = [_text(td) for td in t.find_all("td", class_="td_caption")]
            # The title table marks its header on the row (tr.td_caption), the
            # dates table on the cells; detect each by its own words.
            if "Corrigendum Title" in _text(t)[:200]:
                rows = [r for r in t.find_all("tr")
                        if "td_caption" not in (r.get("class") or [])
                        and "Corrigendum Title" not in _text(r)]
                for r in rows:
                    tds = r.find_all("td")
                    if len(tds) >= 5:
                        rec.update(title=_text(tds[0]), description=_text(tds[1]),
                                   published_raw=_text(tds[2]), document=_text(tds[3]) or None,
                                   doc_href=_href(tds[3]))
                        try:
                            rec["doc_size_kb"] = float(_text(tds[4]))
                        except ValueError:
                            pass
                        break
            elif any("Date" in c for c in caps):
                rec["dates"].update(_dates(t))
        if before and not rec["dates"]:
            # "Details Before Corrigendum" sits in its own table after the head.
            nxt = head.find_parent("tr").find_next("table", class_="list_table")
            if nxt:
                rec["dates"].update(_dates(nxt))
        out.append(rec)
    # Document-type corrigenda (technical bid addenda, replies to queries,
    # cancellations, revocations) come as one table of rows instead of one
    # block each, and set no dates. Columns are read by their headers: the
    # cancellation and revocation pages add a "Corrigendum Reason" column.
    doc_table = soup.find("table", id="corrDoctable")
    if doc_table:
        cols = None
        for tr in doc_table.find_all("tr"):
            tds = tr.find_all("td")
            cells = [_text(td) for td in tds]
            if cols is None:
                if any(c.startswith("Corrigendum Title") for c in cells):
                    cols = {c.split("(")[0].strip().lower(): i for i, c in enumerate(cells)}
                continue
            if not cells or not cells[0].isdigit():
                continue

            def cell(name, cells=cells):
                i = next((i for k, i in cols.items() if k.startswith(name)), None)
                return (cells[i] or None) if i is not None and i < len(cells) else None
            di = next((i for k, i in cols.items() if k.startswith("document name")), None)
            try:
                size = float(cell("doc size") or "")
            except ValueError:
                size = None
            out.append({"num": int(cells[0]), "title": cell("corrigendum title"),
                        "description": cell("corrigendum description"),
                        "reason": cell("corrigendum reason"),
                        "published_raw": cell("published date"),
                        "document": cell("document name"), "doc_size_kb": size, "dates": {},
                        "doc_href": _href(tds[di]) if di is not None and di < len(tds) else None})
    return out


def store(conn, tender_id: str, kind: int, records: list[dict], *, now: str) -> int:
    n = 0
    for r in records:
        conn.execute(
            "INSERT INTO tender_corrigenda (tender_id, kind, num, title, description,"
            " reason, published_raw, published_at, document, doc_size_kb, dates_json, seen_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT (tender_id, kind, num) DO UPDATE SET title=excluded.title,"
            " description=excluded.description, reason=excluded.reason,"
            " published_raw=excluded.published_raw,"
            " published_at=excluded.published_at, document=excluded.document,"
            " doc_size_kb=excluded.doc_size_kb, dates_json=excluded.dates_json",
            (tender_id, kind, r["num"], r["title"], r["description"], r.get("reason"),
             r["published_raw"],
             _iso(r["published_raw"]), r["document"], r["doc_size_kb"],
             json.dumps(r["dates"]), now))
        n += 1
    return n


def ensure(conn) -> None:
    conn.executescript(SCHEMA)
    have = {r[1] for r in conn.execute("PRAGMA table_info(tender_corrigenda)")}
    if "reason" not in have:
        conn.execute("ALTER TABLE tender_corrigenda ADD COLUMN reason TEXT")


# Re-read a live tender's history at most this often: one extra request per
# active tender per day, and only while its dates can still move.
REFRESH_HOURS = 20
LIVE_AFTER_CLOSING_DAYS = 14


# A corrigendum's document is downloadable only while the tender is open
# (the history popup of a closed tender names the file and links nothing), so
# a tender holding a corrigendum whose file we lack is re-read this soon, not
# after REFRESH_HOURS. Bounded by the tender's own detail reads, which are at
# most every few hours, and by this floor between attempts.
MISSING_DOC_RETRY_MINUTES = 60


def doc_section(kind, num) -> str:
    """The documents.section a corrigendum's file is stored under: one row
    per corrigendum, since departments reuse names ("DtExtn.pdf") across
    extensions of the same tender."""
    return f"Corrigendum: {kind} {num}"


def missing_docs(conn, tender_id: str) -> int:
    """Corrigenda of this tender that name a document we do not hold."""
    return conn.execute(
        "SELECT count(*) FROM tender_corrigenda k WHERE k.tender_id=? AND k.num > 0"
        " AND k.document IS NOT NULL AND NOT EXISTS (SELECT 1 FROM documents d"
        # Pinned: the planner otherwise picks idx_docs_status, every captured
        # document in the archive, per corrigendum (262 GB read in 4 minutes).
        "   INDEXED BY idx_docs_tender"
        "   WHERE d.tender_id=k.tender_id AND d.section='Corrigendum: ' || k.kind || ' ' || k.num"
        "   AND d.status='captured')", (tender_id,)).fetchone()[0]


def _unseen(conn, tender_id: str, listed) -> bool:
    """Does the detail page list a corrigendum the stored history lacks?

    The page shows the newest of each type. One we have not stored is a
    corrigendum published since the last history read: an extension issued on
    the last afternoon must not wait REFRESH_HOURS to be recorded."""
    titles = {(r[0] or "").strip().lower() for r in conn.execute(
        "SELECT title FROM tender_corrigenda WHERE tender_id=? AND num > 0", (tender_id,))}
    return any((c.get("title") or "").strip().lower() not in titles
               for c in listed or [] if c.get("title"))


def due(conn, tender_id: str, closing_date: str | None, listed=None) -> bool:
    row = conn.execute("SELECT fetched_at FROM tender_corrigenda_fetch WHERE tender_id=?",
                       (tender_id,)).fetchone()
    if row is None:
        return True
    live = conn.execute(
        "SELECT ? IS NULL OR datetime(?) >= datetime('now', ?)",
        (closing_date, closing_date, f"-{LIVE_AFTER_CLOSING_DAYS} days")).fetchone()[0]
    if not live:
        return False
    if _unseen(conn, tender_id, listed):
        return True
    is_open = conn.execute(
        "SELECT ? IS NOT NULL AND datetime(?) > datetime('now', '+5 hours', '+30 minutes')",
        (closing_date, closing_date)).fetchone()[0]
    if is_open and missing_docs(conn, tender_id) and conn.execute(
            "SELECT datetime(?) < datetime('now', ?)",
            (row[0], f"-{MISSING_DOC_RETRY_MINUTES} minutes")).fetchone()[0] == 1:
        return True
    return conn.execute("SELECT datetime(?) < datetime('now', ?)",
                        (row[0], f"-{REFRESH_HOURS} hours")).fetchone()[0] == 1


def capture_documents(conn, client, cfg, tender_id: str, pages) -> dict:
    """Download every corrigendum document the history pages link and we do
    not hold yet, on the client that fetched those pages (the links are
    session-bound; no captcha is asked).

    Called with nothing uncommitted: each request is made outside any write
    transaction, and each file is stored in its own short one, retried when
    the database is busy. The documents row is created only with the bytes in
    hand, so a failed download leaves nothing for the captcha downloader to
    retry against a link it cannot use; the next history read retries it.
    """
    from pathlib import Path

    from .db import retry_locked
    from .util import now_iso
    from .download_docs import (_disposition_name, _looks_like_html, safe_filename,
                                store_document)

    out = {"captured": 0, "failed": 0}
    base = cfg.host.rstrip("/")
    for kind, parsed in pages:
        for r in parsed:
            href, name = r.get("doc_href"), r.get("document")
            if not href or not name or not r.get("num"):
                continue
            section = doc_section(kind, r["num"])
            if conn.execute("SELECT 1 FROM documents INDEXED BY idx_docs_tender"
                            " WHERE tender_id=? AND section=?"
                            " AND status='captured'", (tender_id, section)).fetchone():
                continue
            url = href if href.startswith("http") else base + href
            try:
                resp = client.get(url)
                content, ctype = resp.content, resp.headers.get("Content-Type", "")
                if resp.status_code != 200 or not content or _looks_like_html(content, ctype):
                    raise RuntimeError(f"http {resp.status_code}, {len(content or b'')} bytes")
            except Exception as exc:  # noqa: BLE001 - one file never fails the history
                out["failed"] += 1
                log.warning("corrigendum document %s %s (%s): %s", tender_id, section, name, exc)
                continue
            fname = safe_filename(_disposition_name(resp) or name)
            target = (Path(cfg.docs_dir) / tender_id / "corrigenda"
                      / safe_filename(f"{kind}_{r['num']}_{fname}"))

            def _store(r=r, section=section, target=target, content=content,
                       ctype=ctype, name=name):
                now = now_iso()
                conn.execute(
                    "INSERT INTO documents (tender_id, filename, section, description,"
                    " declared_size, first_seen_at, link_first_seen_at)"
                    " VALUES (?,?,?,?,?,?,?) ON CONFLICT (tender_id, filename, section)"
                    " DO NOTHING",
                    (tender_id, name, section,
                     " — ".join(x for x in (r.get("title"), r.get("published_raw")) if x),
                     f"{r['doc_size_kb']:.2f}" if r.get("doc_size_kb") else None, now, now))
                doc_id = conn.execute(
                    "SELECT id FROM documents WHERE tender_id=? AND filename=? AND section=?",
                    (tender_id, name, section)).fetchone()[0]
                return store_document(conn, cfg, doc_id, target, content, ctype)

            try:
                retry_locked(conn, _store, what=f"store {tender_id} {section}")
                out["captured"] += 1
            except Exception as exc:  # noqa: BLE001
                conn.rollback()
                out["failed"] += 1
                log.warning("corrigendum document %s %s: store failed: %s",
                            tender_id, section, exc)
    return out


def fetch_and_store(conn, client, tender_id: str, detail_html: str, *, now: str,
                    archive=None, documents: bool = True) -> int:
    """Follow every history link on a just-fetched detail page and store what
    they hold. Returns the number of corrigendum records stored."""
    ensure(conn)
    total = 0
    # The client's own portal: CMRL's tenders come from eprocure.gov.in.
    cfg = getattr(client, "cfg", None)
    links = history_links(detail_html, base=cfg.host) if cfg else history_links(detail_html)
    # Each View link sits on a row of the detail page's corrigendum list, in
    # the same order, so the row's type names the page. Position does not:
    # 2026_MTC_671364_1's date history moved from first link to third when a
    # cancellation and its revocation were listed above it.
    from .parse_detail import parse_detail
    types = [c.get("type") for c in parse_detail(detail_html).get("corrigenda") or []]
    kinds = types if len(types) == len(links) and all(types) else list(range(len(links)))
    # Every page is fetched before anything is written. Writing as each page
    # arrived (and deleting the superseded rows first) kept a write
    # transaction open across the remaining requests, holding the archive's
    # write lock while the portal answered.
    pages = []
    for kind, url in zip(kinds, links):
        try:
            r = client.get(url)
        except Exception as exc:  # noqa: BLE001 - a missing history never fails a detail fetch
            log.warning("corrigendum history for %s: %s", tender_id, exc)
            continue
        if r.status_code != 200 or "Published Corrigendum Details" not in r.text:
            continue
        if archive:
            archive(r.text, links.index(url))
        pages.append((kind, parse_history(r.text)))
    if kinds is types:
        # Rows stored under positional kinds before this are superseded.
        conn.execute("DELETE FROM tender_corrigenda WHERE tender_id=? AND typeof(kind)='integer'",
                     (tender_id,))
    for kind, parsed in pages:
        total += store(conn, tender_id, kind, parsed, now=now)
    conn.execute("INSERT INTO tender_corrigenda_fetch VALUES (?,?,?) ON CONFLICT (tender_id)"
                 " DO UPDATE SET fetched_at=excluded.fetched_at, count=excluded.count",
                 (tender_id, now, total))
    if documents and cfg is not None and any(r.get("doc_href") for _, p in pages for r in p):
        conn.commit()       # the history is safe before any document request
        got = capture_documents(conn, client, cfg, tender_id, pages)
        if got["captured"] or got["failed"]:
            log.info("corrigendum documents %s: %s", tender_id, got)
    return total


def history(conn, tender_id: str) -> list[dict]:
    """Stored corrigenda for a tender, oldest first, each with what it changed."""
    try:
        rows = conn.execute(
            "SELECT * FROM tender_corrigenda WHERE tender_id=? ORDER BY kind, num",
            (tender_id,)).fetchall()
    except Exception:  # noqa: BLE001 - table not created yet
        return []
    # The same corrigendum can sit under two kinds (positional rows from
    # before kinds were named); it is one corrigendum.
    seen, uniq = set(), []
    for r in rows:
        key = (r["num"], r["title"], r["published_raw"], r["document"])
        if key not in seen:
            seen.add(key)
            uniq.append(r)
    rows = uniq
    out, prev_by_kind = [], {}
    for r in rows:
        d = dict(r)
        d["dates"] = json.loads(d.pop("dates_json") or "{}")
        prev = prev_by_kind.get(d["kind"])
        d["changes"] = ({k: (prev["dates"].get(k), v) for k, v in d["dates"].items()
                         if prev and prev["dates"].get(k) != v} if prev else {})
        prev_by_kind[d["kind"]] = d
        out.append(d)
    return out


def backfill(limit: int = 6000, days: int = 60, progress=None) -> dict:
    """One pass over tenders that are live or closed within ``days``, carry a
    corrigendum, and have no stored history. Bounded by that list, so it ends:
    tenders captured from now on get their history on their next detail read.
    """
    from .config import load_config
    from .db import connect, init_db
    from .http_client import HttpClient
    from .pipeline import fetch_and_store_detail
    from .site_guard import BACKFILL_MIN_FREE_MB, disk_ok

    _p = progress or (lambda m: log.info("%s", m))
    cfg = load_config()
    init_db(cfg.db_path)
    conn = connect(cfg.db_path)
    ensure(conn)
    todo = conn.execute(
        "SELECT tender_id, detail_url FROM tenders WHERE corrigendum_count > 0"
        " AND detail_url IS NOT NULL AND closing_date >= date('now', ?)"
        " AND tender_id NOT IN (SELECT tender_id FROM tender_corrigenda_fetch)"
        " ORDER BY closing_date DESC LIMIT ?", (f"-{days} days", limit)).fetchall()
    _p(f"corrigendum backfill: {len(todo)} tender(s)")
    client = HttpClient(cfg, backfill=True)
    done = stored = failed = 0
    for i, (tid, url) in enumerate(todo, 1):
        if not disk_ok(cfg.db_path, min_free_mb=BACKFILL_MIN_FREE_MB):
            _p("corrigendum backfill: disk below floor, stopping")
            break
        try:
            r = fetch_and_store_detail(conn, client, cfg, tid, url)
            stored += r.get("corrigenda") or 0
            done += 1
        except Exception as exc:  # noqa: BLE001 - one bad tender never stops the pass
            failed += 1
            log.warning("corrigendum backfill %s: %s", tid, exc)
        if i % 100 == 0:
            _p(f"  {i}/{len(todo)}: {stored} corrigenda stored, {failed} failed")
    out = {"tenders": done, "corrigenda": stored, "failed": failed}
    _p(f"corrigendum backfill done: {out}")
    return out
