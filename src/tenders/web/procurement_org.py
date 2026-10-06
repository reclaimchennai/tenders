"""Organisation, bidder and tender-shape analysis for /db.

Everything here is computed once per cache period and handed to the page as
JSON, so the reader can switch year and organisation without a round trip.
That shape is deliberate: the underlying queries take about fifteen seconds
against 725,019 tenders and 1,241,067 bid rows, which is fine once behind the
dashboard's cache and unusable as a per-click cost.

Why this leans on tender_bids rather than awards: the archive holds 18,069
recorded awards but 482,872 tenders with published bid records. Award-derived
analysis is a 2022-2026 story with thin years behind it; bid-derived analysis
runs properly from 2019. Anything a reader can answer from bids is answered
from bids.

The organisation chain is a "||"-separated path — "Corporation of Chennai||
Regional office Central ,CoC||..." — so the first segment is the department and
the second is the office that actually placed the tender.
"""

from __future__ import annotations

import logging

log = logging.getLogger(__name__)

# Bid rank text is not uniform on the portal: 'L1' and a bare '1' both mean the
# lowest bid, and 'H1' appears where the *highest* bid wins (a lease or scrap
# sale). Only L-prefixed and bare-numeric firsts count as a win; H1 rows are a
# different kind of event and are never folded in. Kept identical to
# procurement.win_rates so the two tables cannot drift apart.
_WIN_RANKS = ("L1", "1")

# How far back the year controls go. Bid coverage before 2019 is too thin to
# put on a chart without implying the drop is real procurement behaviour rather
# than missing records.
FIRST_YEAR = "2019"

# 14 rather than 10: the Directorate of Municipal Administration sits 11th by
# volume and is the parent of Tambaram City Municipal Corporation, which is
# the kind of body these complaints are actually about. A top-ten cut made
# it unselectable.
TOP_ORGS = 14
TOP_UNITS = 8
TOP_BIDDERS = 20
TOP_PRODUCTS = 10


# Indian financial years run April to March, so a calendar year straddles two
# of them and neither can be derived from the other. Rather than aggregate
# twice, every grouped query also emits which half of the calendar year a row
# falls in: 'J' for January-March, 'A' for April-December.
#
# From that pair the page derives both views. Calendar year is the row's own
# year; financial year is the same year for an 'A' row and the previous year
# for a 'J' row. Row counts at most double, against doubling every query.
#
# This matters for more than tidiness. The Corporation's own figure of 14,543
# tenders was quoted for "the last financial year", and read against a calendar
# year it looked like 3,000 tenders were missing.
def _part(col: str = "published_date") -> str:
    return f"CASE WHEN substr({col},6,2) <= '03' THEN 'J' ELSE 'A' END"


def _org_expr(col: str = "organisation_chain") -> str:
    """SQL for the department — the first segment of the chain."""
    return (f"CASE WHEN instr({col},'||')>0"
            f" THEN substr({col},1,instr({col},'||')-1) ELSE {col} END")


def available_years(conn) -> list[str]:
    rows = conn.execute(
        "SELECT DISTINCT substr(published_date,1,4) y FROM tenders"
        " WHERE published_date IS NOT NULL AND substr(published_date,1,4) >= ?"
        " ORDER BY y DESC", (FIRST_YEAR,)).fetchall()
    return [r["y"] for r in rows if r["y"]]


def top_orgs(conn, limit: int = TOP_ORGS) -> list[str]:
    rows = conn.execute(
        f"SELECT {_org_expr()} org, COUNT(*) n FROM tenders"
        "  WHERE organisation_chain IS NOT NULL AND organisation_chain <> ''"
        "    AND published_date IS NOT NULL AND substr(published_date,1,4) >= ?"
        "  GROUP BY org ORDER BY n DESC LIMIT ?", (FIRST_YEAR, limit)).fetchall()
    return [r["org"] for r in rows]


