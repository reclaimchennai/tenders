"""Purchases a department makes year after year, and what they cost each time.

The same department buys the same thing every year: bicycles for Class 11,
bleaching powder, transformer oil, street-light tape. Read one tender at a
time and a price rise is invisible; read the series and it is the first thing
you see. This module finds those series, reads the rate each bidder quoted for
each item, and notes what changed in the conditions between one year and the
next, because a price that rose because the item grew (a helmet and a water
bottle added to each bicycle) is a different story from one that simply rose.

Three layers, kept apart so a reader always knows which one a number is:

* **Detected series.** Tenders from one buying office whose titles share most
  of their distinctive words, in three or more years. Automatic, so it can
  group loosely; the page says so.
* **Item rates** from the portal's own BOQ Comparative Chart (the item-wise
  sheet): every bidder's rate per item, with and without tax, and its rank.
* **Curated series** (series_curated.py) for purchases worth getting exactly
  right: membership fixed by hand, and prices from the purchase orders the
  department published, each with the document it came from.

Derived data in its own tables (created here, not in db.SCHEMA, so adding them
needs no migration snapshot of the whole database).
"""

from __future__ import annotations

import collections
import hashlib
import json
import logging
import math
import re
from pathlib import Path

log = logging.getLogger("series")

SCHEMA = """
CREATE TABLE IF NOT EXISTS tender_item_rates (
    tender_id     TEXT NOT NULL,
    item_code     TEXT NOT NULL,
    item          TEXT,
    qty           REAL,
    unit          TEXT,
    bidder        TEXT NOT NULL,
    rate_wo_tax   REAL,
    tax           REAL,
    rate_with_tax REAL,
    rank          TEXT,
    source_doc_id INTEGER,
    PRIMARY KEY (tender_id, item_code, bidder)
);
CREATE TABLE IF NOT EXISTS tender_item_rates_read (
    tender_id  TEXT PRIMARY KEY,
    doc_id     INTEGER,
    read_at    TEXT NOT NULL,
    items      INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS tender_item_rates_refetch (
    tender_id TEXT PRIMARY KEY,
    at        TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS tender_series (
    series_id  TEXT PRIMARY KEY,
    org        TEXT,
    label      TEXT,
    n_years    INTEGER,
    n_tenders  INTEGER,
    first_fy   INTEGER,
    last_fy    INTEGER,
    n_priced   INTEGER,
    curated    INTEGER NOT NULL DEFAULT 0,
    built_at   TEXT
);
CREATE TABLE IF NOT EXISTS tender_series_members (
    series_id TEXT NOT NULL,
    tender_id TEXT NOT NULL,
    fy        INTEGER,
    PRIMARY KEY (series_id, tender_id)
);
CREATE INDEX IF NOT EXISTS idx_series_members_tender ON tender_series_members(tender_id);
"""


def ensure(conn) -> None:
    conn.executescript(SCHEMA)


# ---------------------------------------------------------------------------
# Item rates from the BOQ Comparative Chart
# ---------------------------------------------------------------------------

def _num(v) -> float | None:
    try:
        return float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return None


_BID_ID_TAIL = re.compile(r"\s*\(?\s*(?:BID\s*ID\s*)?-\s*\d+\s*\)?\s*$", re.I)


def parse_itemwise(path, amounts: dict | None = None, estimate: float | None = None) -> list[dict]:
    """Every bidder's rate for every item, from the chart's
    "ItemwiseComparativeStatement" sheet.

    One row per item and bidder: the first row of an item carries the item's
    serial, description, code, unit and quantity; the rows below it carry only
    the next bidder. Present in every chart format seen (2024 to 2026), unlike
    the "BOQ Summary" sheet, which the 2025 and 2026 charts do not have.
    """
    import openpyxl

    wb = openpyxl.load_workbook(path, data_only=True)  # not read_only: see stage_summary
    try:
        ws = next((w for w in wb.worksheets if "itemwise" in (w.title or "").lower()), None)
        known = dict(amounts or {})
        known.update(_summary_amounts(wb))
        if ws is None:
            boq = _parse_boq_sheets(wb)
            _unit_rates(boq, known, estimate)
            return boq
        header = None
        out, cur = [], None
        for row in ws.iter_rows(values_only=True):
            cells = ["" if c is None else str(c).strip() for c in row]
            if header is None:
                if "Bidder Name" in cells and "Rate With Tax" in cells:
                    header = {name: i for i, name in enumerate(cells) if name}
                continue
            def get(name, cells=cells):
                i = header.get(name)
                return cells[i] if i is not None and i < len(cells) else ""
            bidder = get("Bidder Name")
            if not bidder:
                continue
            if get("Description of Work / Item(s)"):
                if _TOTAL_ROW.match(get("Description of Work / Item(s)")):
                    cur = None
                    continue
                cur = {"item_code": get("Item Code") or get("Sl.No"),
                       "item": get("Description of Work / Item(s)"),
                       "qty": _num(get("No.of Qty")), "unit": get("Units") or None}
            if cur is None:
                continue
            bid = re.search(r"BID\s*ID\s*-\s*(\d+)", bidder, re.I)
            out.append(dict(cur,
                            bid_number=bid.group(1) if bid else None,
                            bidder=_BID_ID_TAIL.sub("", bidder).strip(),
                            rate_wo_tax=_num(get("Rate Without Tax")),
                            tax=_num(get("Tax/Duties (INR)")),
                            rate_with_tax=_num(get("Rate With Tax")),
                            rank=(get("Bid Rank") or None)))
        _unit_rates(out, known, estimate)
        return out
    finally:
        wb.close()


