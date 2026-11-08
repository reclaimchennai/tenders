"""Aggregates for /db — competition, savings and who keeps winning.

Built to test a specific public claim. In September 2026 the Times of India
reported that MAWS tenders were seeing "25-30% savings" and a "restriction of
contractors' cartelisation", against a described prior norm of "setting" —
two or three firms per tender, one real bid and the rest cover bids, the
winner rotating. A leaked allocation sheet circulating alongside it listed
nine storm-water packages worth Rs 738 crore with an "Allotted Contractor"
column and a "Dummy" column.

This module exists so a reader can check that against the portal's own record
rather than take anyone's word for it — including the newspaper's.

What the archive can and cannot answer
--------------------------------------
**Competition it can answer well.** 591,413 bid rows over 240,247 tenders and
39,338 distinct firms, 390,574 of them ranked. Bidder counts per tender, which
firms repeatedly appear together, and how often a firm that bids goes on to
win are all directly measurable at scale.

**Year-on-year change it cannot.** Coverage by publication year is 26 tenders
for 2021, 37 for 2022, 373 for 2023, 1,908 for 2024 — against 40,127 for 2025
and 20,922 for 2026. The thin years are also survivorship-biased, holding only
what was still reachable when this archive started. A "savings rose from X% in
2021 to Y% in 2026" line drawn through two comparable tenders would be exactly
the kind of confident, wrong claim this project refuses to publish, so every
per-year figure here carries its own denominator and the template refuses to
plot a year under MIN_YEAR_N.

**Savings it can answer, carefully.** Only 4,666 tenders carry both the
department's estimate and an accepted bid. The mean of that set is -13.49%,
which reads as costs *exceeding* estimates — and is an artifact of about
twenty rows with unit errors in the source, one of them a Rs 1,513 estimate
against a Rs 14.1 lakh award, a ratio of 935. The median is +14.94%. So this
module reports medians, excludes ratios outside IMPLAUSIBLE_RANGE as source
data errors rather than findings, and always states how many it dropped.

On naming firms
---------------
Firms are named because the portal names them: every figure here is the
department's own published bid record. But a pattern is not a finding. Two
firms appearing in 407 tenders together may be a cartel or may be the only two
firms qualified for a class of work in one district, and this archive cannot
tell those apart from bid data alone. So the wording throughout describes what
was counted and stops there — see redflags.py, which exists because this
project once published an accusation its own stored data disproved.
"""

from __future__ import annotations

# Below this many comparable tenders, a year's figure is noise and the page
# says so rather than drawing it. 2021 has two.
MIN_YEAR_N = 30

# Savings ratios outside this band are source data errors, not procurement
# outcomes: an award over twice the estimate or under a hundredth of it is a
# units mistake somewhere upstream. 20 of 4,666 rows fall outside it.
IMPLAUSIBLE_LO = -100.0
IMPLAUSIBLE_HI = 99.0

# A firm needs this many ranked bids before its win rate means anything. At
# three bids and two wins, "67% win rate" is a coin toss with a headline.
MIN_BIDS_FOR_RATE = 25

# And a pair needs this many shared tenders before co-occurrence is worth
# showing at all.
MIN_SHARED = 25

TTL = 900.0


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    values = sorted(values)
    n = len(values)
    mid = n // 2
    if n % 2:
        return values[mid]
    return (values[mid - 1] + values[mid]) / 2.0


def bidder_spread(conn) -> dict:
    """How many firms actually bid per tender — the '2-3 contractors' claim."""
    rows = conn.execute("""
        SELECT n, COUNT(*) tenders FROM (
            SELECT tender_id, COUNT(*) n FROM tender_bids GROUP BY tender_id)
        GROUP BY n ORDER BY n""").fetchall()
    total = sum(r["tenders"] for r in rows) or 1
    buckets = []
    thin = 0
    for r in rows:
        if r["n"] <= 5:
            buckets.append({"label": f"{r['n']}", "n": r["tenders"],
                            "pct": 100.0 * r["tenders"] / total})
        if r["n"] <= 2:
            thin += r["tenders"]
    six_plus = total - sum(b["n"] for b in buckets)
    if six_plus > 0:
        buckets.append({"label": "6+", "n": six_plus,
                        "pct": 100.0 * six_plus / total})
    return {"buckets": buckets, "total": total,
            "thin": thin, "thin_pct": 100.0 * thin / total}