def org_matrix(conn, orgs: list[str]) -> list[dict]:
    """Tenders published per department per year — the volume dynamics."""
    if not orgs:
        return []
    ph = ",".join("?" * len(orgs))
    rows = conn.execute(
        f"SELECT {_org_expr()} org, substr(published_date,1,4) y, {_part()} p, COUNT(*) n,"
        "        SUM(CASE WHEN awarded_to IS NOT NULL THEN 1 ELSE 0 END) awarded"
        "   FROM tenders"
        "  WHERE published_date IS NOT NULL AND substr(published_date,1,4) >= ?"
        f"   AND {_org_expr()} IN ({ph})"
        "  GROUP BY org, y, p ORDER BY org, y", (FIRST_YEAR, *orgs)).fetchall()
    return [{"org": r["org"], "year": r["y"], "p": r["p"], "n": r["n"],
             "awarded": r["awarded"]} for r in rows]


def org_units(conn, orgs: list[str]) -> list[dict]:
    """Tenders per office *inside* a department, per year.

    This is what the stacked bars break down: a department's yearly total is
    the sum of the offices that placed the tenders, and the interesting part is
    when one office's share moves.
    """
    if not orgs:
        return []
    ph = ",".join("?" * len(orgs))
    rows = conn.execute(
        f"SELECT {_org_expr()} org, substr(published_date,1,4) y, {_part()} p,"
        # Second segment: everything after the first '||', up to the next one.
        "        CASE WHEN instr(substr(organisation_chain,"
        "                             instr(organisation_chain,'||')+2),'||')>0"
        "             THEN substr(substr(organisation_chain,"
        "                                instr(organisation_chain,'||')+2), 1,"
        "                         instr(substr(organisation_chain,"
        "                                instr(organisation_chain,'||')+2),'||')-1)"
        "             ELSE substr(organisation_chain,"
        "                         instr(organisation_chain,'||')+2) END unit,"
        "        COUNT(*) n"
        "   FROM tenders"
        "  WHERE published_date IS NOT NULL AND substr(published_date,1,4) >= ?"
        "    AND instr(organisation_chain,'||') > 0"
        f"   AND {_org_expr()} IN ({ph})"
        "  GROUP BY org, y, p, unit ORDER BY org, y, n DESC",
        (FIRST_YEAR, *orgs)).fetchall()
    return [{"org": r["org"], "year": r["y"], "p": r["p"],
             "unit": (r["unit"] or "(unnamed office)").strip(),
             "n": r["n"]} for r in rows if r["unit"]]


def org_profile(conn, orgs: list[str]) -> list[dict]:
    """Published, bid-covered and awarded counts per department per year.

    The three are deliberately shown together. "Awarded" is a count of what the
    archive has *recovered an award document for*, not of what was actually
    awarded — award coverage is 96% for 2025 and under 2% before 2022, so
    reading the awarded line as procurement behaviour would be wrong. The
    bid-covered line is the honest denominator for competition questions.
    """
    if not orgs:
        return []
    ph = ",".join("?" * len(orgs))
    rows = conn.execute(
        f"SELECT {_org_expr()} org, substr(t.published_date,1,4) y, {_part('t.published_date')} p,"
        "        COUNT(*) published,"
        "        SUM(CASE WHEN EXISTS(SELECT 1 FROM tender_bids b"
        "                              WHERE b.tender_id=t.tender_id)"
        "                 THEN 1 ELSE 0 END) with_bids,"
        "        SUM(CASE WHEN t.awarded_to IS NOT NULL THEN 1 ELSE 0 END) awarded"
        "   FROM tenders t"
        "  WHERE t.published_date IS NOT NULL"
        "    AND substr(t.published_date,1,4) >= ?"
        f"   AND {_org_expr('t.organisation_chain')} IN ({ph})"
        "  GROUP BY org, y, p ORDER BY org, y", (FIRST_YEAR, *orgs)).fetchall()
    return [{"org": r["org"], "year": r["y"], "p": r["p"], "published": r["published"],
             "with_bids": r["with_bids"], "awarded": r["awarded"]} for r in rows]