def _parse_boq_sheets(wb) -> list[dict]:
    """The older chart format (before the item-wise sheet): each "BoQ" sheet
    has one column pair per bidder under its name, either Rate / Amount
    (no tax split) or Rate Without Tax / Rate With Tax. Ranks are by rate,
    per item. "L1 ..." summary columns are skipped."""
    out = []
    for ws in wb.worksheets:
        if not (ws.title or "").lower().startswith("boq") or "summary" in ws.title.lower():
            continue
        rows = [["" if c is None else str(c).strip() for c in r] for r in ws.iter_rows(values_only=True)]
        h = next((i for i, r in enumerate(rows) if "Description of Work / Item(s)" in r), None)
        if h is None or h + 1 >= len(rows):
            continue
        head, sub = rows[h], rows[h + 1]
        col = {name: i for i, name in enumerate(head) if name}
        bidders = []
        for i, name in enumerate(head):
            if not name or name in ("Sl.No", "Description of Work / Item(s)", "No.of Qty", "Units",
                                    "Item Code", "Estimated Rate") or name.upper().startswith("L1"):
                continue
            a = sub[i] if i < len(sub) else ""
            b = sub[i + 1] if i + 1 < len(sub) else ""
            if a.lower().startswith("rate"):
                bid = re.search(r"BID\s*ID\s*-\s*(\d+)", name, re.I)
                clean = re.sub(r"\s*\(GSTN[^)]*\)", "", _BID_ID_TAIL.sub("", name)).strip()
                bidders.append((i, clean, bid.group(1) if bid else None,
                                "with" if "with tax" in b.lower() else ("wo" if "without" in a.lower() else "rate")))
        sheet_rows = []
        for r in rows[h + 2:]:
            if not r or not r[0]:
                continue
            qty = _num(r[col["No.of Qty"]]) if "No.of Qty" in col and col["No.of Qty"] < len(r) else None
            if qty is None:
                continue   # a heading row ("1.00 BICYCLES")
            desc = r[col["Description of Work / Item(s)"]] if col["Description of Work / Item(s)"] < len(r) else ""
            if _TOTAL_ROW.match(desc):
                continue
            code = (r[col["Item Code"]] if "Item Code" in col and col["Item Code"] < len(r) else "") or r[0]
            quotes = []
            for i, name, bid, kind in bidders:
                first = _num(r[i]) if i < len(r) else None
                second = _num(r[i + 1]) if i + 1 < len(r) else None
                if first is None:
                    continue
                if kind == "with":
                    wo, w = first, second
                else:
                    # Rate / Amount: the rate is the bid; whether it includes
                    # tax is not stated in this format.
                    wo, w = None, first
                quotes.append({"item_code": code, "item": desc, "qty": qty,
                               "unit": r[col["Units"]] if "Units" in col and col["Units"] < len(r) else None,
                               "bid_number": bid, "bidder": name, "rate_wo_tax": wo,
                               "tax": (w - wo) if (w is not None and wo is not None) else None,
                               "rate_with_tax": w, "rank": None})
            sheet_rows += quotes
        by_item = collections.defaultdict(list)
        for q in sheet_rows:
            by_item[q["item_code"]].append(q)
        for quotes in by_item.values():
            for k, q in enumerate(sorted(quotes, key=lambda q: (q["rate_with_tax"] is None, q["rate_with_tax"] or 0)), 1):
                q["rank"] = f"L{k}"
        out += sheet_rows
    return out


def _summary_amounts(wb) -> dict:
    """Bid amount per bid number from the chart's own "BOQ Summary" sheet."""
    out = {}
    ws = next((w for w in wb.worksheets if "summary" in (w.title or "").lower()), None)
    if ws is None:
        return out
    for row in ws.iter_rows(values_only=True):
        cells = ["" if c is None else str(c) for c in row]
        name = next((c for c in cells if re.search(r"BID\s*ID\s*-\s*\d+", c, re.I)), None)
        if not name:
            continue
        nums = [_num(c) for c in cells if _num(c) is not None and c != name]
        amt = next((v for v in reversed(nums) if v and not float(v).is_integer() or (v and v > 50)), None)
        if amt:
            out[re.search(r"BID\s*ID\s*-\s*(\d+)", name, re.I).group(1)] = amt
    return out


# "TOTAL QUANTITY", "Grand Total": a sum row, not an item.
_TOTAL_ROW = re.compile(r"\s*(grand\s+|sub[\s-]*)?total\b", re.I)


def _mixed_columns(rows: list[dict]) -> None:
    """Some charts print the rate under "Rate Without Tax" and the line amount
    under "Rate With Tax": 2023_EB_402766_1 shows Rs 487.34 beside
    Rs 19,49,360 for 4,000 stay sets. A with-tax figure that is the without-tax
    one times the quantity (plus up to 35% tax) is an amount; it is divided
    back, and the tax recomputed."""
    for r in rows:
        wo, w, q = r["rate_wo_tax"], r["rate_with_tax"], r["qty"] or 1
        if wo and w and q > 1 and 0.95 <= w / (wo * q) <= 1.35:
            r["rate_with_tax"] = round(w / q, 4)
            r["tax"] = round(r["rate_with_tax"] - wo, 4)
            r["from_amount"] = True


