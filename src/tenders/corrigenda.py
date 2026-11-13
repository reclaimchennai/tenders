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
               "published_raw": None, "document": None, "doc_size_kb": None, "dates": {}}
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
                                   published_raw=_text(tds[2]), document=_text(tds[3]) or None)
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
            try:
                size = float(cell("doc size") or "")
            except ValueError:
                size = None
            out.append({"num": int(cells[0]), "title": cell("corrigendum title"),
                        "description": cell("corrigendum description"),
                        "reason": cell("corrigendum reason"),
                        "published_raw": cell("published date"),
                        "document": cell("document name"), "doc_size_kb": size, "dates": {}})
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


def due(conn, tender_id: str, closing_date: str | None) -> bool:
    row = conn.execute("SELECT fetched_at FROM tender_corrigenda_fetch WHERE tender_id=?",
                       (tender_id,)).fetchone()
    if row is None:
        return True
    live = conn.execute(
        "SELECT ? IS NULL OR datetime(?) >= datetime('now', ?)",
        (closing_date, closing_date, f"-{LIVE_AFTER_CLOSING_DAYS} days")).fetchone()[0]
    if not live:
        return False
    return conn.execute("SELECT datetime(?) < datetime('now', ?)",
                        (row[0], f"-{REFRESH_HOURS} hours")).fetchone()[0] == 1


def fetch_and_store(conn, client, tender_id: str, detail_html: str, *, now: str,
                    archive=None) -> int:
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
    client = HttpClient(cfg)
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