def org_bidders(conn, orgs: list[str], limit: int = TOP_BIDDERS) -> list[dict]:
    """Who bids into each department, by year, with a contested win rate.

    Sole-bidder tenders are excluded from both halves of the win rate, for the
    reason procurement.win_rates documents at length: a firm that has never
    faced a competitor is ranked first every time, and an unfiltered rate puts
    it top of a table about winning. The field a firm actually faced is carried
    alongside so the reader can see which it is.
    """
    if not orgs:
        return []
    ph = ",".join("?" * len(orgs))
    wr = ",".join("?" * len(_WIN_RANKS))
    rows = conn.execute(
        f"SELECT {_org_expr('t.organisation_chain')} org,"
        f"        substr(t.published_date,1,4) y, {_part('t.published_date')} p, b.bidder,"
        "        COUNT(*) bids,"
        f"       SUM(CASE WHEN b.rank IN ({wr}) THEN 1 ELSE 0 END) wins,"
        "        AVG(bc.n) avg_field"
        "   FROM tender_bids b"
        "   JOIN tenders t ON t.tender_id = b.tender_id"
        "   JOIN (SELECT tender_id, COUNT(*) n FROM tender_bids"
        "          GROUP BY tender_id) bc ON bc.tender_id = b.tender_id"
        "  WHERE b.bidder IS NOT NULL AND b.bidder <> ''"
        "    AND bc.n > 1"                      # contested only
        "    AND t.published_date IS NOT NULL"
        "    AND substr(t.published_date,1,4) >= ?"
        f"   AND {_org_expr('t.organisation_chain')} IN ({ph})"
        "  GROUP BY org, y, p, b.bidder"
        "  HAVING bids >= 3"
        "  ORDER BY org, y, bids DESC",
        (*_WIN_RANKS, FIRST_YEAR, *orgs)).fetchall()

    # Keep the top N per (org, year) rather than globally, so a small year is
    # not crowded out of the page by a large one.
    kept: dict[tuple[str, str], int] = {}
    out = []
    for r in rows:
        key = (r["org"], r["y"])
        if kept.get(key, 0) >= limit:
            continue
        kept[key] = kept.get(key, 0) + 1
        out.append({"org": r["org"], "year": r["y"], "p": r["p"], "bidder": r["bidder"],
                    "bids": r["bids"], "wins": r["wins"],
                    "win_pct": round(100.0 * r["wins"] / r["bids"], 1),
                    "avg_field": round(r["avg_field"] or 0, 1)})
    return out


def characteristics(conn) -> dict:
    """What kinds of tender get put up, by year."""
    def by(col: str, limit: int) -> list[dict]:
        rows = conn.execute(
            f"SELECT substr(published_date,1,4) y, {_part()} p, {col} v, COUNT(*) n"
            "   FROM tenders"
            f"  WHERE published_date IS NOT NULL AND {col} IS NOT NULL"
            "    AND substr(published_date,1,4) >= ?"
            f"  GROUP BY y, p, {col} ORDER BY y, n DESC", (FIRST_YEAR,)).fetchall()
        kept: dict[str, int] = {}
        out = []
        for r in rows:
            if kept.get(r["y"], 0) >= limit:
                continue
            kept[r["y"]] = kept.get(r["y"], 0) + 1
            out.append({"year": r["y"], "p": r["p"], "value": r["v"], "n": r["n"]})
        return out

    return {"category": by("tender_category", 6),
            "type": by("tender_type", 6),
            "product": by("product_category", TOP_PRODUCTS)}