def _unit_rates(rows: list[dict], amounts: dict, estimate: float | None = None) -> bool:
    """Some charts print the line amount (rate x quantity) under "Rate":
    2025_EB_634898_1 shows Rs 1,42,380 under "Rate Without Tax" for 900 cross
    arms, Rs 158.20 each. The column heading cannot tell, and neither can the
    sheet's "Total in Figures", which is a plain column sum in some charts
    and so matched either reading (a first version divided correct rates of
    Rs 341 down to Rs 0.09).

    With several items the bid amount can tell: from the chart's BOQ Summary
    or the portal's summary page. If each bidder's values sum to its bid
    amount they are amounts and are divided by quantity; if value x quantity
    does, they are rates.

    With one item it cannot: the portal's "bid amount" for a one-item BOQ is
    sometimes the line total (Rs 1,68,008 for those 900 arms) and sometimes
    the unit rate (Rs 552.24 for 2,000 arms in 2024_EB_512986_1), so it
    matches the value either way. The same holds for a several-item tender
    in which each bidder quoted one item. There the tender's estimate decides
    (its published value, or 100 x EMD; see _reading). Returns whether it
    converted."""
    _mixed_columns(rows)
    if all((r["qty"] or 1) == 1 for r in rows):
        return False
    per_bid = collections.defaultdict(list)
    for r in rows:
        if r["rate_with_tax"] is not None:
            per_bid[r.get("bid_number") or r["bidder"]].append(r)
    # Only a bidder who quoted two or more items can tell a sum of rates
    # from a sum of amounts; with one row the two readings coincide.
    several = {b: rs for b, rs in per_bid.items() if len(rs) > 1 and b in (amounts or {})}
    if several:
        near = lambda a, b: abs(a - b) <= max(1.0, 0.002 * b)  # noqa: E731
        plain = {b: sum(r["rate_with_tax"] for r in rs) for b, rs in several.items()}
        scaled = {b: sum(r["rate_with_tax"] * (r["qty"] or 1) for r in rs) for b, rs in several.items()}
        if all(near(plain[b], amounts[b]) for b in several) and not all(near(scaled[b], amounts[b]) for b in several):
            _divide(rows)
            return True
        return False
    if _reading(rows, estimate, ("printed", "amount")) is None:
        return False
    _divide(rows)
    return True


def _l1_total(rows: list[dict], reading: str) -> float:
    """Sum over items of the lowest quote x quantity, each value read as
    printed, as a line amount (divided by quantity), or as a value already
    divided once too often (multiplied back)."""
    low = {}
    for r in rows:
        v = r["rate_with_tax"]
        if not v:
            continue
        q = r["qty"] or 1
        unit = {"printed": v, "amount": v / q, "divided": v * q}[reading]
        if r["item_code"] not in low or unit < low[r["item_code"]][0]:
            low[r["item_code"]] = (unit, q)
    return sum(u * q for u, q in low.values())


def _reading(rows: list[dict], estimate: float | None, readings: tuple) -> str | None:
    """Of the readings (see _l1_total), the one whose L1 total is nearest the estimate, if it
    is not the first and lands within 4x of it while the first does not.
    100 x EMD is a bound, not the value, and a reading far from the estimate
    either way proves nothing. When the first is absurd (over 1,000x: Rs 23.8
    lakh a stay set, a Rs 1,190 crore tender on a Rs 3,000 EMD), within 10x
    will do."""
    if not estimate or not any(r["rate_with_tax"] for r in rows):
        return None
    totals = {k: _l1_total(rows, k) for k in readings}
    if min(totals.values()) <= 0:
        return None
    off = {k: abs(math.log(totals[k] / estimate)) for k in readings}
    best = min(off, key=off.get)
    first = off[readings[0]]
    reach = math.log(10) if first > math.log(1000) else math.log(4)
    if best == readings[0] or off[best] > reach or first <= math.log(4):
        return None
    return best


def _divide(rows: list[dict]) -> None:
    for r in rows:
        q = r["qty"] or 1
        for k in ("rate_wo_tax", "tax", "rate_with_tax"):
            if r[k] is not None:
                r[k] = round(r[k] / q, 4)
        r["from_amount"] = True


def _estimate(conn, tender_id: str) -> float | None:
    """The tender's published value, or 100 x EMD (Rule 14(1)). A published
    value under Rs 25,000 is a placeholder, not an estimate: "400" for 20
    guide rollers quoted at Rs 360 to Rs 1,100 each (2019_TNCSF_126331_1)."""
    from .util import parse_money
    row = conn.execute("SELECT tender_value_num, emd_raw FROM tenders WHERE tender_id=?",
                       (tender_id,)).fetchone()
    if not row:
        return None
    if row[0] and row[0] >= 25000:
        return row[0]
    try:
        emd = parse_money(str(row[1])) if row[1] else None
    except Exception:  # noqa: BLE001
        emd = None
    return emd * 100 if emd and emd * 100 >= 25000 else None


def bidder_totals(rows: list[dict]) -> list[dict]:
    """Rank bidders by their total (rate with tax x quantity) across items, for
    charts that have no "BOQ Summary" sheet to say so. Only bidders who quoted
    every item are ranked: a partial quote's total is not comparable."""
    items = {r["item_code"] for r in rows}
    tot = collections.defaultdict(float)
    quoted = collections.defaultdict(set)
    bid_no = {}
    for r in rows:
        bid_no.setdefault(r["bidder"], r.get("bid_number"))
        if r["rate_with_tax"] is None:
            continue
        tot[r["bidder"]] += r["rate_with_tax"] * (r["qty"] or 1)
        quoted[r["bidder"]].add(r["item_code"])
    full = sorted((v, b) for b, v in tot.items() if quoted[b] == items)
    return [{"bidder": b, "bid_number": bid_no.get(b), "value_num": round(v, 2), "rank": f"L{i}"}
            for i, (v, b) in enumerate(full, 1)]


def _bid_amounts(conn, tender_id: str) -> dict:
    """Bid amount per bid number as the portal's summary page states it."""
    return {b: v for b, v in conn.execute(
        "SELECT bid_number, value_num FROM tender_bids WHERE tender_id=? AND value_num > 0",
        (tender_id,))}


