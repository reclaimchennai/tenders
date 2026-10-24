"""Tender checks against the Tamil Nadu Transparency in Tenders Act, 1998 and
Rules, 2000, each citing the provision it tests.

Wording matters more here than anywhere else on the site. Most of these rules
carry their own escape hatch ("ordinarily", "unless authorised for reasons
recorded in writing"), and the portal never publishes the authorisation. So a
finding says what the record shows against what the rule says, names the
exception, and states how common the same finding is, because a rule that 62%
of comparable tenders do not meet is a fact about practice, not about one
tender. Nothing here says a tender was unlawful.

Applicability is decided from the record:

* Section 16(d) takes "low value" procurement out of Sections 9 and 10, and
  Rule 33 defines it (thresholds by date below). A tender under the threshold
  gets no Rule 20 finding.
* Rule 20's minimum is 15 days up to a value limit and 30 days above it; the
  limit was Rs 2 crore until G.O.Ms.No.19 of 20 January 2023 made it Rs 10 crore.
* The value is the portal's own when published. When the portal says "NA" it
  is bounded from the earnest money deposit, which Rule 14(1) says is
  "ordinarily not exceeding one per cent" of the value: at least 100 x EMD.
  The finding says so whenever that bound is what decided it.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime

log = logging.getLogger("statutory")

# Rule 33 low-value thresholds, by the date each version took effect:
# (from, construction, vehicles, everything else), in rupees.
LOW_VALUE = [
    ("2009-08-18", 25e5, 10e5, 10e5),
    ("2017-09-19", 25e5, 10e5, 10e5),
    ("2020-10-19", 25e5, 20e5, 10e5),
    ("2022-12-05", 50e5, 20e5, 25e5),
]
# Rule 20(1): the value up to which 15 days suffice (30 above).
RULE20_LIMIT = [("2000-01-01", 2e7), ("2023-01-20", 1e8)]
RULE20_DAYS = (15, 30)


def _asof(table, date: str):
    row = table[0]
    for r in table:
        if date >= r[0]:
            row = r
    return row


def _dt(s: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(s[:19]) if s else None
    except ValueError:
        return None


def _money(raw) -> float | None:
    from .util import parse_money
    if raw in (None, "", "NA"):
        return None
    try:
        return parse_money(str(raw))
    except Exception:  # noqa: BLE001
        return None


def value_basis(t: dict, raw: dict) -> tuple[float | None, str]:
    """(value, how it is known): the published value, or 100 x EMD."""
    if t.get("tender_value_num"):
        return t["tender_value_num"], "published"
    emd = _money(raw.get("EMD Amount in ₹"))
    if emd:
        return emd * 100, "emd"
    return None, "unknown"


def _category(t: dict, raw: dict) -> str:
    if (t.get("tender_category") or "") == "Works":
        return "construction"
    text = " ".join(str(x or "") for x in (raw.get("Product Category"), t.get("title"))).lower()
    return "vehicles" if "vehicle" in text else "other"


def low_value(t: dict, raw: dict, value: float, published: str) -> bool:
    _, construction, vehicles, other = _asof(LOW_VALUE, published[:10])
    floor = {"construction": construction, "vehicles": vehicles}.get(_category(t, raw), other)
    return value < floor


def bid_start(t: dict, raw: dict) -> str | None:
    """Rule 20 counts from publication in the Tender Bulletin or the
    newspapers, whichever is later: the latest of the portal's publication,
    bulletin and media dates."""
    from .util import parse_date
    best = t.get("published_date")
    for key in ("Tender Bulletin Date", "Media Publish Date"):
        v = raw.get(key)
        d = parse_date(v) if v and v != "NA" else None
        if d and (best is None or d > best):
            best = d
    return best


def _inr(v: float) -> str:
    from .web.dashboard import _inr_exact
    return "Rs " + _inr_exact(round(v)).removesuffix(".00")


def _crore(v: float) -> str:
    return f"Rs {v / 1e7:,.2f} crore" if v >= 1e7 else f"Rs {v / 1e5:,.2f} lakh"


def checks(t: dict, raw: dict | None, *, bids: list[dict] | None = None,
           corr_history: dict | None = None) -> list[dict]:
    """Findings for one tender. Each: id, cites [(doc, number, label)], title,
    detail, kind ('flag' for a statutory minimum not met, 'note' for a
    departure from what a rule calls ordinary)."""
    raw = raw or {}
    out: list[dict] = []
    pub = t.get("published_date")
    close = t.get("closing_date")
    value, basis = value_basis(t, raw)

    # Rule 20: minimum time for submission.
    start = bid_start(t, raw)
    if start and close and value is not None and not low_value(t, raw, value, start):
        limit = _asof(RULE20_LIMIT, start[:10])[1]
        need = RULE20_DAYS[1] if value > limit else RULE20_DAYS[0]
        days = (_dt(close) - _dt(start)).total_seconds() / 86400
        # A value bounded from EMD can only rule *in* the 15-day minimum, not
        # the 30-day one: 100 x EMD is a floor, the true value may be higher.
        if basis == "emd" and value > limit:
            need = RULE20_DAYS[0]
        if 0 < days < need:
            known = (f"its value, {_crore(value)}," if basis == "published" else
                     f"its value, at least {_crore(value)} (100 times its earnest money deposit of "
                     f"{_inr(value / 100)}: Rule 14(1) puts the deposit at ordinarily not more "
                     f"than 1% of the value),")
            out.append({
                "id": "rule20", "kind": "flag",
                "cites": [("rules2000", "20", "Rule 20(1)"), ("rules2000", "20", "Rule 20(2)")],
                "title": f"Bidding period below the statutory minimum: {days:.1f} days, not {need}",
                "detail": (f"Rule 20(1) requires at least {need} days between publication of the "
                           f"notice and the last date for bids for a tender of this size; "
                           f"{known} puts it {'above' if need == 30 else 'up to'} the "
                           f"{_crore(limit)} line. This one allowed {days:.1f} days "
                           f"({start[:16].replace('T', ' ')} to {close[:16].replace('T', ' ')}). "
                           f"A shorter period is allowed only if an authority superior to the "
                           f"tender inviting authority specifically authorised it, for reasons "
                           f"recorded in writing (Rule 20(2)); the portal does not publish such "
                           f"authorisations."),
                "basis": basis, "days": round(days, 1), "need": need})

    # Rule 14(2): bid validity, "ordinarily ninety days".
    validity = raw.get("Bid Validity(Days)")
    if str(validity or "").isdigit() and 0 < int(validity) < 90:
        out.append({
            "id": "rule14_2", "kind": "note",
            "cites": [("rules2000", "14", "Rule 14(2)")],
            "title": f"Bid validity {int(validity)} days, under the ordinary 90",
            "detail": ("The proviso to Rule 14(2) says the initial period for which bids must "
                       "stay valid shall ordinarily be ninety days. A short validity leaves less "
                       "time to evaluate before bidders are free to withdraw."),
        })

    # Rule 14(1): EMD "ordinarily not exceeding one per cent".
    emd = _money(raw.get("EMD Amount in ₹"))
    if emd and t.get("tender_value_num") and emd > 0.0105 * t["tender_value_num"]:
        pct = 100 * emd / t["tender_value_num"]
        out.append({
            "id": "rule14_1", "kind": "note",
            "cites": [("rules2000", "14", "Rule 14(1)")],
            "title": f"Earnest money deposit {pct:.1f}% of the value, over the ordinary 1%",
            "detail": (f"Deposit {_inr(emd)} on a published value of "
                       f"{_inr(t['tender_value_num'])}. Rule 14(1) puts the deposit at "
                       f"ordinarily not more than one per cent of the value; a larger deposit "
                       f"keeps smaller firms out."),
        })

    # Rule 18(5): the last date extended after it had passed.
    for e in (corr_history or {}).get("events") or []:
        if e.get("what") == "reopened":
            out.append({
                "id": "rule18_5", "kind": "note",
                "cites": [("rules2000", "18", "Rule 18(5)"), ("rules2000", "21", "Rule 21(1)")],
                "title": "Deadline extended after it had already passed",
                "detail": (f"Bids closed {e['closed']}; on {e['at']} the deadline was moved to "
                           f"{e['until']}. Rule 18(5) lets the tender inviting authority extend "
                           f"the last date, with adequate notice on the website, for delayed "
                           f"publication, changes to the documents, clarifications, or other "
                           f"grounds recorded in writing. It does not provide for reopening a "
                           f"tender whose last date has gone by; bids are to be opened at the "
                           f"time specified (Rule 21(1))."),
            })
            break

    # Rule 21(2): opening "immediately after the closing time", within an hour.
    opening = t.get("opening_date")
    if opening and close:
        gap = (_dt(opening) - _dt(close)).total_seconds() / 3600
        if gap > 1.0:
            out.append({
                "id": "rule21_2", "kind": "note",
                "cites": [("rules2000", "21", "Rule 21(2)")],
                "title": (f"Bids opened {gap / 24:.1f} days after closing" if gap >= 48 else
                          f"Bids opened {gap:.1f} hours after closing"),
                "detail": ("Rule 21(2) sets the opening time immediately after the closing time, "
                           "allowing at most an hour (written for carrying paper bids to the "
                           "opening). A gap leaves closed bids waiting unopened."),
            })

    # Section 10(5): tied lowest prices are to be split.
    priced = [b for b in (bids or []) if (b.get("value_num") or 0) > 0]
    if len(priced) >= 2:
        low = min(b["value_num"] for b in priced)
        # Exact, to the paisa: some departments publish per-unit prices well
        # under a rupee, and any fixed tolerance would tie them falsely.
        tied = [b for b in priced if round(b["value_num"], 2) == round(low, 2)]
        if len(tied) >= 2:
            shown = (tied[0].get("value_raw") or f"{low:,.2f}") if low < 1000 else _inr(low)
            out.append({
                "id": "sec10_5", "kind": "note",
                "cites": [("act1998", "10", "Section 10(5)")],
                "title": f"{len(tied)} bidders tied at the lowest price",
                "detail": (f"{len(tied)} tenderers quoted {shown} ({', '.join(b['bidder'] for b in tied)})."
                           f" Section 10(5) requires "
                           f"the procurement to be split among tenderers who quote the same "
                           f"price, considering their experience and credentials, and reasons "
                           f"recorded where it is not split equally. Identical prices are also a "
                           f"recognised sign of coordinated bidding."),
            })
    return out


# ---------------------------------------------------------------------------
# Baselines: how common each finding is
# ---------------------------------------------------------------------------

BASELINE_SCHEMA = """
CREATE TABLE IF NOT EXISTS statutory_baselines (
    check_id    TEXT NOT NULL,
    scope       TEXT NOT NULL,     -- 'all' or a top-level organisation
    eligible    INTEGER NOT NULL,
    failing     INTEGER NOT NULL,
    since       TEXT,
    computed_at TEXT NOT NULL,
    PRIMARY KEY (check_id, scope)
)
"""

BASELINE_SINCE = "2023-01-20"   # the current Rule 20 thresholds


def compute_baselines(conn, *, now: str, since: str = BASELINE_SINCE) -> dict:
    """Share of comparable tenders (detailed, published since `since`) that
    each check flags, overall and per department. One pass; a daily job."""
    conn.execute(BASELINE_SCHEMA)
    elig = {}
    fail = {}

    def bump(d, k):
        d[k] = d.get(k, 0) + 1

    rows = conn.execute(
        "SELECT tender_id, published_date, closing_date, opening_date, tender_value_num,"
        " tender_category, title, organisation_chain, raw_json FROM tenders"
        " WHERE status='detailed' AND published_date >= ? AND closing_date IS NOT NULL",
        (since,))
    for tid, pub, close, opening, value, cat, title, org, raw_json in rows:
        try:
            raw = json.loads(raw_json or "{}")
        except ValueError:
            raw = {}
        t = {"published_date": pub, "closing_date": close, "opening_date": opening,
             "tender_value_num": value, "tender_category": cat, "title": title}
        top = (org or "").split("||")[0]
        found = {f["id"] for f in checks(t, raw)}
        v, _ = value_basis(t, raw)
        start = bid_start(t, raw)
        eligible = {
            "rule20": bool(v is not None and start and not low_value(t, raw, v, start)),
            "rule14_2": str(raw.get("Bid Validity(Days)") or "").isdigit(),
            "rule14_1": bool(value and _money(raw.get("EMD Amount in ₹"))),
            "rule21_2": bool(opening),
        }
        for cid, ok in eligible.items():
            if not ok:
                continue
            for scope in ("all", top):
                bump(elig, (cid, scope))
                if cid in found:
                    bump(fail, (cid, scope))
    with conn:
        conn.execute("DELETE FROM statutory_baselines")
        conn.executemany(
            "INSERT INTO statutory_baselines VALUES (?,?,?,?,?,?)",
            [(c, s, n, fail.get((c, s), 0), since, now) for (c, s), n in elig.items()])
    return {k[0]: (fail.get(k, 0), n) for k, n in elig.items() if k[1] == "all"}


def baseline(conn, check_id: str, org: str | None) -> dict | None:
    """{'all': (failing, eligible), 'org': (...), 'since': ...} or None."""
    try:
        rows = conn.execute(
            "SELECT scope, eligible, failing, since FROM statutory_baselines"
            " WHERE check_id=? AND scope IN ('all', ?)",
            (check_id, (org or "").split("||")[0])).fetchall()
    except Exception:  # noqa: BLE001 - not computed yet
        return None
    if not rows:
        return None
    out = {"since": rows[0][3]}
    for scope, n, f, _ in rows:
        out["all" if scope == "all" else "org"] = (f, n)
    return out


# What each check is, for /law. Same order the tender page lists findings in.
CATALOGUE = [
    {"id": "rule20", "doc": "rules2000", "num": "20", "cite": "Rule 20",
     "what": ("At least 15 days (30 above Rs 10 crore; Rs 2 crore before 20 January 2023) "
              "between publication and the last date for bids. Low-value tenders under "
              "Section 16(d) and Rule 33 are left out; a value the portal does not publish is "
              "bounded from the deposit (Rule 14(1)).")},
    {"id": "rule14_2", "doc": "rules2000", "num": "14", "cite": "Rule 14(2)",
     "what": "Bids required to stay valid for fewer than the ordinary ninety days."},
    {"id": "rule14_1", "doc": "rules2000", "num": "14", "cite": "Rule 14(1)",
     "what": "Earnest money deposit above the ordinary one per cent of the published value."},
    {"id": "rule18_5", "doc": "rules2000", "num": "18", "cite": "Rule 18(5)",
     "what": "The last date extended after it had already passed (from the corrigendum history)."},
    {"id": "rule21_2", "doc": "rules2000", "num": "21", "cite": "Rule 21(2)",
     "what": "Bids opened more than an hour after the closing time."},
    {"id": "sec10_5", "doc": "act1998", "num": "10", "cite": "Section 10(5)",
     "what": "Two or more bidders tied at the lowest price, which the Act says is to be split."},
]