def win_rates_by_year(conn, limit: int = 25) -> list[dict]:
    """procurement.win_rates, split by year so the trend is visible.

    Same contested-only definition, same rank handling. A firm appears in a
    year only if it entered enough contested tenders that year for the rate to
    mean anything.
    """
    wr = ",".join("?" * len(_WIN_RANKS))
    rows = conn.execute(
        f"SELECT substr(t.published_date,1,4) y, {_part('t.published_date')} p, b.bidder,"
        "       COUNT(*) bids,"
        f"      SUM(CASE WHEN b.rank IN ({wr}) THEN 1 ELSE 0 END) wins,"
        "       AVG(bc.n) avg_field"
        "  FROM tender_bids b"
        "  JOIN tenders t ON t.tender_id = b.tender_id"
        "  JOIN (SELECT tender_id, COUNT(*) n FROM tender_bids"
        "         GROUP BY tender_id) bc ON bc.tender_id = b.tender_id"
        " WHERE b.bidder IS NOT NULL AND b.bidder <> '' AND bc.n > 1"
        "   AND t.published_date IS NOT NULL"
        "   AND substr(t.published_date,1,4) >= ?"
        " GROUP BY y, p, b.bidder HAVING bids >= 25"
        " ORDER BY y, (wins*1.0/bids) DESC", (*_WIN_RANKS, FIRST_YEAR)).fetchall()
    kept: dict[str, int] = {}
    out = []
    for r in rows:
        if kept.get(r["y"], 0) >= limit:
            continue
        kept[r["y"]] = kept.get(r["y"], 0) + 1
        out.append({"year": r["y"], "p": r["p"], "bidder": r["bidder"], "bids": r["bids"],
                    "wins": r["wins"],
                    "win_pct": round(100.0 * r["wins"] / r["bids"], 1),
                    "avg_field": round(r["avg_field"] or 0, 1)})
    return out


def pairs_by_year(conn, limit: int = 20) -> list[dict]:
    """Firms that keep turning up in the same tender, by year.

    Co-appearance is not collusion and the page says so. Two firms in the same
    trade and district will meet often for entirely ordinary reasons; what the
    table offers is a starting point for looking, not a finding.
    """
    rows = conn.execute(
        f"SELECT substr(t.published_date,1,4) y, {_part('t.published_date')} p, a.bidder x, b.bidder z,"
        "       COUNT(*) shared"
        "  FROM tender_bids a"
        "  JOIN tender_bids b ON b.tender_id = a.tender_id AND b.bidder > a.bidder"
        "  JOIN tenders t ON t.tender_id = a.tender_id"
        " WHERE a.bidder IS NOT NULL AND b.bidder IS NOT NULL"
        "   AND a.bidder <> '' AND b.bidder <> ''"
        "   AND t.published_date IS NOT NULL"
        "   AND substr(t.published_date,1,4) >= ?"
        " GROUP BY y, p, x, z HAVING shared >= 10"
        " ORDER BY y, shared DESC", (FIRST_YEAR,)).fetchall()
    kept: dict[str, int] = {}
    out = []
    for r in rows:
        if kept.get(r["y"], 0) >= limit:
            continue
        kept[r["y"]] = kept.get(r["y"], 0) + 1
        out.append({"year": r["y"], "p": r["p"], "a": r["x"], "b": r["z"],
                    "shared": r["shared"]})
    return out


def spread_by(conn, orgs: list[str]) -> list[dict]:
    """How many firms bid, per department per year.

    The page-level version of this counted every tender in the archive and did
    not move when the reader changed department, which made the controls look
    broken. Every table on /db now answers the same two questions the controls
    ask.
    """
    if not orgs:
        return []
    ph = ",".join("?" * len(orgs))
    rows = conn.execute(
        f"SELECT {_org_expr('t.organisation_chain')} org,"
        f"        substr(t.published_date,1,4) y, {_part('t.published_date')} p, bc.n nb, COUNT(*) cnt"
        "   FROM tenders t"
        "   JOIN (SELECT tender_id, COUNT(*) n FROM tender_bids"
        "          GROUP BY tender_id) bc ON bc.tender_id = t.tender_id"
        "  WHERE t.published_date IS NOT NULL"
        "    AND substr(t.published_date,1,4) >= ?"
        f"   AND {_org_expr('t.organisation_chain')} IN ({ph})"
        "  GROUP BY org, y, p, nb", (FIRST_YEAR, *orgs)).fetchall()
    return [{"org": r["org"], "year": r["y"], "p": r["p"], "bidders": r["nb"],
             "tenders": r["cnt"]} for r in rows]