def chart_documents(conn, tender_id: str) -> list[tuple[int, str]]:
    """The tender's comparative-chart workbooks still on disk, newest first."""
    rows = conn.execute(
        # "+status": without it the planner reads idx_docs_status, millions
        # of captured rows, for every tender, instead of this tender's few.
        "SELECT id, stored_path FROM documents WHERE tender_id=?"
        " AND filename LIKE 'BOQ Comparative Chart%' AND +status='captured'"
        " AND stored_path IS NOT NULL ORDER BY id DESC", (tender_id,)).fetchall()
    return [(i, p) for i, p in rows if p and Path(p).exists()]


def read_item_rates(conn, tender_id: str, *, now: str) -> int:
    """Parse the newest chart on disk into tender_item_rates. Returns items read."""
    if not _has(conn, "tender_item_rates"):
        ensure(conn)
    for doc_id, path in chart_documents(conn, tender_id):
        try:
            rows = parse_itemwise(path, _bid_amounts(conn, tender_id), _estimate(conn, tender_id))
        except Exception as exc:  # noqa: BLE001 - one bad workbook, not the run
            log.warning("item rates for %s (doc %s): %s", tender_id, doc_id, exc)
            continue
        if not rows:
            continue
        conn.execute("DELETE FROM tender_item_rates WHERE tender_id=?", (tender_id,))
        conn.executemany(
            "INSERT OR REPLACE INTO tender_item_rates (tender_id, item_code, item, qty, unit,"
            " bidder, rate_wo_tax, tax, rate_with_tax, rank, source_doc_id)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            [(tender_id, r["item_code"], r["item"], r["qty"], r["unit"], r["bidder"],
              r["rate_wo_tax"], r["tax"], r["rate_with_tax"], r["rank"], doc_id) for r in rows])
        n = len({r["item_code"] for r in rows})
        conn.execute("INSERT OR REPLACE INTO tender_item_rates_read VALUES (?,?,?,?)",
                     (tender_id, doc_id, now, n))
        return n
    return 0


# ---------------------------------------------------------------------------
# Detecting series
# ---------------------------------------------------------------------------

# Words that say how something is bought, not what is bought.
_STOP = set("""a an and the of for to in on at by with from as is be or its this that these those
procurement procure supply supplying supplied purchase purchasing purchased tender tenders
retender fixing rate rates contract contracts year years yearly annual along etc nos no number
item items various required requirement requirements providing provide provision work works dept
department office district state tamil nadu govt government corporation limited ltd
financial period during one two three new name enq enquiry ref reference schedule nit""".split())

_FY_IN_TEXT = re.compile(r"\b(20\d\d)\s*[-–/]\s*(\d{2}|20\d\d)\b")


def tokens(text: str | None) -> frozenset:
    s = (text or "").lower()
    s = re.sub(r"\b(19|20)\d\d(\s*[-/–]\s*\d{2,4})?\b", " ", s)
    s = re.sub(r"[^a-z ]+", " ", s)
    return frozenset(w for w in s.split() if len(w) > 2 and w not in _STOP)


def fiscal_year(title: str | None, work: str | None, published: str | None) -> int | None:
    """The year a purchase is *for*: "for the year 2024-25" when the title says
    so (the 2024-25 bicycles were tendered in March 2024), else the April-March
    year of publication."""
    for text in (work, title):
        m = _FY_IN_TEXT.search(text or "")
        if m:
            a, b = int(m.group(1)), m.group(2)
            b = int(b) if len(b) == 4 else int(str(a)[:2] + b)
            if b in (a + 1, a):
                return a
    if not published:
        return None
    y, mo = int(published[:4]), int(published[5:7])
    return y if mo >= 4 else y - 1


SIMILARITY = 0.6
MIN_YEARS = 3


def detect(rows) -> list[dict]:
    """Group (tender_id, org, title, work, published) rows into annual series.

    Seeded, not chained: a tender joins a series only if it shares most of its
    distinctive words with that series' first tender. Chaining (A like B, B
    like C) merged 9,815 Department of Sugar tenders into one "lighting
    materials" series in the first trial. A series must span MIN_YEARS years
    and average no more than three tenders a year, or it is a category, not a
    recurring purchase.
    """
    by_org = collections.defaultdict(list)
    for tid, org, title, work, pub in rows:
        tk = tokens(work)
        if len(tk) < 2:
            tk = tk | tokens(title)
        if len(tk) < 2:
            continue
        fy = fiscal_year(title, work, pub)
        if fy is None:
            continue
        by_org[org or ""].append((tid, tk, fy, title or work or tid))
    out = []
    for org, items in by_org.items():
        clusters: list[tuple[frozenset, list]] = []
        index = collections.defaultdict(list)
        for tid, tk, fy, label in sorted(items, key=lambda x: (x[2], x[0])):
            cand = collections.Counter()
            for w in tk:
                for ci in index[w]:
                    cand[ci] += 1
            best = None
            for ci, n in cand.most_common(20):
                seed = clusters[ci][0]
                sim = n / max(len(tk), len(seed))
                if n >= 2 and sim >= SIMILARITY and (best is None or sim > best[1]):
                    best = (ci, sim)
            if best:
                clusters[best[0]][1].append((tid, fy, label))
            else:
                clusters.append((tk, [(tid, fy, label)]))
                for w in tk:
                    index[w].append(len(clusters) - 1)
        for seed, members in clusters:
            years = {fy for _, fy, _ in members}
            if len(years) >= MIN_YEARS and len(members) <= 3 * len(years):
                sid = "s-" + hashlib.sha1((org + "|" + " ".join(sorted(seed))).encode()).hexdigest()[:12]
                out.append({"series_id": sid, "org": org, "members": members,
                            "label": members[-1][2], "years": sorted(years)})
    return out


