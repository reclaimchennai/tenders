"""Tenders published together: one notice, several portal tenders.

A department often splits one notice into packages, and the portal lists each
package as its own tender: GCC's notice S.P.D.C.No.B1/02064 & 02065/2026 is
seven tenders, 2026_CoC_729410_1 … 2026_CoC_730384_1, with references typed
seven different ways ("02064-1/2026 -Package -1", "SPDCNoB1/02064-2/2026/Pack/2",
"B1-02064-3-2026-P/3", "2064-4/2026/Pac4").

Two tenders are grouped when either

* they share a portal base id (``2026_DMA_726979_1`` … ``_5``), or
* the same department published them on the same day with the same closing
  time, and their references carry the same file number: the first run of
  three or more digits that is not a year, leading zeros dropped.

Measured on the 116,320 tenders published in 2026 (2026-11-24): 9,052 groups
covering 48,017 tenders; the largest are shop-rental lots (one reference, up
to 138 shops). A year (1990–2040) is never a file number: "01/2026-2027/107" and
"01/2026-2027/117" are different works that only share a financial year.
Nothing is grouped on title similarity — similar titles across a department
are routine and grouping them would be a claim about the notice.
"""
from __future__ import annotations

import re
import sqlite3

MAX_GROUP = 200  # the largest real group measured is 138

_BASE = re.compile(r"^(\d{4}_[A-Za-z]+_\d+)_\d+$")
_DIGITS = re.compile(r"\d{3,}")

COLUMNS = ("tender_id, reference_number, title, short_name, organisation_chain, "
           "tender_value_num, tender_value_raw, published_date, closing_date, "
           "cancelled_at, awarded_at")


def base_id(tender_id: str) -> str | None:
    m = _BASE.match(tender_id or "")
    return m.group(1) if m else None


def file_number(ref: str | None) -> str | None:
    for m in _DIGITS.finditer(ref or ""):
        d = m.group()
        if len(d) == 4 and 1990 <= int(d) <= 2040:
            continue
        return d.lstrip("0") or "0"
    return None


def _same(a: dict, b: dict) -> bool:
    ba, bb = base_id(a["tender_id"]), base_id(b["tender_id"])
    if ba and ba == bb:
        return True
    fa = file_number(a.get("reference_number"))
    return bool(
        fa and fa == file_number(b.get("reference_number"))
        and a.get("organisation_chain") == b.get("organisation_chain")
        and a.get("closing_date") and a.get("closing_date") == b.get("closing_date")
        and (a.get("published_date") or "")[:10] == (b.get("published_date") or "")[:10]
        and a.get("published_date"))


def _candidates(conn: sqlite3.Connection, row: dict) -> list[dict]:
    out: dict[str, dict] = {}
    if row.get("closing_date") and row.get("organisation_chain"):
        for r in conn.execute(
                f"SELECT {COLUMNS} FROM tenders INDEXED BY idx_tenders_closing "
                "WHERE closing_date=? AND organisation_chain=? LIMIT ?",
                (row["closing_date"], row["organisation_chain"], MAX_GROUP * 5)):
            out[r["tender_id"]] = dict(r)
    b = base_id(row["tender_id"])
    if b:
        for r in conn.execute(
                f"SELECT {COLUMNS} FROM tenders WHERE tender_id > ? AND tender_id < ? LIMIT ?",
                (b + "_", b + "_~", MAX_GROUP)):
            out[r["tender_id"]] = dict(r)
    return list(out.values())


def _order(r: dict):
    m = re.search(r"_(\d+)_(\d+)$", r["tender_id"])
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def group_for(conn: sqlite3.Connection, tender_id: str) -> list[dict] | None:
    """The tenders published with this one, itself included, in portal order;
    None when it stands alone."""
    prev = conn.row_factory
    conn.row_factory = sqlite3.Row
    try:
        me = conn.execute(f"SELECT {COLUMNS} FROM tenders WHERE tender_id=?",
                          (tender_id,)).fetchone()
        if me is None:
            return None
        me = dict(me)
        members = [r for r in _candidates(conn, me) if r["tender_id"] == tender_id or _same(me, r)]
    finally:
        conn.row_factory = prev
    if len(members) < 2:
        return None
    return sorted(members, key=_order)[:MAX_GROUP]


def summary(members: list[dict]) -> dict:
    vals = [m["tender_value_num"] for m in members if m.get("tender_value_num")]
    return {"key": min(m["tender_id"] for m in members),
            "members": members, "count": len(members),
            "total": sum(vals) if vals else None, "valued": len(vals)}


def attach(conn: sqlite3.Connection, rows: list[dict]) -> list[dict]:
    """Give each listed row its group (``row["pkg"]``), and mark every row after
    the first of its group on this page as folded into it (``row["pkg_fold"]``)
    so the list shows one card with the whole group as a table."""
    seen: dict[str, dict] = {}
    for r in rows:
        hit = next((g for g in seen.values()
                    if any(m["tender_id"] == r["tender_id"] for m in g["members"])), None)
        if hit:
            r["pkg"], r["pkg_fold"] = hit, True
            continue
        members = group_for(conn, r["tender_id"])
        if members:
            g = summary(members)
            seen[g["key"]] = g
            r["pkg"] = g
    return rows