def savings_by(conn, orgs: list[str]) -> list[dict]:
    """Estimate against accepted bid, per department per year.

    Median, not mean: a handful of rows carry unit errors (an estimate in
    rupees against an award in lakhs) that drag an average a long way. Ratios
    outside -100%..+99% are dropped as parse noise, the same bounds the
    page-level table uses.
    """
    if not orgs:
        return []
    ph = ",".join("?" * len(orgs))
    rows = conn.execute(
        f"SELECT {_org_expr('t.organisation_chain')} org,"
        f"        substr(t.published_date,1,4) y, {_part('t.published_date')} p,"
        "        (t.tender_value_num - t.award_value_num)*1.0/t.tender_value_num r"
        "   FROM tenders t"
        "  WHERE t.award_value_num > 0 AND t.tender_value_num > 0"
        "    AND t.published_date IS NOT NULL"
        "    AND substr(t.published_date,1,4) >= ?"
        f"   AND {_org_expr('t.organisation_chain')} IN ({ph})",
        (FIRST_YEAR, *orgs)).fetchall()
    buckets: dict[tuple[str, str], list[float]] = {}
    for r in rows:
        v = r["r"]
        if v is None or v < -1.0 or v > 0.99:
            continue
        buckets.setdefault((r["org"], r["y"], r["p"]), []).append(v)
    out = []
    for (org, y, part), vals in buckets.items():
        vals.sort()
        n = len(vals)
        med = vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2
        out.append({"org": org, "year": y, "p": part, "n": n,
                    "median": round(100 * med, 1),
                    "mean": round(100 * sum(vals) / n, 1)})
    return out


def pairs_by_org(conn, orgs: list[str], limit: int = 12) -> list[dict]:
    """Co-appearing firms, per department per year."""
    if not orgs:
        return []
    ph = ",".join("?" * len(orgs))
    rows = conn.execute(
        f"SELECT {_org_expr('t.organisation_chain')} org,"
        f"        substr(t.published_date,1,4) y, {_part('t.published_date')} p, a.bidder x, b.bidder z,"
        "        COUNT(*) shared"
        "   FROM tender_bids a"
        "   JOIN tender_bids b ON b.tender_id = a.tender_id AND b.bidder > a.bidder"
        "   JOIN tenders t ON t.tender_id = a.tender_id"
        "  WHERE a.bidder IS NOT NULL AND b.bidder IS NOT NULL"
        "    AND a.bidder <> '' AND b.bidder <> ''"
        "    AND t.published_date IS NOT NULL"
        "    AND substr(t.published_date,1,4) >= ?"
        f"   AND {_org_expr('t.organisation_chain')} IN ({ph})"
        "  GROUP BY org, y, p, x, z HAVING shared >= 5"
        "  ORDER BY org, y, shared DESC", (FIRST_YEAR, *orgs)).fetchall()
    kept: dict[tuple[str, str], int] = {}
    out = []
    for r in rows:
        key = (r["org"], r["y"])
        if kept.get(key, 0) >= limit:
            continue
        kept[key] = kept.get(key, 0) + 1
        out.append({"org": r["org"], "year": r["y"], "p": r["p"], "a": r["x"], "b": r["z"],
                    "shared": r["shared"]})
    return out


# Where a tender stopped, derived from the Tender Summary Reports page the
# stage sweep already collects (707,103 tenders carry one, 97.5%). The portal's
# own status listing records this too, but the enumerator keeps only the
# cancellation and discards the rest, so the summary is the better source.
#
# Ordered as the process runs. A complaint about a body "hiding bidder
# information" is in practice a claim about this distribution: tenders piling
# up at "to be opened" and never reaching AOC.
STAGE_ORDER = ["To be opened", "Bid opening", "Technical evaluation",
               "Financial evaluation", "AOC", "Cancelled", "No stage record"]

_STAGE_SQL = """CASE
  WHEN t.cancelled_at IS NOT NULL THEN 'Cancelled'
  WHEN json_extract(t.stage_summary_json,'$.stages.aoc') IS NOT NULL THEN 'AOC'
  WHEN json_extract(t.stage_summary_json,'$.stages.finance_evaluation') IS NOT NULL
       THEN 'Financial evaluation'
  WHEN json_extract(t.stage_summary_json,'$.stages.technical_evaluation') IS NOT NULL
       THEN 'Technical evaluation'
  WHEN json_extract(t.stage_summary_json,'$.stages.bid_opening') IS NOT NULL
       THEN 'Bid opening'
  WHEN t.stage_summary_json IS NOT NULL THEN 'To be opened'
  ELSE 'No stage record' END"""