def build(conn, *, now: str, categories=("Goods", "Services")) -> dict:
    """Rebuild tender_series from the archive plus the curated series."""
    from .series_curated import CURATED

    ensure(conn)
    q = ("SELECT tender_id, organisation_chain, title, work_description, published_date"
         " FROM tenders WHERE published_date IS NOT NULL AND tender_category IN (%s)"
         % ",".join("?" * len(categories)))
    found = detect(conn.execute(q, categories).fetchall())
    curated_ids = {tid for c in CURATED for tid in c["members"]}
    priced = {r[0] for r in conn.execute("SELECT tender_id FROM tender_item_rates_read WHERE items > 0")}
    with conn:
        conn.execute("DELETE FROM tender_series")
        conn.execute("DELETE FROM tender_series_members")
        for s in found:
            members = [m for m in s["members"] if m[0] not in curated_ids]
            years = {fy for _, fy, _ in members}
            if len(years) < MIN_YEARS:
                continue
            conn.execute("INSERT INTO tender_series VALUES (?,?,?,?,?,?,?,?,0,?)",
                         (s["series_id"], s["org"], s["label"], len(years), len(members),
                          min(years), max(years), sum(1 for m in members if m[0] in priced), now))
            conn.executemany("INSERT INTO tender_series_members VALUES (?,?,?)",
                             [(s["series_id"], tid, fy) for tid, fy, _ in members])
        for c in CURATED:
            years = set(c["members"].values())
            conn.execute("INSERT INTO tender_series VALUES (?,?,?,?,?,?,?,?,1,?)",
                         (c["series_id"], c["org"], c["label"], len(years), len(c["members"]),
                          min(years), max(years),
                          sum(1 for t in c["members"] if t in priced), now))
            conn.executemany("INSERT INTO tender_series_members VALUES (?,?,?)",
                             [(c["series_id"], tid, fy) for tid, fy in c["members"].items()])
    return {"detected": len(found), "curated": len(CURATED)}


def _retry(conn, fn, *, tries: int = 5):
    """Run one short write, retrying on a lock. The stage sweep and the
    scrapers write all day; one busy moment must not lose a daily run."""
    import sqlite3
    import time
    for i in range(tries):
        try:
            out = fn()
            conn.commit()
            return out
        except sqlite3.OperationalError as exc:
            conn.rollback()
            if "locked" not in str(exc) or i == tries - 1:
                raise
            time.sleep(2 + 3 * i)


def refresh_item_rates(conn, *, now: str, limit: int = 2000) -> dict:
    """Read item rates for series members that have a comparative chart on
    record which has not been read, or a newer one than was last read.

    Members with no chart are never selected, so the work is bounded by what
    there is to read; the first version walked every chartless member at a
    commit each and timed out at 1,124 of them with 3 read. Commits every 50.
    """
    _retry(conn, lambda: ensure(conn))
    # Two simple queries rather than one clever one: joined with the read
    # table, OR-ed and grouped, the planner walked every captured document
    # testing LIKE on millions of rows (10+ minutes of CPU, killed twice).
    charts = dict(conn.execute(
        "SELECT d.tender_id, max(d.id) FROM documents d"
        " WHERE d.tender_id IN (SELECT tender_id FROM tender_series_members)"
        " AND d.filename LIKE 'BOQ Comparative Chart%' AND d.status = 'captured'"
        " GROUP BY d.tender_id").fetchall())
    done = dict(conn.execute("SELECT tender_id, doc_id FROM tender_item_rates_read").fetchall())
    # Seen means "this chart was tried", file on disk or not, so a tender is
    # tried again only when a newer chart appears, or when run() has had the
    # stage sweep fetch it again (and cleared its row). Treating "tried, no
    # file" as unseen re-selected the same tenders on every run.
    todo = [t for t, doc in charts.items() if t not in done or (done[t] or 0) < doc][:limit]
    read = 0
    for i in range(0, len(todo), 50):
        batch = todo[i:i + 50]

        def some(batch=batch):
            n = 0
            for tid in batch:
                k = read_item_rates(conn, tid, now=now)
                if not k:
                    conn.execute("INSERT OR REPLACE INTO tender_item_rates_read"
                                 " VALUES (?,?,?,0)", (tid, charts[tid], now))
                n += bool(k)
            return n
        read += _retry(conn, some)
    return {"examined": len(todo), "read": read}


# ---------------------------------------------------------------------------
# One series, for the page
# ---------------------------------------------------------------------------

def _days_between(a: str | None, b: str | None) -> float | None:
    from datetime import datetime
    try:
        return (datetime.fromisoformat(b[:19]) - datetime.fromisoformat(a[:19])).total_seconds() / 86400
    except (TypeError, ValueError):
        return None


def _item_key(text: str, defs: list[dict]) -> str | None:
    for d in defs:
        if re.search(d["match"], text or "", re.I):
            return d["key"]
    return None


