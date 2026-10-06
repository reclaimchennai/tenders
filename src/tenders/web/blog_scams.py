"""Data for /db/blog/1, "Anatomy of a tender scam".

The post follows one real road cut through the Corporation's tender process,
then widens to the city. Every number it shows is computed here from the
archive, on the same cache period as /db, so the post updates as the archive
grows rather than freezing the day it was written.

PATTERNS is the catalogue of schemes the post walks through: what each one is,
how it is run step by step, what the portal's own records can and cannot show
about it, and the live figure where there is one. It is the post's database:
the page renders from it, /db/blog/1/patterns.json serves it, and adding a
scheme means adding an entry here, not editing HTML.

Status of each scheme is stated, never implied:
  measured  - the archive shows it directly, with a baseline
  partial   - the archive shows a shadow of it; the rest needs other records
  invisible - nothing the portal publishes can show it; what would
  not_found - tested for and not found, said plainly
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime

log = logging.getLogger(__name__)

STORY_TENDER = "2026_CoC_689164_1"
STORY_DIVISION = "DIVISION-181"
STORY_WARD = 181
STORY_DAY = "2026-07-28"
AMMA_TENDER = "2026_CoC_690495_1"
TURN_PAIR = ("D.B.Veerraraghavan", "P.RADHA KRISHNAN(INDIVIDUAL)")
COC = ("t.organisation_chain >= 'Corporation of Chennai'"
       " AND t.organisation_chain < 'Corporation of Chennaj'")


def _dt(s: str | None) -> str | None:
    """Portal stamps ("06-Aug-2026 12:30 PM") as ISO, for the timeline."""
    if not s:
        return None
    for fmt in ("%d-%b-%Y %I:%M %p", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(s.strip(), fmt).isoformat(timespec="minutes")
        except ValueError:
            continue
    return None


def story(conn) -> dict:
    t = conn.execute("SELECT * FROM tenders WHERE tender_id=?", (STORY_TENDER,)).fetchone()
    if t is None:
        return {}
    raw = json.loads(t["raw_json"] or "{}")
    ss = json.loads(t["stage_summary_json"] or "{}")
    st = ss.get("stages", {})
    bids = conn.execute("SELECT bidder, value_num, rank FROM tender_bids WHERE tender_id=?",
                        (STORY_TENDER,)).fetchall()
    vals = {b["bidder"]: b["value_num"] for b in bids}
    events = [
        ("Listed in the tender bulletin", raw.get("Tender Bulletin Date")),
        ("Published on tntenders.gov.in", raw.get("Published Date")),
    ]
    for b in sorted(ss.get("bids", []), key=lambda b: _dt(b.get("submitted_at")) or ""):
        events.append((f"Bid in: {b['bidder']}", b.get("submitted_at")))
    events += [
        ("Bidding closes", raw.get("Bid Submission End Date")),
        ("Bids opened: “" + (st.get("bid_opening", {}).get("Summary") or "") + "”",
         st.get("bid_opening", {}).get("Updated On")),
        ("Technical evaluation recorded", st.get("technical_evaluation", {}).get("Updated On")),
        ("Financial evaluation recorded", (st.get("finance_evaluation", {}).get("Updated on")
                                           or st.get("finance_evaluation", {}).get("Updated On"))),
    ]
    te = st.get("technical_evaluation", {})
    return {
        "tender_id": STORY_TENDER, "title": t["title"], "estimate": t["tender_value_num"],
        "emd": raw.get("EMD Amount in ₹"), "period_days": raw.get("Period Of Work(Days)"),
        "covers": raw.get("No. of Covers"), "pincode": t["pincode"],
        "location": (t["location"] or "").replace("_", " ").title(),
        "committee_chair": te.get("Committee Chairperson/Co-ordinator Name"),
        "committee_members": te.get("Committee Members"),
        "events": [{"label": l, "at": _dt(a)} for l, a in events if _dt(a)],
        "bids": [{"bidder": b["bidder"], "value": b["value_num"], "rank": b["rank"],
                  "submitted": _dt(next((x.get("submitted_at") for x in ss.get("bids", [])
                                         if x["bidder"] == b["bidder"]), None))}
                 for b in bids],
        "same_amount": len(set(round(v or 0, 2) for v in vals.values())) == 1,
    }


def division_grid(conn) -> dict:
    """Every road-cut tender the same office published for the same division
    on the same day as the story tender, and every bid in each."""
    day, office = conn.execute(
        "SELECT substr(published_date,1,10), organisation_chain FROM tenders"
        " WHERE tender_id=?", (STORY_TENDER,)).fetchone()
    rows = conn.execute(
        "SELECT tender_id, title, tender_value_num FROM tenders"
        " WHERE substr(published_date,1,10)=? AND organisation_chain=?"
        "   AND title LIKE ? AND title LIKE '%ROAD CUT%' ORDER BY tender_id",
        (day, office, f"%{STORY_DIVISION}%")).fetchall()
    tenders, firms = [], {}
    for r in rows:
        m = re.search(r"PORTION AT (.+?) IN DIVISION", r["title"] or "", re.I)
        street = re.sub(r"(\d)(St|Nd|Rd|Th)\b", lambda x: x.group(1) + x.group(2).lower(),
                        (m.group(1) if m else r["tender_id"]).strip().title())
        bids = []
        for b in conn.execute("SELECT bidder, value_num, rank FROM tender_bids"
                              " WHERE tender_id=? AND value_num > 0", (r["tender_id"],)):
            pct = round(100 * (r["tender_value_num"] - b["value_num"]) / r["tender_value_num"], 2) \
                if r["tender_value_num"] else None
            bids.append({"bidder": b["bidder"], "pct": pct, "rank": b["rank"]})
            firms[b["bidder"]] = firms.get(b["bidder"], 0) + 1
        tenders.append({"tender_id": r["tender_id"], "street": street,
                        "estimate": r["tender_value_num"], "bids": bids})
    order = sorted(firms, key=lambda f: (-firms[f], f))
    return {"day": day, "office": (office or "").split("||")[-1].replace(",CoC", "").strip(),
            "ward_label": "Ward 181",
            "tenders": tenders, "firms": order,
            "total": sum(t["estimate"] or 0 for t in tenders)}


def amma(conn, collusion: dict) -> dict:
    for t in (collusion.get("article") or {}).get("tenders", []):
        if t.get("t") == AMMA_TENDER:
            return t
    return {}


def estimate_bunching(conn) -> dict:
    """Corporation tender estimates in ₹2.5 lakh bins around ₹50 lakh and
    ₹1 crore. A smooth distribution falls steadily across a round number; a
    cliff at one is work being sized to stay under it."""
    out = {}
    for name, lo, hi, step in (("50 lakh", 30e5, 70e5, 2.5e5), ("1 crore", 80e5, 120e5, 2.5e5)):
        n = int((hi - lo) / step)
        bins = [0] * n
        for (v,) in conn.execute(
                f"SELECT t.tender_value_num FROM tenders t WHERE {COC}"
                "   AND t.published_date >= '2022' AND t.tender_value_num >= ?"
                "   AND t.tender_value_num < ?", (lo, hi)):
            bins[int((v - lo) // step)] += 1
        out[name] = {"lo": lo, "step": step, "bins": bins}
    return out


def turn_sequence(conn) -> dict:
    """Every meeting of the story's turn-taking pair, in date order, with who
    was lowest. The animation plays this back."""
    a, b = TURN_PAIR
    seq = []
    for r in conn.execute(
            "SELECT x.tender_id, substr(t.published_date,1,10) d, x.value_num va, y.value_num vb,"
            "       (SELECT min(value_num) FROM tender_bids z WHERE z.tender_id=x.tender_id"
            "          AND z.value_num > 0) lo,"
            "       (SELECT count(*) FROM tender_bids z WHERE z.tender_id=x.tender_id) n"
            "  FROM tender_bids x JOIN tender_bids y ON y.tender_id=x.tender_id AND y.bidder=?"
            "  JOIN tenders t ON t.tender_id=x.tender_id"
            " WHERE x.bidder=? AND x.value_num > 0 AND y.value_num > 0"
            " ORDER BY t.published_date", (b, a)):
        w = "a" if r["va"] == r["lo"] and r["va"] < r["vb"] else \
            "b" if r["vb"] == r["lo"] and r["vb"] < r["va"] else "o"
        seq.append([r["d"], w, r["n"]])
    return {"a": a, "b": b, "seq": seq}


def extra_metrics(conn) -> dict:
    m = {}
    r = conn.execute(
        f"SELECT count(*) n, sum(nb = 1) single FROM (SELECT t.tender_id,"
        "  (SELECT count(*) FROM tender_bids b WHERE b.tender_id=t.tender_id) nb"
        f"  FROM tenders t WHERE {COC} AND t.published_date >= '2024') WHERE nb > 0").fetchone()
    m["single_bidder"] = {"n": r[0], "single": r[1]}
    rows = conn.execute(
        f"SELECT coalesce(t.corrigendum_count,0) > 0 cg,"
        "  (SELECT count(*) FROM tender_bids b WHERE b.tender_id=t.tender_id) nb"
        f"  FROM tenders t WHERE {COC} AND t.published_date >= '2024'").fetchall()
    for cg in (0, 1):
        v = [x[1] for x in rows if x[0] == cg and x[1] > 0]
        m["corrigendum_" + ("yes" if cg else "no")] = {
            "n": len(v), "single": sum(1 for x in v if x == 1)}
    one = tot = 0
    for (s,) in conn.execute(
            f"SELECT json_extract(t.stage_summary_json,'$.stages.technical_evaluation')"
            f"  FROM tenders t WHERE {COC} AND t.published_date >= '2024'"
            "   AND json_extract(t.stage_summary_json,'$.stages.technical_evaluation') IS NOT NULL"):
        te = json.loads(s)
        ch = (te.get("Committee Chairperson/Co-ordinator Name") or "").strip().lower()
        mem = (te.get("Committee Members") or "").strip().lower()
        tot += 1
        one += bool(ch) and mem in (ch, "", "na", "-")
    m["one_person_committee"] = {"n": tot, "one": one}
    return m


PATTERNS = [
    {"id": "cover", "name": "Cover bidding", "status": "measured",
     "tagline": "Losing bids placed to make a decided tender look contested.",
     "steps": ["The group agrees who takes the work.",
               "Everyone else files a bid priced to lose, often all at one figure.",
               "The portal records a contested tender with several bidders.",
               "The chosen firm wins at a price the group set, not one competition set."],
     "signal": "Several firms tied at one price, losing to one firm at another.",
     "metric": "cover", "example": "2026_CoC_689091_1", "where": "#oc-ident"},
    {"id": "thresholds", "name": "Quoting to the deposit line", "status": "measured",
     "tagline": "Everyone stops at 4.99% or 14.99% below the estimate.",
     "steps": ["A bid more than 5% below the estimate owes an additional deposit, and more past 15%, an official told the press.",
               "Every firm quotes just inside the line.",
               "In a percentage-rate tender, the same percentage gives the same amount, to the paisa.",
               "Nobody undercuts, so price stops deciding anything."],
     "signal": "Bids pile up exactly at 5% and 15% below; about half of each pile is identical bids.",
     "metric": "thresholds", "example": "2026_CoC_689164_1", "where": "#oc-discounts"},
    {"id": "ties", "name": "The engineered tie", "status": "measured",
     "tagline": "When everyone is L1, the department chooses.",
     "steps": ["Several firms quote the identical lowest amount.",
               "All are ranked L1. Price can no longer pick a winner.",
               "The award goes to one of them by a choice the portal does not record.",
               "Or the work is shared out among them."],
     "signal": "Tenders tied at the lowest price.",
     "metric": "l1tie", "example": "2026_CoC_689164_1", "where": "#oc-ident"},
    {"id": "rotation", "name": "Taking turns", "status": "measured",
     "tagline": "Two firms, hundreds of meetings, the work shared between them.",
     "steps": ["A small set of firms covers one area.",
               "They meet in tender after tender, often with no one else bidding.",
               "Wins alternate so each gets a share.",
               "Prices stay where the pair wants them."],
     "signal": "Pairs that meet at least 15 times and between them win 80% or more, each at least 20%.",
     "metric": "turns", "example": None, "where": "#oc-turns"},
    {"id": "proxy", "name": "One owner, two names", "status": "measured",
     "tagline": "Two bidders, one GST registration.",
     "steps": ["One person registers a second business name.",
               "Both names bid on the same tender.",
               "The tender looks contested; it has one bidder behind two names.",
               "Whichever name wins, the same taxpayer is paid."],
     "signal": "Two differently named bidders printed with the same GSTIN in one tender's signed summary.",
     "metric": "proxy", "example": "2022_CoC_243151_1", "where": "#one-taxpayer"},
    {"id": "disqualify", "name": "Knocking out the cheapest bid", "status": "measured",
     "tagline": "The lowest bid is ruled technically unqualified.",
     "steps": ["An outsider bids below the group.",
               "At technical evaluation the cheapest bids are marked rejected.",
               "The remaining, dearer bids are accepted.",
               "The public pays the difference."],
     "signal": "A technically rejected bid cheaper than every accepted one, and the remark the office wrote on it.",
     "metric": "lowrej", "example": "2026_CoC_690495_1", "where": "#oc-lowrej"},
    {"id": "splitting", "name": "Splitting the work", "status": "measured",
     "tagline": "One job becomes fourteen small ones.",
     "steps": ["Approval and scrutiny rise with a tender's value.",
               "A large job is cut into pieces, each under a limit.",
               "Each piece goes out separately, often the same day.",
               "Small tenders draw less attention and fewer serious bidders."],
     "signal": "Estimates bunch just under ₹50 lakh and ₹1 crore; same-day batches from one office.",
     "metric": "splitting", "example": "2026_CoC_689164_1", "where": None},
    {"id": "single", "name": "Bid suppression", "status": "partial",
     "tagline": "The only bidder sets the price.",
     "steps": ["Would-be rivals are persuaded, paid or pressured not to bid.",
               "One bid arrives; it is accepted as L1 by default.",
               "Nothing on the portal records who chose not to bid, or why."],
     "signal": "Share of tenders with a single bidder. The portal cannot show who stayed away.",
     "metric": "single", "example": None, "where": "#oc-spread"},
    {"id": "corrigendum", "name": "Amend until the right firm fits", "status": "partial",
     "tagline": "Changing terms after publication.",
     "steps": ["The tender goes out.",
               "A corrigendum changes dates, specifications or eligibility.",
               "The change suits one bidder, or gives one more time."],
     "signal": "Tenders with a corrigendum draw a single bidder more often. Many amendments are innocent extensions after no bids came in.",
     "metric": "corrigendum", "example": None, "where": None},
    {"id": "committee", "name": "A committee of one", "status": "partial",
     "tagline": "The evaluator and the committee are the same person.",
     "steps": ["The portal records an evaluation committee.",
               "Its chair and its only member are one officer.",
               "One person decides which bids qualify, with nobody to dissent."],
     "signal": "Share of tenders whose technical committee is a single officer. A weakness, not by itself a scheme.",
     "metric": "committee", "example": "2026_CoC_689164_1", "where": None},
    {"id": "estimate", "name": "Padding the estimate", "status": "invisible",
     "tagline": "A fat estimate makes a 15% discount free.",
     "steps": ["The department's estimate is set above the real cost.",
               "Bidders quote well below it and still profit.",
               "The discount looks like savings."],
     "signal": "Needs item rates from the BOQ checked against the Schedule of Rates. The BOQs are in the archive; this comparison is not built yet.",
     "metric": None, "example": None, "where": None},
    {"id": "ghost", "name": "Work not done, or done badly", "status": "invisible",
     "tagline": "The road is billed for, not restored.",
     "steps": ["The work is measured and certified on paper.",
               "The bill is paid.",
               "The trench, or the pothole, is still there."],
     "signal": "Invisible to the portal. Needs measurement books, completion certificates and site photos, all obtainable under RTI, and residents' photos of the street.",
     "metric": None, "example": None, "where": None},
    {"id": "variation", "name": "Inflating the bill after award", "status": "invisible",
     "tagline": "Win low, then add quantities.",
     "steps": ["The lowest bid wins.",
               "Extra items and excess quantities are approved during the work.",
               "The final bill far exceeds the bid."],
     "signal": "Final bills and variation orders are not on the portal. Needs RTI.",
     "metric": None, "example": None, "where": None},
    {"id": "timing", "name": "Bids from one desk", "status": "not_found",
     "tagline": "Tested, not found.",
     "steps": ["If one person filed every cartel bid, they would arrive minutes apart."],
     "signal": "Measured on 6 October 2026: identical bids in Corporation tenders since 2024 arrived a median of 18.6 hours apart. Only 31 of 1,525 identical groups arrived within ten minutes.",
     "metric": None, "example": None, "where": None},
    {"id": "window", "name": "Too little time to bid", "status": "not_found",
     "tagline": "Tested, not found.",
     "steps": ["A short window would keep outsiders out."],
     "signal": "Measured on 6 October 2026: Corporation tenders since 2024 open for under a week drew single bidders 7.2% of the time, less than those open longer.",
     "metric": None, "example": None, "where": None},
]


def metric_values(collusion: dict, extra: dict, bunch: dict) -> dict:
    ci = (collusion.get("orgs") or []).index("Corporation of Chennai") \
        if "Corporation of Chennai" in (collusion.get("orgs") or []) else -1
    acc = {}
    for r in collusion.get("stats", []):
        side = "coc" if r["o"] == ci else "rest"
        for k, v in r.items():
            if isinstance(v, (int, float)) and k not in ("o",):
                acc.setdefault(side, {}).setdefault(k, 0)
                acc[side][k] += v
    c, o = acc.get("coc", {}), acc.get("rest", {})

    def pct(a, b):
        return round(100 * a / b, 1) if b else 0

    so = (collusion.get("same_owner") or [{}])[0]
    b50 = bunch["50 lakh"]["bins"]
    i50 = int((50e5 - bunch["50 lakh"]["lo"]) / bunch["50 lakh"]["step"])
    return {
        "cover": {"value": f"{pct(c.get('cover', 0), c.get('contested', 0))}%",
                  "label": "of contested Corporation tenders",
                  "base": f"{pct(o.get('cover', 0), o.get('contested', 0))}% elsewhere"},
        "thresholds": {"value": f"{pct(c.get('ident', 0), c.get('contested', 0))}%",
                       "label": "of contested tenders had identical bids",
                       "base": f"{pct(o.get('ident', 0), o.get('contested', 0))}% elsewhere"},
        "l1tie": {"value": f"{c.get('l1tie', 0):,}",
                  "label": "Corporation tenders tied at the lowest price",
                  "base": f"{pct(c.get('l1tie', 0), c.get('contested', 0))}% of contested"},
        "turns": {"value": f"{collusion.get('turn_counts', {}).get(str(ci), collusion.get('turn_counts', {}).get(ci, 0)):,}",
                  "label": "turn-taking pairs in the Corporation",
                  "base": "over all years since 2019"},
        "proxy": {"value": f"{so.get('together', 0):,}",
                  "label": "tenders where the two names behind one GSTIN both bid",
                  "base": f"{so.get('two_only', 0):,} with no other bidder"},
        "lowrej": {"value": f"{c.get('lowrej', 0):,}",
                   "label": "tenders rejected a cheaper bid",
                   "base": f"₹{c.get('lowrej_extra', 0) / 1e7:.2f} crore paid above it"},
        "splitting": {"value": f"{sum(b50[i50 - 2:i50]):,} vs {sum(b50[i50:i50 + 2]):,}",
                      "label": "estimates just under vs just over ₹50 lakh",
                      "base": "₹45–50 lakh against ₹50–55 lakh, since 2022"},
        "single": {"value": f"{pct(extra['single_bidder']['single'], extra['single_bidder']['n'])}%",
                   "label": "of Corporation tenders since 2024 had one bidder",
                   "base": f"{extra['single_bidder']['n']:,} with any bid"},
        "corrigendum": {"value": f"{pct(extra['corrigendum_yes']['single'], extra['corrigendum_yes']['n'])}%",
                        "label": "single-bidder rate with a corrigendum",
                        "base": f"{pct(extra['corrigendum_no']['single'], extra['corrigendum_no']['n'])}% without"},
        "committee": {"value": f"{pct(extra['one_person_committee']['one'], extra['one_person_committee']['n'])}%",
                      "label": "of Corporation evaluations by a one-officer committee",
                      "base": "since 2024"},
    }


def build(conn, collusion: dict) -> dict:
    extra = extra_metrics(conn)
    bunch = estimate_bunching(conn)
    ci = collusion["orgs"].index("Corporation of Chennai")
    hist = {"lo": collusion["hist"]["lo"], "step": collusion["hist"]["step"]}
    a = i = None
    for r in collusion["hist"]["rows"]:
        if r["o"] != ci:
            continue
        a = [x + y for x, y in zip(a, r["all"])] if a else list(r["all"])
        i = [x + y for x, y in zip(i, r["ident"])] if i else list(r["ident"])
    hist.update({"all": a or [], "ident": i or []})
    by_year: dict[str, list] = {}
    for r in collusion["stats"]:
        k = by_year.setdefault(r["year"], [0, 0, 0, 0])
        if r["o"] == ci:
            k[0] += r["ident"]; k[1] += r["contested"]
        else:
            k[2] += r["ident"]; k[3] += r["contested"]
    cases = [c for c in collusion.get("cases", []) if c["o"] == ci]
    pairs: dict[tuple, list] = {}
    for c in cases:
        p = pairs.setdefault((c["rej"], c["acc"]), [0, 0.0, []])
        p[0] += 1; p[1] += c["av"] - c["rv"]; p[2].append(c["t"])
    top_pairs = sorted(([k[0], k[1], v[0], round(v[1]), v[2][:3]] for k, v in pairs.items()),
                       key=lambda x: -x[2])[:5]
    rem_all, rem_case = {}, {}
    for r in collusion.get("remarks", []):
        if r["o"] != ci:
            continue
        for k, v in r["all"].items():
            rem_all[k] = rem_all.get(k, 0) + v
        for k, v in r["case"].items():
            rem_case[k] = rem_case.get(k, 0) + v
    # The story's ward batch comes from the same analysis /db shows, so the two
    # never disagree. A title match on "DIVISION-181" alone found 14 tenders;
    # three more on the same afternoon are written "DN-181".
    grid = None
    wb = collusion.get("ward_batches") or {}
    for b in wb.get("shown", []):
        if b["ward"] == STORY_WARD and b["day"] == STORY_DAY:
            grid = {**b, "ward_label": f"Ward {b['ward']}"}
    return {
        "story": story(conn),
        "grid": grid or division_grid(conn),
        "wards": wb,
        "amma": amma(conn, collusion),
        "hist": hist,
        "ident_by_year": by_year,
        "bunch": bunch,
        "turns": turn_sequence(conn),
        "same_owner": collusion.get("same_owner") or [],
        "lowrej": {"pairs": top_pairs, "remarks_all": rem_all, "remarks_case": rem_case,
                   "classes": collusion.get("remark_classes", [])},
        "ward_stats": collusion.get("ward_stats", []),
        "coc_totals": {k: sum(r.get(k, 0) for r in collusion["stats"] if r["o"] == ci)
                       for k in ("contested", "ident", "l1tie", "cover", "allsame")},
        "firms": (collusion.get("article") or {}).get("firms", []),
        "patterns": PATTERNS,
        "metrics": metric_values(collusion, extra, bunch),
    }