def stage_flow(matrix: list[dict], orgs: list[str]) -> list[dict]:
    """How far tenders got, by department, office and year.

    Carries the office as well as the department because that is the level a
    complaint names — "Tambaram City Municipal Corporation", not its parent
    directorate — and the office is where a stall would actually sit.

    Read with the year in mind. A recent window naturally shows most tenders at
    early stages simply because reaching AOC takes months, so "almost none have
    reached AOC" is only evidence of a stall when older years of the same body
    reached it and a recent one has not.
    """
    # Aggregated to department x year x stage. Carrying the office as well
    # pushed the page payload to 1.7 MB, almost all of it the same long
    # department and office names repeated across 7,233 rows; the comparison
    # section already answers office-level questions through body_stats.
    keep = set(orgs)
    acc: dict = {}
    for r in matrix:
        if r["org"] not in keep:
            continue
        k = (r["org"], r["year"], r["p"], r["stage"])
        acc[k] = acc.get(k, 0) + r["n"]
    return [{"org": k[0], "year": k[1], "p": k[2], "stage": k[3], "n": v}
            for k, v in acc.items()]


# A "body" is a chain prefix, so it can be a whole department ("Corporation of
# Chennai") or one local body inside one ("MAWS||Avadi Municipality"). The
# comparison works on these because the thing a complaint names is usually a
# city corporation, and most of them are offices under MAWS or the Directorate
# of Municipal Administration rather than departments in their own right.
#
# Two traps, both present in the data, both avoided by matching the full prefix
# rather than the name:
#
#   * Avadi is "MAWS||Avadi Municipality". It became a corporation in 2019 but
#     the portal still files it as a municipality, so searching for
#     "Corporation" misses it entirely.
#   * "Madurai Corporation" and "Coimbatore Corporation" also appear under
#     Tamilnadu State Transport Corporation. Those are bus divisions, not the
#     city corporations, and folding them together would merge two unrelated
#     bodies.
MIN_BODY_TENDERS = 400


def bodies(conn, limit: int = 40) -> list[dict]:
    """Departments plus the local bodies inside them, as selectable entities."""
    out = []
    for org in top_orgs(conn, TOP_ORGS):
        out.append({"key": org, "label": org, "kind": "department"})

    unit = ("CASE WHEN instr(substr(organisation_chain,"
            "                     instr(organisation_chain,'||')+2),'||')>0"
            " THEN substr(substr(organisation_chain,"
            "                    instr(organisation_chain,'||')+2),1,"
            "             instr(substr(organisation_chain,"
            "                    instr(organisation_chain,'||')+2),'||')-1)"
            " ELSE substr(organisation_chain,"
            "             instr(organisation_chain,'||')+2) END")
    rows = conn.execute(
        f"SELECT {_org_expr()} org, {unit} unit, COUNT(*) n FROM tenders"
        "  WHERE organisation_chain LIKE '%||%'"
        "    AND published_date IS NOT NULL AND substr(published_date,1,4) >= ?"
        f"  AND ({unit} LIKE '%Municipal Corporation%'"
        f"       OR {unit} LIKE '%City Municipal%'"
        f"       OR {unit} LIKE '%Municipality%')"
        "  GROUP BY org, unit HAVING n >= ?"
        "  ORDER BY n DESC LIMIT ?",
        (FIRST_YEAR, MIN_BODY_TENDERS, limit)).fetchall()
    for r in rows:
        key = f"{r['org']}||{r['unit']}"
        out.append({"key": key, "label": (r["unit"] or "").strip(),
                    "kind": "local body", "parent": r["org"], "n": r["n"]})
    return out