def payload(conn, series_id: str) -> dict | None:
    """Everything the chart and table need for one series."""
    from .series_curated import BY_ID
    from .util import parse_money

    ensure(conn)
    head = conn.execute("SELECT * FROM tender_series WHERE series_id=?", (series_id,)).fetchone()
    if head is None:
        return None
    head = dict(zip([d[0] for d in conn.execute("SELECT * FROM tender_series LIMIT 0").description], head))
    cur = BY_ID.get(series_id)
    members = conn.execute(
        "SELECT m.tender_id, m.fy, t.title, t.work_description, t.published_date, t.closing_date,"
        " t.tender_type, t.tender_value_num, t.awarded_at, t.award_value_num, t.cancelled_at,"
        " json_extract(t.raw_json, '$.\"EMD Amount in ₹\"'),"
        " json_extract(t.raw_json, '$.\"Bid Validity(Days)\"'),"
        " json_extract(t.raw_json, '$.\"Form Of Contract\"')"
        " FROM tender_series_members m JOIN tenders t ON t.tender_id = m.tender_id"
        " WHERE m.series_id=? ORDER BY m.fy, t.published_date", (series_id,)).fetchall()

    item_defs = cur["items"] if cur else None
    years = []
    for (tid, fy, title, work, pub, close, ttype, value, awarded, award_value, cancelled,
         emd, validity, form) in members:
        rates = conn.execute(
            "SELECT item_code, item, qty, unit, bidder, rate_wo_tax, tax, rate_with_tax, rank,"
            " source_doc_id FROM tender_item_rates WHERE tender_id=?", (tid,)).fetchall()
        items = {}
        for code, item, qty, unit, bidder, wo, tax, w, rank, doc in rates:
            # Curated series name their items; detected ones match items by
            # description, never by the portal's item code: "item1" was a
            # single-phase cross arm one year and a three-phase one the next.
            key = _item_key(item, item_defs) if item_defs else _desc_key(item)
            if key is None:
                continue
            it = items.setdefault(key, {"key": key, "item": item, "qty": qty, "unit": unit,
                                        "bids": [], "doc_id": doc})
            it["bids"].append({"bidder": bidder, "rate_wo_tax": wo, "tax": tax,
                               "rate_with_tax": w, "rank": rank})
        for it in items.values():
            it["bids"].sort(key=lambda b: (b["rate_with_tax"] is None, b["rate_with_tax"] or 0))
            l1 = it["bids"][0] if it["bids"] else None
            it["l1"] = l1
            pct = (100 * l1["tax"] / l1["rate_wo_tax"]
                   if l1 and l1["tax"] and l1["rate_wo_tax"] else None)
            # GST tops out at 28%. A larger "tax" means the chart's Without
            # Tax column held something else (Rs 74.52 beside Rs 488.52 for a
            # stay set, 2025_EB_517724_1); the with-tax bid still matches the
            # bid amount, so it stands and the split is not stated.
            it["tax_pct"] = round(pct, 1) if pct is not None and 0 <= pct <= 40 else None
        bidders = conn.execute(
            "SELECT bidder, status, value_num, rank FROM tender_bids WHERE tender_id=?",
            (tid,)).fetchall()
        corr = conn.execute(
            "SELECT count(*) FROM tender_corrigenda WHERE tender_id=? AND num>0",
            (tid,)).fetchone()[0] if _has(conn, "tender_corrigenda") else None
        years.append({
            "tender_id": tid, "fy": fy, "title": title, "work": work,
            "published": pub, "closing": close, "tender_type": ttype, "form": form,
            "window_days": round(_days_between(pub, close), 1) if _days_between(pub, close) else None,
            "emd": parse_money(emd) if emd and emd != "NA" else None,
            "validity": int(validity) if (validity or "").isdigit() else None,
            "value": value, "awarded": awarded, "award_value": award_value,
            "cancelled": cancelled, "n_bidders": len(bidders),
            # The lowest priced bid as a whole: what a series without item
            # rates can still plot. Quantities may differ year to year.
            "l1_value": min((b[2] for b in bidders if (b[2] or 0) > 0), default=None),
            "bidders": [b[0] for b in bidders], "corrigenda": corr,
            "items": items,
        })
    # Tenders in the same year sit side by side, not on one x: a line through
    # several tenders at one x was drawn as a vertical stroke.
    by_fy = collections.defaultdict(list)
    for y in years:
        by_fy[y["fy"]].append(y)
    for fy, ys in by_fy.items():
        for i, y in enumerate(ys):
            y["x"] = fy + ((i + 0.5) / len(ys) - 0.5) * 0.6 if len(ys) > 1 else fy
    out = {"series_id": series_id, "label": head["label"], "org": head["org"],
           "curated": bool(head["curated"]), "years": years,
           "item_defs": item_defs or _auto_item_defs(years)}
    if cur:
        out.update(note=cur.get("note"), points=cur.get("points", []),
                   quantities=cur.get("quantities", []), external=cur.get("external"),
                   curated_notes=cur.get("notes", {}),
                   breaks={str(k): v for k, v in (cur.get("breaks") or {}).items()})
    out["changes"] = condition_changes(years, out["item_defs"], out.get("curated_notes") or {})
    return out


