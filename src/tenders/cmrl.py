"""Chennai Metro Rail Limited: its own website's notices and awards.

CMRL is not on tntenders.gov.in. It tenders on the central portal
(eprocure.gov.in, organisation "Chennai Metro Rail Limited"; see
``cppp.py``) and announces on chennaimetrorail.org, which this module reads:

- **Notices Inviting Tenders**, a WordPress post type ``nit`` under two
  department trees, Project and O & M (taxonomies ``nit-project`` and
  ``nit-o-and-m``). The REST API lists every post with its department but no
  body; the department listing pages carry the dates and the PDFs (the NIT,
  corrigenda, addenda, replies to bidders' queries), one card per post whose
  collapse id is the post id.
- **Awarded tenders**: one table on /awarded-tenders/ (department, tender no,
  work, NIT date, mode, contractor, value, award date) and, on
  /archive-awarded-tenders/, five older tables in three layouts and three
  date orders.

Every row keeps the website's own text; parsed fields sit beside it.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import html as htmllib
import logging
import re
import time

from bs4 import BeautifulSoup

from .series import _retry
from .util import clean_ws, parse_money

log = logging.getLogger("cmrl")

SITE = "https://chennaimetrorail.org"
API = SITE + "/wp-json/wp/v2"
SECTIONS = {"nit-project": "Project", "nit-o-and-m": "O & M"}
AWARD_PAGES = ("/awarded-tenders/", "/archive-awarded-tenders/")

SCHEMA = """
CREATE TABLE IF NOT EXISTS cmrl_nit (
    post_id         INTEGER PRIMARY KEY,
    section         TEXT,              -- Project | O & M
    department      TEXT,
    title           TEXT,              -- as the website prints it
    ref_no          TEXT,              -- parsed from the title
    ref_key         TEXT,              -- ref_no, upper case, no spaces: for matching
    published_date  TEXT,              -- ISO date, from the listing card
    closing_at      TEXT,              -- ISO datetime ("Last Submission Date & Time")
    wp_date         TEXT,              -- when the post was made
    wp_modified     TEXT,
    link            TEXT,
    tender_id       TEXT,              -- the CPPP tender, when matched by reference
    first_seen_at   TEXT,
    last_seen_at    TEXT,
    gone_at         TEXT               -- no longer listed by the website
);
CREATE INDEX IF NOT EXISTS idx_cmrl_nit_ref ON cmrl_nit(ref_key);
CREATE INDEX IF NOT EXISTS idx_cmrl_nit_tender ON cmrl_nit(tender_id);

CREATE TABLE IF NOT EXISTS cmrl_nit_docs (
    post_id      INTEGER NOT NULL,
    url          TEXT NOT NULL,
    kind         TEXT,                 -- the card's heading: NIT Tender, Corrigendum, ...
    label        TEXT,
    seq          INTEGER,
    stored_path  TEXT,
    sha256       TEXT,
    size         INTEGER,
    fetched_at   TEXT,
    error        TEXT,
    first_seen_at TEXT,
    PRIMARY KEY (post_id, url)
);