def savings(conn) -> dict:
    """Median gap between the department's estimate and the accepted bid.

    Median rather than mean, and implausible ratios dropped — see the module
    docstring for the twenty rows that make the mean meaningless.
    """
    rows = conn.execute("""
        SELECT substr(published_date,1,4) yr,
               100.0*(tender_value_num-award_value_num)/tender_value_num pct
          FROM tenders
         WHERE tender_value_num > 0 AND award_value_num > 0
           AND published_date IS NOT NULL""").fetchall()
    kept, dropped = [], 0
    by_year: dict[str, list[float]] = {}
    for r in rows:
        pct = r["pct"]
        if pct is None or pct < IMPLAUSIBLE_LO or pct > IMPLAUSIBLE_HI:
            dropped += 1
            continue
        kept.append(pct)
        by_year.setdefault(r["yr"], []).append(pct)
    years = []
    for yr in sorted(by_year):
        vals = by_year[yr]
        years.append({"year": yr, "n": len(vals), "median": _median(vals),
                      # The page greys these out instead of hiding them: a
                      # reader should see that 2021 has two data points, not
                      # be shown a tidy line that starts at 2025.
                      "thin": len(vals) < MIN_YEAR_N})
    return {"n": len(kept), "dropped": dropped, "median": _median(kept),
            "years": years}


def repeat_pairs(conn, limit: int = 15) -> list[dict]:
    """Firms that keep turning up in the same tenders as each other.

    Descriptive only. This counts co-appearance; it does not and cannot
    establish collusion, and the template says so next to the table.
    """
    rows = conn.execute("""
        SELECT a.bidder x, b.bidder y, COUNT(*) n
          FROM tender_bids a
          JOIN tender_bids b ON a.tender_id = b.tender_id AND a.bidder < b.bidder
         WHERE a.bidder IS NOT NULL AND b.bidder IS NOT NULL
           AND a.bidder <> '' AND b.bidder <> ''
         GROUP BY x, y
        HAVING n >= ?
         ORDER BY n DESC LIMIT ?""", (MIN_SHARED, limit)).fetchall()
    return [{"a": r["x"], "b": r["y"], "shared": r["n"]} for r in rows]


def win_rates(conn, limit: int = 15) -> list[dict]:
    """Firms that win the largest share of the *contested* tenders they enter.

    Contested is the whole point, and getting it wrong here would have
    published a smear. A sole bidder is ranked first automatically, so an
    unfiltered win rate puts a firm that has simply never faced a competitor at
    the top of a table about winning. Measured on this archive:
    VENKATESWARATRAVELS showed 46 bids and 46 firsts — every one of them
    unopposed, a fact about demand for that work, not about the firm. Beside it
    K MOKKARAJA showed 45 and 45, of which *none* were unopposed: 43 two-firm
    contests and 2 three-firm ones, all won. Those are opposite findings and
    the first version of this table displayed them identically.

    So single-bidder tenders are excluded from both numerator and denominator,
    and the field a firm actually faced is reported alongside.

    Rank text is not uniform on the portal — 'L1' and a bare '1' both occur,
    and 'H1' appears where the highest bid wins (a lease or a scrap sale, not
    a works contract). Only L-prefixed and bare-numeric firsts count as wins;
    H1 rows are dropped rather than folded in, since winning a lease auction is
    the opposite kind of event.
    """
    rows = conn.execute("""
        SELECT b.bidder,
               COUNT(*) bids,
               SUM(CASE WHEN b.rank IN ('L1','1') THEN 1 ELSE 0 END) wins,
               AVG(bc.n) avg_field
          FROM tender_bids b
          JOIN (SELECT tender_id, COUNT(*) n FROM tender_bids GROUP BY tender_id) bc
            ON bc.tender_id = b.tender_id
         WHERE b.bidder IS NOT NULL AND b.bidder <> ''
           AND b.rank IS NOT NULL AND b.rank <> '' AND b.rank NOT LIKE 'H%'
           AND bc.n > 1
         GROUP BY b.bidder
        HAVING bids >= ?
         ORDER BY (1.0*wins/bids) DESC, bids DESC
         LIMIT ?""", (MIN_BIDS_FOR_RATE, limit)).fetchall()
    return [{"bidder": r["bidder"], "bids": r["bids"], "wins": r["wins"],
             "avg_field": r["avg_field"],
             "pct": 100.0 * r["wins"] / r["bids"]} for r in rows]