def _has(conn, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone() is not None


def _desc_key(item: str | None) -> str:
    """Letters and digits only, without a leading "Supply of": "Supply of LT
    Single Phase Angle Cross Arm" is the same item as "LT Single Phase Angle
    Cross Arm" the year before."""
    text = re.sub(r"^\s*(supply|purchase|procurement)\s+(of\s+)?", "", (item or "").lower())
    return re.sub(r"[^a-z0-9]", "", text)[:80] or "item"


CHART_ITEMS = 4


def _auto_item_defs(years: list[dict]) -> list[dict]:
    """Items worth a line: those bought, under the same description, in at
    least two years; the most frequent CHART_ITEMS of them."""
    seen, label = collections.defaultdict(set), {}
    for y in years:
        for key, it in y["items"].items():
            seen[key].add(y["fy"])
            label.setdefault(key, " ".join((it["item"] or key).split())[:70])
    keep = sorted((k for k, fys in seen.items() if len(fys) >= 2),
                  key=lambda k: (-len(seen[k]), label[k]))[:CHART_ITEMS]
    return [{"key": k, "label": label[k]} for k in keep]


def _inr(v: float | None) -> str:
    """Indian digit grouping, via the site's own formatter (dashboard.py)."""
    if v is None:
        return "n/a"
    from .web.dashboard import _inr_exact
    return "Rs " + _inr_exact(round(v)).removesuffix(".00")


def _same(a: str | None, b: str | None) -> bool:
    """Equal once spacing, case and punctuation are ignored: the portal writes
    "GIRL BICYCLE (ONE)" one year and "GIRL BICYCLE ( ONE)" the next, and
    "Fixed-rate" for "Fixed Rate Contract"."""
    norm = lambda s: re.sub(r"[^a-z0-9]", "", (s or "").lower()).removesuffix("contract")  # noqa: E731
    return norm(a) == norm(b)


def condition_changes(years: list[dict], item_defs: list[dict], curated: dict) -> dict:
    """Plain-language notes on what changed from the previous year's tender:
    the item itself, the deposit, the bidding window, the tax share, who bid.
    Facts only; reasons come from the curated notes, which cite documents."""
    notes: dict[str, list[str]] = {}
    prev = None
    labels = {d["key"]: d.get("label", d["key"]) for d in item_defs}
    for y in years:
        out: list[str] = []
        if prev:
            for key, it in y["items"].items():
                was = prev["items"].get(key)
                if was and not _same(was["item"], it["item"]):
                    out.append(f"{labels.get(key, key)}: item changed from “{was['item']}”"
                               f" to “{it['item']}”.")
                if was and was.get("tax_pct") and it.get("tax_pct") and abs(was["tax_pct"] - it["tax_pct"]) >= 1:
                    out.append(f"{labels.get(key, key)}: tax in the L1 bid {it['tax_pct']:g}% of the"
                               f" pre-tax rate, against {was['tax_pct']:g}% the year before.")
            if y["emd"] and prev["emd"] and y["emd"] != prev["emd"]:
                out.append(f"Earnest money deposit {_inr(y['emd'])}, against {_inr(prev['emd'])}.")
            if y["window_days"] and prev["window_days"] and abs(y["window_days"] - prev["window_days"]) >= 3:
                out.append(f"Bidding window {y['window_days']:g} days, against {prev['window_days']:g}.")
            if y["validity"] and prev["validity"] and y["validity"] != prev["validity"]:
                out.append(f"Bid validity {y['validity']} days, against {prev['validity']}.")
            if y["form"] and prev["form"] and not _same(y["form"], prev["form"]):
                out.append(f"Form of contract {y['form']}, against {prev['form']}.")
            if y["tender_type"] and prev["tender_type"] and not _same(y["tender_type"], prev["tender_type"]):
                out.append(f"Tender type {y['tender_type']}, against {prev['tender_type']}.")
            new = sorted(set(y["bidders"]) - set(prev["bidders"]))
            gone = sorted(set(prev["bidders"]) - set(y["bidders"]))
            if y["bidders"] and prev["bidders"] and (new or gone):
                def names(xs):
                    return ", ".join(xs[:4]) + (f" and {len(xs) - 4} more" if len(xs) > 4 else "")
                bits = []
                if new:
                    bits.append("new bidder" + ("s" if len(new) > 1 else "") + ": " + names(new))
                if gone:
                    bits.append("did not bid this year: " + names(gone))
                out.append(f"{y['n_bidders']} bidders ({'; '.join(bits)}).")
        if y.get("corrigenda"):
            out.append(f"{y['corrigenda']} corrigend{'um' if y['corrigenda'] == 1 else 'a'} issued.")
        out += curated.get(y["tender_id"], [])
        notes[y["tender_id"]] = out
        prev = y
    return notes


def options(conn, limit: int = 400) -> list[dict]:
    """Series for the selector: curated first, then those with item rates in
    the most years, then the longest-running."""
    ensure(conn)
    rows = conn.execute(
        "SELECT series_id, label, org, n_years, n_tenders, first_fy, last_fy, n_priced, curated"
        " FROM tender_series ORDER BY curated DESC, n_priced DESC, n_years DESC, n_tenders DESC"
        " LIMIT ?", (limit,)).fetchall()
    return [dict(zip(("series_id", "label", "org", "n_years", "n_tenders", "first_fy",
                      "last_fy", "n_priced", "curated"), r)) for r in rows]


def series_for(conn, tender_id: str) -> str | None:
    try:
        row = conn.execute(
            "SELECT m.series_id FROM tender_series_members m JOIN tender_series s USING (series_id)"
            " WHERE m.tender_id=? ORDER BY s.curated DESC LIMIT 1", (tender_id,)).fetchone()
    except Exception:  # noqa: BLE001 - tables not built yet
        return None
    return row[0] if row else None


REFETCH_AFTER_DAYS = 90
REFETCH_MINUTES = 25


def fetch_chart_rates(conn, cfg, client, tender_id: str, *, now: str) -> int | None:
    """Fetch just the comparative chart from the portal and read its item
    rates; keep no file. Three requests (status page, summary page, chart),
    against roughly twenty for a full stage-document re-fetch. Returns items
    read, 0 if the chart had none, None if the portal no longer offers one.
    The documents row for the chart is the citation (source_doc_id)."""
    import tempfile

    from .gepnic import is_tntenders
    from .stage_summary import fetch_summary, parse_summary
    sp = conn.execute("SELECT COALESCE(work_item_id, sp_token) FROM tenders WHERE tender_id=?",
                      (tender_id,)).fetchone()
    if not sp or not sp[0]:
        return None
    if is_tntenders(cfg):
        # The JSON service (since 2026-12-06): summary, then the chart by its
        # document code.
        from .gepnic import (Api, PortalError, fetch_document, parsed_summary,
                             work_item_for)
        api = Api(client)
        try:
            wid = work_item_for(api, tender_id, sp[0])
            summary = parsed_summary(api.summary(wid), cfg.host) if wid else None
        except PortalError:
            return None
        doc = next((d for d in (summary or {}).get("documents") or []
                    if d["name"].lower().startswith("boq comparative chart")), None)
        if doc is None:
            return None
        try:
            content, _ctype = fetch_document(api, doc["href"])
        except PortalError:
            return None
    else:
        summary_html, _ = fetch_summary(client, cfg, sp[0])
        if not summary_html:
            return None
        doc = next((d for d in parse_summary(summary_html).get("documents") or []
                    if d["name"].lower().startswith("boq comparative chart")), None)
        if doc is None:
            return None
        href = doc["href"]
        content = client.get(href if href.startswith("http") else cfg.host + href).content
    if not content or not content.startswith(b"PK"):
        return None
    doc_row = conn.execute(
        "SELECT max(id) FROM documents WHERE tender_id=? AND filename LIKE 'BOQ Comparative Chart%'",
        (tender_id,)).fetchone()
    with tempfile.NamedTemporaryFile(suffix=".xlsx") as f:
        f.write(content)
        f.flush()
        rows = parse_itemwise(f.name, _bid_amounts(conn, tender_id), _estimate(conn, tender_id))
    def write():
        conn.execute("DELETE FROM tender_item_rates WHERE tender_id=?", (tender_id,))
        conn.executemany(
            "INSERT OR REPLACE INTO tender_item_rates (tender_id, item_code, item, qty, unit,"
            " bidder, rate_wo_tax, tax, rate_with_tax, rank, source_doc_id)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            [(tender_id, r["item_code"], r["item"], r["qty"], r["unit"], r["bidder"],
              r["rate_wo_tax"], r["tax"], r["rate_with_tax"], r["rank"], doc_row[0]) for r in rows])
        n = len({r["item_code"] for r in rows})
        conn.execute("INSERT OR REPLACE INTO tender_item_rates_read VALUES (?,?,?,?)",
                     (tender_id, doc_row[0], now, n))
        conn.execute("INSERT OR REPLACE INTO tender_item_rates_refetch VALUES (?,?)", (tender_id, now))
        return n
    return _retry(conn, write)