CREATE TABLE IF NOT EXISTS cmrl_awards (
    row_key        TEXT PRIMARY KEY,   -- sha1 of page, table caption, row text
    page           TEXT,
    caption        TEXT,               -- the heading above the table on the page
    table_no       INTEGER,            -- the table's position on the page
    seq            INTEGER,
    department     TEXT,
    ref_no         TEXT,
    ref_key        TEXT,
    tender_id      TEXT,               -- a CPPP id printed in the row, or matched
    work           TEXT,
    nit_date       TEXT,
    mode           TEXT,
    contractor     TEXT,
    value_raw      TEXT,
    value_num      REAL,
    awarded_date   TEXT,
    date_raw       TEXT,
    raw_json       TEXT,               -- the row's cells, as printed
    first_seen_at  TEXT,
    last_seen_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_cmrl_awards_ref ON cmrl_awards(ref_key);
"""


def ensure(conn) -> None:
    conn.executescript(SCHEMA)


# ---------------------------------------------------------------------------
# Parsing

_REF_PREFIX = re.compile(r"^\s*(?:NIT\s*:?\s*)?(?:(?:Tender|Bid)\s*No\.?\s*[:.]?\s*)?", re.I)
# A reference runs from CMRL / CMAML / GEM to the first quote, colon, dash
# between spaces, or "(" that opens a remark.
_REF = re.compile(r"((?:CMRL|CMAML|GEM)\b[^\s\"“”:–(]*?(?:\s(?![-–](?:\s|$))[^\s\"“”:–(]+?)*?)"
                  r"(?:(?=\s*(?:[\"“”:–(]|\s-\s|-\s*\"|$)|(?:\s+|\.)(?:dated|tender|under)\b)"
                  r"|(?<=/20\d\d)(?=\s))", re.I)
# A GeM bid number has a fixed shape; what follows it is the title, joined by
# a bare hyphen ("GEM/2024/B/5762479-Consultancy assignment ...").
_GEM = re.compile(r"\bGEM/\d{4}/B/\d+", re.I)
TENDER_ID = re.compile(r"\b(20\d\d_CMRL_\d+_\d+)\b")


def ref_no(text: str | None) -> str | None:
    """"CMRL/CP/TDR-66-CON/2026" from "CMRL/CP/TDR-66-CON/2026 “Construction
    of ...”", "Tender No: CMRL/CON-31/MTC-TVR/2025 - \"Design ..\"" and the like."""
    if not text:
        return None
    t = _REF_PREFIX.sub("", clean_ws(text) or "")
    t = re.sub(r"^(?:E-?\s*Tender\s*ID\s*:?\s*20\d\d_CMRL_\d+_\d+\s*-?\s*)", "", t, flags=re.I)
    gem = _GEM.search(t)
    if gem:
        return gem.group(0).upper()
    for m in _REF.finditer(t):
        ref = m.group(1).strip(" .-–,")
        # "... SERVICES TO CMRL": a name, not a reference.
        if re.search(r"\d", ref):
            return ref
    return None


def ref_key(ref: str | None) -> str | None:
    """For matching a reference across the website and the portal: letters
    and digits only. The portal drops "&" and spaces where the website keeps
    them ("CMRL/PHASE-II/SYS/C3 E_M-07A/2026" on the portal is
    "CMRL/PHASE-II/SYS/C3-E&M-07A/2026" on the website). Both strings stay
    on record; this only pairs them. Under 10 characters is too short to
    pair on."""
    key = re.sub(r"[^A-Z0-9]", "", ref.upper()) if ref else ""
    return key if len(key) >= 10 else None


def _date(text: str | None) -> str | None:
    """"March 6, 2026" -> 2026-03-06."""
    t = clean_ws(text or "")
    for fmt in ("%B %d, %Y", "%b %d, %Y"):
        try:
            return dt.datetime.strptime(t, fmt).date().isoformat()
        except ValueError:
            pass
    return None


def _datetime(text: str | None) -> str | None:
    """"April 16, 2026 3:00 pm" -> 2026-04-16T15:00:00."""
    t = (clean_ws(text or "") or "").upper()
    for fmt in ("%B %d, %Y %I:%M %p", "%b %d, %Y %I:%M %p", "%B %d, %Y"):
        try:
            return dt.datetime.strptime(t, fmt).isoformat()
        except ValueError:
            continue
    return None


def parse_nit_listing(html: str) -> list[dict]:
    """One dict per card on a department listing page: post id, title, dates
    and documents, each document with the heading it sits under."""
    soup = BeautifulSoup(html, "lxml")
    out = []
    for card in soup.select("div.tender-listing"):
        body = card.select_one(".card-body p") or card.select_one(".card-body")
        title = clean_ws(body.get_text(" ", strip=True)) if body else None
        published = closing = None
        for span in card.select(".tender-postdate"):
            label, _, value = span.get_text(" ", strip=True).partition(":")
            if label.strip().lower().startswith("published"):
                published = _date(value)
            elif "submission" in label.lower():
                closing = _datetime(value)
        panel = card.select_one("div.collapse[id]")
        post_id = int(panel["id"]) if panel is not None and panel["id"].isdigit() else None
        docs = []
        if panel is not None:
            seq = 0
            for block in panel.select(".card-body > div"):
                head = block.find(["h2", "h3", "h4", "strong"])
                kind = clean_ws(head.get_text(" ", strip=True)) if head else None
                for a in block.select("a[href]"):
                    href = (a["href"] or "").strip()
                    if not href or href.startswith("#"):
                        continue   # an empty placeholder link on the card
                    if href.startswith("/"):
                        href = SITE + href
                    seq += 1
                    docs.append({"url": href, "kind": kind, "seq": seq,
                                 "label": clean_ws(a.get_text(" ", strip=True))})
        out.append({"post_id": post_id, "title": title, "ref_no": ref_no(title),
                    "published_date": published, "closing_at": closing, "docs": docs})
    return out


_HEAD = {
    "department": ("department",),
    "ref_no": ("tender no",),
    "work": ("name of the work", "tender description"),
    "nit_date": ("nit date",),
    "mode": ("mode",),
    "contractor": ("name of the contractor", "name of the firm"),
    "value": ("awarded contract value", "total contract amount"),
    "date": ("contract awarded date", "loa date"),
    "details": ("details",),
}


def _column(header: str) -> str | None:
    h = clean_ws(header or "").lower()
    for key, starts in _HEAD.items():
        if any(h.startswith(s) for s in starts):
            return key
    return None


def _date_order(values: list[str]) -> str:
    """"dmy" or "mdy" for a table's slash or dash dates, from the rows
    themselves: a first part over 12 means day first, a second part over 12
    means month first. The current awards page is day first (13/08/2026);
    the 2023 archive tables are month first (1/25/2023)."""
    dmy = mdy = 0
    for v in values:
        m = re.match(r"\s*(\d{1,2})[/-](\d{1,2})[/-](\d{4}|\d{2})\b", v or "")
        if not m:
            continue
        a, b = int(m.group(1)), int(m.group(2))
        dmy += a > 12
        mdy += b > 12
    return "mdy" if mdy > dmy else "dmy"


def _dmy(value: str | None, order: str) -> str | None:
    m = re.match(r"\s*(\d{1,2})[/-](\d{1,2})[/-](\d{4}|\d{2})\b", value or "")
    if not m:
        return None
    a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
    y += 2000 if y < 100 else 0        # "23-02-22"
    d, mo = (b, a) if order == "mdy" else (a, b)
    try:
        return dt.date(y, mo, d).isoformat()
    except ValueError:
        return None


def _caption(table) -> str | None:
    n = table
    for _ in range(8):
        n = n.find_previous(["h2", "h3", "h4", "h5", "strong"])
        if n is None:
            return None
        text = clean_ws(n.get_text(" ", strip=True))
        if text and ("awarded" in text.lower() or "financial year" in text.lower()):
            return text
    return None


def _money(text: str | None) -> float | None:
    """Rupees, from "₹ 11,341,142,182.00", "INR 2293,88,00,000.00/-",
    "4,18,6971/-" (the commas mix Indian and western grouping, and sometimes
    neither: the digits are what the page states), or "Rs. 152 Crores" and
    "Rs. 173.31 Cr." (scaled: a crore is 1,00,00,000, a lakh 1,00,000)."""
    if not text:
        return None
    m = re.search(r"(\d[\d,]*(?:\.\d+)?)\s*(crores?|cr\b\.?|lakhs?|lacs?)?", text.replace("/-", ""), re.I)
    if not m:
        return None
    v = parse_money(m.group(1))
    unit = (m.group(2) or "").lower()
    if v is not None and unit.startswith("cr"):
        v = round(v * 1e7, 2)
    elif v is not None and unit.startswith(("lakh", "lac")):
        v = round(v * 1e5, 2)
    return v


def parse_awards(html: str, page: str) -> list[dict]:
    soup = BeautifulSoup(html, "lxml")
    out = []
    table_no = 0
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if not rows:
            continue
        header = [c.get_text(" ", strip=True) for c in rows[0].find_all(["th", "td"])]
        cols = [_column(h) for h in header]
        if "contractor" not in cols:
            continue
        caption = _caption(table)
        table_no += 1
        body = []
        for tr in rows[1:]:
            cells = [clean_ws(c.get_text(" ", strip=True)) or "" for c in tr.find_all(["td", "th"])]
            if not any(cells) or re.match(r"\s*total\b", " ".join(cells[:2]), re.I):
                continue   # "Total No. of Contracts = 6"
            body.append(cells)
        di = cols.index("date") if "date" in cols else None
        ni = cols.index("nit_date") if "nit_date" in cols else None
        order = _date_order([r[i] for r in body for i in (di, ni) if i is not None and i < len(r)])
        for seq, cells in enumerate(body, 1):
            rec = {k: (cells[i] if i < len(cells) else None) for i, k in enumerate(cols) if k}
            text = " ".join(cells)
            details = rec.get("details") or ""
            work = rec.get("work") or text
            # The Tender No cell is sometimes the whole notice ("TENDER NO.
            # ... TENDER ID: ... TENDER DESCRIPTION: ...") and sometimes a
            # bare short name ("ECV-03"), kept as printed.
            short = rec.get("ref_no") if len(rec.get("ref_no") or "") <= 40 else None
            ref = ref_no(rec.get("ref_no")) or ref_no(work) or short or ref_no(text)
            tid = TENDER_ID.search(text)
            value_raw = rec.get("value") or details or None
            # The oldest table puts amount and date in one cell:
            # "Amount: Rs. 173.31 Cr. Date:25-01-2010 ..."
            when = rec.get("date")
            if not when and details:
                m = re.search(r"Date\s*:?\s*(\d{1,2}[-/.]\d{1,2}[-/.]\d{4})", details, re.I)
                when = m.group(1).replace(".", "-") if m else None
            key = hashlib.sha1(f"{page}\0{caption}\0{text}".encode()).hexdigest()
            out.append({
                "row_key": key, "page": page, "caption": caption, "seq": seq,
                "department": rec.get("department"), "ref_no": ref, "ref_key": ref_key(ref),
                "tender_id": tid.group(1) if tid else None, "work": work,
                "nit_date": _dmy(rec.get("nit_date"), order), "mode": rec.get("mode"),
                "contractor": rec.get("contractor"), "value_raw": value_raw,
                "value_num": _money(value_raw),
                "awarded_date": _dmy(when, order if rec.get("date") else "dmy"),
                "date_raw": when, "table_no": table_no, "cells": dict(zip(header, cells)),
            })
    return out


def unescape(text: str | None) -> str | None:
    return clean_ws(htmllib.unescape(text)) if text else None


# ---------------------------------------------------------------------------
# Fetching and storing

DOC_BUDGET_MB = 400          # a day's website PDFs; the rest wait for tomorrow
MIN_FREE_MB_FOR_DOCS = 20_000


def _get(session, url: str, **kw):
    r = session.get(url, timeout=60, **kw)
    r.raise_for_status()
    return r


def _session(cfg):
    import requests
    s = requests.Session()
    s.headers["User-Agent"] = cfg.scrape["user_agent"]
    return s


def posts(session) -> tuple[list[dict], list[dict]]:
    """Every NIT post, with its department and section, from the REST API."""
    terms = {}
    for tax, section in SECTIONS.items():
        for t in _get(session, f"{API}/{tax}", params={"per_page": 100}).json():
            terms[(tax, t["id"])] = {"section": section, "department": unescape(t["name"]),
                                     "link": t["link"], "count": t["count"]}
    out, page = [], 1
    while page <= 20:
        r = session.get(f"{API}/nit", params={"per_page": 100, "page": page}, timeout=60)
        if r.status_code == 400:      # past the last page
            break
        r.raise_for_status()
        batch = r.json()
        for p in batch:
            dep = next((terms[(tax, i)] for tax in SECTIONS for i in p.get(tax) or []
                        if (tax, i) in terms), None)
            out.append({"post_id": p["id"], "title": unescape(p["title"]["rendered"]),
                        "wp_date": p["date"], "wp_modified": p["modified"], "link": p["link"],
                        "section": dep["section"] if dep else None,
                        "department": dep["department"] if dep else None})
        if page >= int(r.headers.get("X-WP-TotalPages", 1)):
            break
        page += 1
    return out, [t for t in terms.values() if t["count"]]


def store_nits(conn, rows: list[dict], cards: dict[int, dict], *, now: str) -> int:
    ensure(conn)
    for p in rows:
        card = cards.get(p["post_id"], {})
        title = card.get("title") or p["title"]
        ref = ref_no(title) or ref_no(p["title"])
        conn.execute(
            "INSERT INTO cmrl_nit (post_id, section, department, title, ref_no, ref_key,"
            " published_date, closing_at, wp_date, wp_modified, link, first_seen_at, last_seen_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(post_id) DO UPDATE SET"
            " section=excluded.section, department=excluded.department, title=excluded.title,"
            " ref_no=excluded.ref_no, ref_key=excluded.ref_key,"
            " published_date=coalesce(excluded.published_date, cmrl_nit.published_date),"
            " closing_at=coalesce(excluded.closing_at, cmrl_nit.closing_at),"
            " wp_date=excluded.wp_date, wp_modified=excluded.wp_modified, link=excluded.link,"
            " last_seen_at=excluded.last_seen_at, gone_at=NULL",
            (p["post_id"], p["section"], p["department"], title, ref, ref_key(ref),
             card.get("published_date"), card.get("closing_at"), p["wp_date"],
             p["wp_modified"], p["link"], now, now))
        for d in card.get("docs", []):
            conn.execute(
                "INSERT INTO cmrl_nit_docs (post_id, url, kind, label, seq, first_seen_at)"
                " VALUES (?,?,?,?,?,?) ON CONFLICT(post_id, url) DO UPDATE SET"
                " kind=excluded.kind, label=excluded.label, seq=excluded.seq",
                (p["post_id"], d["url"], d["kind"], d["label"], d["seq"], now))
    # Taken down by the website: kept, and marked.
    conn.execute("UPDATE cmrl_nit SET gone_at=? WHERE last_seen_at < ? AND gone_at IS NULL",
                 (now, now))
    conn.commit()
    return len(rows)


def store_awards(conn, rows: list[dict], *, now: str) -> int:
    import json
    ensure(conn)
    for r in rows:
        conn.execute(
            "INSERT INTO cmrl_awards (row_key, page, caption, table_no, seq, department, ref_no, ref_key,"
            " tender_id, work, nit_date, mode, contractor, value_raw, value_num, awarded_date,"
            " date_raw, raw_json, first_seen_at, last_seen_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(row_key) DO UPDATE SET"
            # The parsed fields are derived from the printed cells (raw_json),
            # so a better parser rewrites them; the row and its text stay.
            " seq=excluded.seq, table_no=excluded.table_no, department=excluded.department,"
            " ref_no=excluded.ref_no, ref_key=excluded.ref_key,"
            " tender_id=coalesce(excluded.tender_id, cmrl_awards.tender_id),"
            " work=excluded.work, nit_date=excluded.nit_date, mode=excluded.mode,"
            " contractor=excluded.contractor, value_num=excluded.value_num,"
            " awarded_date=excluded.awarded_date, date_raw=excluded.date_raw,"
            " last_seen_at=excluded.last_seen_at",
            (r["row_key"], r["page"], r["caption"], r["table_no"], r["seq"], r["department"], r["ref_no"],
             r["ref_key"], r["tender_id"], r["work"], r["nit_date"], r["mode"], r["contractor"],
             r["value_raw"], r["value_num"], r["awarded_date"], r["date_raw"],
             json.dumps(r["cells"], ensure_ascii=False), now, now))
    conn.commit()
    return len(rows)


def link_tenders(conn) -> int:
    """Match website notices and awards to CPPP tenders by reference number,
    exactly as both print it once spaces and case are set aside."""
    refs = {}
    for tid, ref in conn.execute(
            "SELECT tender_id, reference_number FROM tenders WHERE source='cppp'"
            " AND reference_number IS NOT NULL"):
        refs.setdefault(ref_key(ref), tid)
    n = 0
    for table, key in (("cmrl_nit", "post_id"), ("cmrl_awards", "row_key")):
        for k, rk, have in conn.execute(f"SELECT {key}, ref_key, tender_id FROM {table}").fetchall():
            tid = refs.get(rk)
            if tid and tid != have and not (table == "cmrl_awards" and have):
                conn.execute(f"UPDATE {table} SET tender_id=? WHERE {key}=?", (tid, k))
                n += 1
    conn.commit()
    return n


def fetch_docs(conn, session, cfg, *, budget_mb: float = DOC_BUDGET_MB) -> dict:
    """Download the website's PDFs not yet held, into data/docs/cmrl/<post id>/.
    Everything under data/docs goes to R2 with the rest of the archive."""
    import shutil
    from pathlib import Path
    from urllib.parse import unquote, urlparse
    root = Path(cfg.docs_dir) / "cmrl"
    got = failed = 0
    spent = 0.0
    todo = conn.execute(
        "SELECT post_id, url FROM cmrl_nit_docs WHERE stored_path IS NULL"
        " AND (error IS NULL OR fetched_at < datetime('now','-7 days')) ORDER BY post_id DESC").fetchall()
    for post_id, url in todo:
        if spent > budget_mb or shutil.disk_usage(root.parent).free / 2**20 < MIN_FREE_MB_FOR_DOCS:
            break
        name = Path(unquote(urlparse(url).path)).name or "document"
        dest = root / str(post_id) / name
        try:
            r = session.get(url, timeout=120)
            r.raise_for_status()
            body = r.content
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(dest.suffix + ".part")
            tmp.write_bytes(body)
            tmp.replace(dest)
            _retry(conn, lambda: conn.execute(
                "UPDATE cmrl_nit_docs SET stored_path=?, sha256=?, size=?, fetched_at=?, error=NULL"
                " WHERE post_id=? AND url=?",
                (str(dest), hashlib.sha256(body).hexdigest(), len(body),
                 dt.datetime.now().isoformat(timespec="seconds"), post_id, url)))
            spent += len(body) / 2**20
            got += 1
        except Exception as exc:  # noqa: BLE001 - one document, not the run
            msg = str(exc)[:200]
            _retry(conn, lambda: conn.execute(
                "UPDATE cmrl_nit_docs SET error=?, fetched_at=? WHERE post_id=? AND url=?",
                (msg, dt.datetime.now().isoformat(timespec="seconds"), post_id, url)))
            failed += 1
        time.sleep(1.0)
    return {"downloaded": got, "failed": failed, "mb": round(spent, 1), "queued": len(todo)}


def run() -> dict:
    from .config import load_config
    from .db import connect
    from .util import now_iso
    cfg = load_config()
    conn = connect(cfg.db_path)
    ensure(conn)
    s = _session(cfg)
    now = now_iso()
    rows, departments = posts(s)
    cards = {}
    for d in departments:
        time.sleep(1.0)
        for c in parse_nit_listing(_get(s, d["link"], params={"post_type": "nit"}).text):
            if c["post_id"]:
                cards[c["post_id"]] = c
    # The archive's other jobs write all day; each step retries a busy lock.
    out = {"posts": _retry(conn, lambda: store_nits(conn, rows, cards, now=now)),
           "cards": len(cards), "departments": len(departments)}
    awards = []
    for page in AWARD_PAGES:
        time.sleep(1.0)
        awards += parse_awards(_get(s, SITE + page).text, page)
    out["awards"] = _retry(conn, lambda: store_awards(conn, awards, now=now))
    out["linked"] = _retry(conn, lambda: link_tenders(conn))
    out["docs"] = fetch_docs(conn, s, cfg)
    log.info("cmrl: %s", out)
    return out