def stage_matrix(conn, orgs: list[str]) -> list[dict]:
    """One pass over the archive: department, office, year, stage, count.

    Both the department view and the body comparison are derived from this in
    Python. Running a prefix query per body instead took 129s for 54 bodies —
    the same work, 54 times — against 43s for this single grouped scan.
    """
    ph = ",".join("?" * len(orgs))
    unit = ("CASE WHEN instr(substr(t.organisation_chain,"
            "                     instr(t.organisation_chain,'||')+2),'||')>0"
            " THEN substr(substr(t.organisation_chain,"
            "                    instr(t.organisation_chain,'||')+2),1,"
            "             instr(substr(t.organisation_chain,"
            "                    instr(t.organisation_chain,'||')+2),'||')-1)"
            " ELSE substr(t.organisation_chain,"
            "             instr(t.organisation_chain,'||')+2) END")
    rows = conn.execute(
        f"SELECT {_org_expr('t.organisation_chain')} org, {unit} unit,"
        f"       substr(t.published_date,1,4) y, {_part('t.published_date')} p,"
        f"       {_STAGE_SQL} stage, COUNT(*) n"
        "   FROM tenders t"
        "  WHERE t.published_date IS NOT NULL"
        "    AND substr(t.published_date,1,4) >= ?"
        "    AND t.organisation_chain IS NOT NULL"
        # Scoped to the departments the page can actually select, including the
        # parents of every listed local body. Scanning all 400-odd departments
        # built a matrix the page then threw away, and the build peaked at
        # 1,998 MB against the web process's 2 GB ceiling — so /db OOM-killed
        # the whole site on every cache miss.
        f"   AND {_org_expr('t.organisation_chain')} IN ({ph})"
        "  GROUP BY org, unit, y, p, stage", (FIRST_YEAR, *orgs)).fetchall()
    return [{"org": r["org"], "unit": (r["unit"] or "").strip() or "(unnamed office)",
             "year": r["y"], "p": r["p"], "stage": r["stage"], "n": r["n"]} for r in rows]


def body_stats(matrix: list[dict], keys: list[str]) -> list[dict]:
    """Per body, per year, per stage — folded out of the single matrix pass.

    A department key covers every office under it; a local-body key
    ("MAWS||Avadi Municipality") covers only itself.
    """
    want = {}
    for k in keys:
        if "||" in k:
            org, unit = k.split("||", 1)
            want.setdefault((org, unit), []).append(k)
        else:
            want.setdefault((k, None), []).append(k)
    acc: dict = {}
    for r in matrix:
        for key in (want.get((r["org"], r["unit"]), []) +
                    want.get((r["org"], None), [])):
            a = acc.setdefault((key, r["year"], r["p"], r["stage"]), 0)
            acc[(key, r["year"], r["p"], r["stage"])] = a + r["n"]
    # Indexed by position in `keys` rather than by the key itself: a body key
    # is a full chain prefix and repeating it across 1,713 rows is most of the
    # payload for no information.
    pos = {k: i for i, k in enumerate(keys)}
    return [{"b": pos[k[0]], "year": k[1], "p": k[2], "stage": k[3], "n": v}
            for k, v in acc.items()]


def build(conn) -> dict:
    """Everything the organisation half of /db needs, in one pass."""
    from .procurement_collusion import build as collusion
    orgs = top_orgs(conn)
    _bodies = bodies(conn)
    # Every department the page can select, plus the parent of every local
    # body, so one scan covers the department view and the comparison.
    _scope = sorted({*orgs, *(b.get("parent") for b in _bodies if b.get("parent"))})
    _matrix = stage_matrix(conn, _scope)
    return {
        "years": available_years(conn),
        "orgs": orgs,
        "matrix": org_matrix(conn, orgs),
        "units": org_units(conn, orgs),
        "profile": org_profile(conn, orgs),
        "bidders": org_bidders(conn, orgs),
        "characteristics": characteristics(conn),
        "win_rates": win_rates_by_year(conn),
        "pairs": pairs_by_year(conn),
        "spread": spread_by(conn, orgs),
        "savings": savings_by(conn, orgs),
        "org_pairs": pairs_by_org(conn, orgs),
        "stage_flow": stage_flow(_matrix, orgs),
        "stage_order": STAGE_ORDER,
        "bodies": _bodies,
        "body_stats": body_stats(_matrix, [b["key"] for b in _bodies]),
        "collusion": collusion(conn, orgs),
    }