def _refetch_candidates(conn, n: int) -> list[str]:
    """Series members whose chart is on record but was never read with rates,
    curated and longest series first, skipping any re-fetched in the last
    REFETCH_AFTER_DAYS: a chart the portal no longer serves would otherwise
    be asked for every day, forever."""
    charts = {r[0] for r in conn.execute(
        "SELECT DISTINCT d.tender_id FROM documents d"
        " WHERE d.tender_id IN (SELECT tender_id FROM tender_series_members)"
        " AND d.filename LIKE 'BOQ Comparative Chart%'")}
    priced = {r[0] for r in conn.execute("SELECT tender_id FROM tender_item_rates_read WHERE items > 0")}
    recent = {r[0] for r in conn.execute(
        "SELECT tender_id FROM tender_item_rates_refetch WHERE at > datetime('now', ?)",
        (f"-{REFETCH_AFTER_DAYS} days",))}
    rank = {}
    for tid, curated, years in conn.execute(
            "SELECT m.tender_id, s.curated, s.n_years FROM tender_series_members m"
            " JOIN tender_series s USING (series_id)"):
        rank[tid] = max(rank.get(tid, (0, 0)), (curated, years))
    todo = [t for t in charts if t not in priced and t not in recent]
    todo.sort(key=lambda t: rank.get(t, (0, 0)), reverse=True)
    return todo[:n]


def run(db_path=None, *, refetch: int = 600, progress=None) -> dict:
    """The daily job: rebuild series, fetch released comparative charts again
    (chart only, REFETCH_MINUTES at most), read item rates, rebuild."""
    from .config import load_config
    from .db import connect, init_db
    from .util import now_iso

    _p = progress or (lambda m: log.info("%s", m))
    cfg = load_config()
    db_path = db_path or cfg.db_path
    init_db(db_path)
    conn = connect(db_path)
    try:
        stats = {"build": _retry(conn, lambda: build(conn, now=now_iso()))}
        # Charts released from disk, fetched again from the portal (chart
        # only), within a time budget so the run always finishes.
        import time as _time
        from .http_client import HttpClient
        missing = _refetch_candidates(conn, refetch)
        # One request a second, beside the stage sweep's sixteen.
        client = HttpClient(cfg, min_interval=1.0, jitter=0.3, backfill=True)
        deadline = _time.monotonic() + REFETCH_MINUTES * 60
        fetched = got = 0
        for tid in missing:
            if _time.monotonic() > deadline:
                break
            try:
                n = fetch_chart_rates(conn, cfg, client, tid, now=now_iso())
            except Exception as exc:  # noqa: BLE001 - one tender, not the run
                log.warning("chart for %s: %s", tid, exc)
                n = None
            if n is None:
                _retry(conn, lambda tid=tid: conn.execute(
                    "INSERT OR REPLACE INTO tender_item_rates_refetch VALUES (?,?)", (tid, now_iso())))
            fetched += 1
            got += bool(n)
        missing = missing[:fetched]
        stats["charts_with_rates"] = got
        stats["refetched"] = len(missing)
        stats["rates"] = refresh_item_rates(conn, now=now_iso())
        stats["build_again"] = _retry(conn, lambda: build(conn, now=now_iso()))
        _p(f"series: {json.dumps(stats)}")
        return stats
    finally:
        conn.close()