# Departments appear on the portal under a mix of full names and bare
# initialisms, and the initialisms are not obvious outside Tamil Nadu — "MAWS"
# is the second-largest publisher in the archive and reads as nothing. Expanded
# here rather than in the template so every page that names a department gets
# the same string.
ORG_FULL_NAMES = {
    "MAWS": "Municipal Administration and Water Supply (MAWS)",
    "TNEB Limited": "Tamil Nadu Electricity Board (TNEB) Limited",
    "PWD": "Public Works Department (PWD)",
    "TWAD": "Tamil Nadu Water Supply and Drainage Board (TWAD)",
    "Corporation of Chennai": "Corporation of Chennai (CoC)",
    "Rural Development and Panchayat Raj Department":
        "Rural Development and Panchayat Raj Department (RDPR)",
    "Directorate of Town Panchayats": "Directorate of Town Panchayats (DTP)",
    "Directorate Of Municipal Administration":
        "Directorate of Municipal Administration (DMA)",
    "Directorate of Technical Education":
        "Directorate of Technical Education (DoTE)",
    "Tamilnadu Newsprint and Papers Limited":
        "Tamil Nadu Newsprint and Papers Limited (TNPL)",
    "Tamil Nadu Housing Board": "Tamil Nadu Housing Board (TNHB)",
    "Tamilnadu State Transport Corporation":
        "Tamil Nadu State Transport Corporation (TNSTC)",
    "Tamil Nadu Civil Supplies Corporation":
        "Tamil Nadu Civil Supplies Corporation (TNCSC)",
    "Tamilnadu Medical Services Corporation":
        "Tamil Nadu Medical Services Corporation (TNMSC)",
    "Tamil Nadu Police Housing Corporation":
        "Tamil Nadu Police Housing Corporation (TNPHC)",
    "Tamilnadu Co-op Milk Producers Federation Ltd.":
        "Tamil Nadu Co-operative Milk Producers Federation (Aavin)",
    # Not on tntenders.gov.in: its tenders come from the central portal (cppp.py).
    "Chennai Metro Rail Limited": "Chennai Metro Rail Limited (CMRL)",
}


def org_full_name(org: str) -> str:
    """Full department name with its initialism in brackets, where known."""
    return ORG_FULL_NAMES.get((org or "").strip(), org)


def by_organisation(conn, limit: int = 20) -> list[dict]:
    """Competition per department.

    Grouped on the *first* segment of organisation_chain, not the whole
    chain. The chain is "Department||Regional Office||Zone||Ward" and every
    level varies independently, so grouping on the full string put Corporation
    of Chennai's head office, three regional offices and assorted zone/ward
    combinations in separate rows — each one displaying the identical label
    "Corporation of Chennai" with a different tender count, which reads as a
    rendering bug even though the numbers were individually correct. The '||'
    is appended before the search so a chain with no delimiter at all (a
    department recorded with no sub-office) still matches instr() and yields
    the whole string rather than an empty one.
    """
    rows = conn.execute("""
        SELECT substr(t.organisation_chain, 1,
                       instr(t.organisation_chain || '||', '||') - 1) org,
               COUNT(DISTINCT t.tender_id) tenders,
               AVG(bc.n) avg_bidders
          FROM tenders t
          JOIN (SELECT tender_id, COUNT(*) n FROM tender_bids GROUP BY tender_id) bc
            ON bc.tender_id = t.tender_id
         WHERE t.organisation_chain IS NOT NULL AND t.organisation_chain <> ''
         GROUP BY org
        HAVING tenders >= 50
         ORDER BY tenders DESC LIMIT ?""", (limit,)).fetchall()
    return [{"org": org_full_name(r["org"]), "tenders": r["tenders"],
             "avg_bidders": r["avg_bidders"]} for r in rows]


def dashboard(conn) -> dict:
    """Everything /db renders.

    Deliberately *not* memoised in here. cache.cached refreshes an expired key
    on a background thread, so a connection captured in a request thread would
    be used from another one — which in this project is not merely unsupported
    but silently returns wrong rows (see db.ThreadLocalReader, where a shared
    connection under eight threads returned a count of 0 about a tenth of the
    time). The caller wraps this, resolving its own reader inside the lambda,
    exactly as app._dash does.
    """
    return {
        "spread": bidder_spread(conn),
        "savings": savings(conn),
        "pairs": repeat_pairs(conn),
        "wins": win_rates(conn),
        "orgs": by_organisation(conn),
    }
