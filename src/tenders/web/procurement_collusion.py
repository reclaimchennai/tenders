"""Identical bids, threshold quoting and rejected cheaper bids, for /db.

Written after The Times of India reported on 6 October 2026 ("Contractor
cartels pre-fix tenders in city corporation", Omjasvin M.D.) that firms bidding
for Greater Chennai Corporation works were quoting identical amounts. The
article named five tenders. All five are in this archive and their bid figures
match the article to the rupee, so the question this module answers is the one
the article could not: how often does this happen, where, who does it, and is
Chennai different from everyone else.

What is measured, and what each measure can and cannot show:

**Identical quotes.** Two or more firms in one tender whose priced bids are the
same to the paisa. Not proof of collusion on its own. In a percentage-rate
tender every firm quotes a percentage above or below the same estimate, so two
firms that independently pick "-4.99%" produce identical amounts automatically.
That is why the discount at which identical quotes sit is carried alongside.

**Discount clustering.** Where bids sit against the department's estimate. A
Corporation official quoted in the article said a bid more than 5% below the
estimate carries an additional security deposit, with a larger one past 15%.
If that rule is what drives quoting, bids pile up just inside 5% and 15%, and
they do: of the Corporation's priced bids, the quoted percentages typed by the
firms themselves are -4.99 (817) and -14.99 (800) far more than any other
below-estimate figure (-19.99 is next at 66). The rule explains the pile-up. It
does not explain why nobody undercuts it, which is what competition would do.

**Cover-bid shape.** Several firms tied at one price, losing to one firm at a
lower one: in 2026_CoC_689091_1 four firms quoted -4.99% and one quoted
-14.99% and won. Counted separately from a tie at the lowest price, because the
two mean different things — a tie at L1 hands the choice of winner to the
department, a tied losing group is the shape cover bidding leaves behind.

**Cheaper bid rejected at technical stage.** A bid priced below every accepted
one, rejected as technically unqualified. Each one has an ordinary explanation
(missing documents, experience) and the page says so; the count and the money
are offered against a baseline, not as a finding.

**Not measured, deliberately.** The stage timestamps show technical
evaluation recorded after the finance opening in 99% of all Corporation tenders
since 2024, so "disqualified after prices were seen" cannot be read from them.
An earlier draft of this analysis said otherwise; the baseline is what showed
it is the portal's normal workflow, not a signal.
"""

from __future__ import annotations

import itertools
import logging
import re

from .procurement_org import FIRST_YEAR

log = logging.getLogger(__name__)

# The five tenders the article named, in the order it discussed them.
ARTICLE_TENDERS = ["2026_CoC_689164_1", "2026_CoC_689178_1", "2026_CoC_689091_1",
                   "2026_CoC_690495_1", "2026_CoC_690434_1"]

# Discount histogram: half-percent bins centred on whole and half percents, so
# a -4.99% quote lands in the bin labelled 5. The estimate on the tender row is
# the portal's rounded figure (463,000 against 463,213.57 in the finance
# summary for 690495), which moves a computed discount by a few hundredths —
# fine at this resolution, and why it is not finer.
HIST_LO, HIST_HI, HIST_STEP = -10.0, 30.0, 0.5
HIST_BINS = int((HIST_HI - HIST_LO) / HIST_STEP) + 1

# A bid this far from the estimate is a unit error, not a price: one Corporation
# bid is recorded as 2,024,479,807, which is its own tender number, and alone it
# turned ₹2.9 crore of rejected-cheaper-bid cost into ₹205 crore.
PLAUSIBLE_LO, PLAUSIBLE_HI = 0.5, 1.5

# Within this of the estimate counts as "at par". Firms quoting the estimate
# itself is the one identical quote with an obvious innocent reading.
AT_PAR_PCT = 0.25

TOP_PAIRS = 15
TOP_GROUPS = 12
EXAMPLES_PER_ORG = 25


def _org(chain: str | None) -> str:
    return (chain or "").split("||", 1)[0]


def _part(date: str) -> str:
    return "J" if date[5:7] <= "03" else "A"


def _bin(disc: float) -> int | None:
    if disc < HIST_LO - HIST_STEP / 2 or disc > HIST_HI + HIST_STEP / 2:
        return None
    return int(round((disc - HIST_LO) / HIST_STEP))


def _plausible(v: float, est: float | None) -> bool:
    return bool(est) and PLAUSIBLE_LO * est <= v <= PLAUSIBLE_HI * est


def build(conn, orgs: list[str]) -> dict:
    """One streamed pass over every priced bid since FIRST_YEAR.

    Streamed by tender rather than fetched: 680k priced bids held at once is a
    few hundred MB in a build that already peaks near 1.9 GB.
    """
    keep = set(orgs)
    stats: dict[tuple, dict] = {}
    hist: dict[tuple, list] = {}
    pairs: dict[tuple, int] = {}
    groups: dict[tuple, list] = {}
    examples: dict[str, list] = {o: [] for o in orgs}

    def stat(key):
        s = stats.get(key)
        if s is None:
            s = stats[key] = {"contested": 0, "ident": 0, "ident_disc": 0,
                              "l1tie": 0, "cover": 0, "allsame": 0,
                              "with_rej": 0, "lowrej": 0, "lowrej_extra": 0.0}
        return s

    def flush(bids):
        if len(bids) < 2:
            return
        tid, _, _, _, _, est, date, chain = bids[0]
        org = _org(chain)
        if org not in keep or not date or date[:4] < FIRST_YEAR:
            return
        y, p = date[:4], _part(date)
        s = stat((org, y, p))
        s["contested"] += 1

        h = hist.get((org, y, p))
        if h is None:
            h = hist[(org, y, p)] = [[0] * HIST_BINS, [0] * HIST_BINS]

        by_val: dict[float, list[str]] = {}
        for b in bids:
            by_val.setdefault(round(b[2], 2), []).append(b[1] or "")
        low = min(by_val)
        tied = {v: fs for v, fs in by_val.items() if len(fs) >= 2}

        for b in bids:
            if est and _plausible(b[2], est):
                i = _bin(100.0 * (est - b[2]) / est)
                if i is not None:
                    h[0][i] += 1
                    if round(b[2], 2) in tied:
                        h[1][i] += 1

        if tied:
            s["ident"] += 1
            if len(by_val) == 1:
                s["allsame"] += 1
            if low in tied:
                s["l1tie"] += 1
            if any(v != low for v in tied):
                s["cover"] += 1
            discs = [100.0 * (est - v) / est for v in tied
                     if est and _plausible(v, est)]
            if any(abs(d) > AT_PAR_PCT for d in discs):
                s["ident_disc"] += 1
            for v, fs in tied.items():
                firms = sorted(set(fs))
                if len(firms) < 2:
                    continue
                for a, b2 in itertools.combinations(firms, 2):
                    k = (org, y, p, a, b2)
                    pairs[k] = pairs.get(k, 0) + 1
                g = groups.setdefault((org, y, p, tuple(firms)), [0, []])
                g[0] += 1
                if len(g[1]) < 3:
                    g[1].append(tid)
            ex = examples[org]
            biggest = max(tied, key=lambda v: len(tied[v]))
            ex.append({"t": tid, "year": y, "p": p, "date": date[:10],
                       "est": est, "n": len(bids),
                       "v": biggest, "k": len(tied[biggest]),
                       "disc": (round(100.0 * (est - biggest) / est, 2)
                                if est and _plausible(biggest, est) else None),
                       "l1": biggest == low,
                       "firms": sorted(set(tied[biggest]))})

        acc = [b[2] for b in bids if (b[4] or "").startswith("Accepted")]
        rej = [b[2] for b in bids if (b[4] or "").startswith("Rejected-Tech")]
        if acc and rej:
            s["with_rej"] += 1
            lo_a, lo_r = min(acc), min(rej)
            if lo_r < lo_a and _plausible(lo_a, est) and _plausible(lo_r, est):
                s["lowrej"] += 1
                s["lowrej_extra"] += lo_a - lo_r

    cur = conn.execute(
        "SELECT b.tender_id, b.bidder, b.value_num, b.rank, b.status,"
        "       t.tender_value_num, t.published_date, t.organisation_chain"
        "  FROM tender_bids b JOIN tenders t ON t.tender_id = b.tender_id"
        " WHERE b.value_num > 0 AND t.published_date >= ?"
        " ORDER BY b.tender_id", (FIRST_YEAR,))
    current, bids = None, []
    for r in cur:
        row = tuple(r)
        if row[0] != current:
            flush(bids)
            current, bids = row[0], []
        bids.append(row)
    flush(bids)

    # Keep the newest examples per department; the page filters by year.
    titles_for = []
    for org, ex in examples.items():
        ex.sort(key=lambda e: e["date"], reverse=True)
        del ex[EXAMPLES_PER_ORG:]
        titles_for.extend(e["t"] for e in ex)
    titles = {}
    for i in range(0, len(titles_for), 500):
        chunk = titles_for[i:i + 500]
        ph = ",".join("?" * len(chunk))
        for r in conn.execute(f"SELECT tender_id, title FROM tenders"
                              f" WHERE tender_id IN ({ph})", chunk):
            titles[r[0]] = r[1]
    for ex in examples.values():
        for e in ex:
            e["title"] = (titles.get(e["t"]) or "")[:160]

    oi = {o: i for i, o in enumerate(orgs)}
    out_pairs = _top_per_org_year(
        [{"o": oi[k[0]], "year": k[1], "p": k[2], "a": k[3], "b": k[4], "n": n}
         for k, n in pairs.items() if n >= 2], TOP_PAIRS)
    out_groups = _top_per_org_year(
        [{"o": oi[k[0]], "year": k[1], "p": k[2], "firms": list(k[3]), "n": v[0],
          "eg": v[1]} for k, v in groups.items() if v[0] >= 2], TOP_GROUPS)

    return {
        "orgs": orgs,
        "hist": {"lo": HIST_LO, "step": HIST_STEP,
                 "rows": [{"o": oi[k[0]], "year": k[1], "p": k[2],
                           "all": v[0], "ident": v[1]} for k, v in hist.items()]},
        "stats": [dict(o=oi[k[0]], year=k[1], p=k[2],
                       **{**v, "lowrej_extra": round(v["lowrej_extra"])})
                  for k, v in stats.items()],
        "pairs": out_pairs,
        "groups": out_groups,
        "examples": {oi[o]: ex for o, ex in examples.items() if ex},
        "article": article(conn),
    }


def _top_per_org_year(rows: list[dict], limit: int) -> list[dict]:
    rows.sort(key=lambda r: (r["o"], r["year"], -r["n"]))
    kept: dict[tuple, int] = {}
    out = []
    for r in rows:
        k = (r["o"], r["year"])
        if kept.get(k, 0) >= limit:
            continue
        kept[k] = kept.get(k, 0) + 1
        out.append(r)
    return out


# A finance summary row: estimated amount, the firm's quoted percentage, then
# the amount. The percentage is what the firm actually typed, which a ratio
# against the tender's rounded estimate only approximates.
_QUOTE = r"(\d+\.\d{2})\s+(-?\d+(?:\.\d+)?)\s+%s"


def _quoted_pcts(texts: list[str], values: list[float]) -> dict[float, tuple]:
    found: dict[float, tuple] = {}
    for v in values:
        pat = re.compile(_QUOTE % re.escape(f"{v:.2f}"))
        for tx in texts:
            m = pat.search(tx)
            if m:
                found[round(v, 2)] = (float(m.group(1)), m.group(2))
                break
    return found


def article(conn) -> dict:
    """The five tenders the article named, with every bid and its quoted
    percentage, plus how often each firm in them has quoted identically before.
    """
    tenders = []
    firms: set[str] = set()
    for tid in ARTICLE_TENDERS:
        t = conn.execute(
            "SELECT tender_id, title, tender_value_num, published_date,"
            "       organisation_chain, closing_date FROM tenders WHERE tender_id=?",
            (tid,)).fetchone()
        if t is None:
            tenders.append({"t": tid, "missing": True})
            continue
        bids = [dict(r) for r in conn.execute(
            "SELECT bid_number, bidder, status, remarks, value_num, rank"
            "  FROM tender_bids WHERE tender_id=? ORDER BY value_num, bidder", (tid,))]
        docs = [dict(r) for r in conn.execute(
            "SELECT d.id, d.filename, x.text FROM documents d"
            "  LEFT JOIN doc_text x ON x.document_id=d.id"
            " WHERE d.tender_id=? AND d.section='Stage summary'"
            "   AND d.status='captured' ORDER BY d.filename", (tid,))]
        texts = [d["text"] for d in docs if d["text"] and len(d["text"]) > 100]
        # The Zone 14 finance summaries are signed scans carrying one line of
        # remark: "Five Tenders received L1 is Awarded" is the sentence the
        # article quoted, and it is in this archive. Carried so the page can
        # show it beside the bids it describes.
        remarks = [" ".join(d["text"].split("\n")[0].split())
                   for d in docs if d["text"] and d["filename"].startswith("finance_")
                   and d["text"].split("\n")[0].strip()]
        pcts = _quoted_pcts(texts, [b["value_num"] for b in bids if b["value_num"]])
        counts: dict[float, int] = {}
        for b in bids:
            if b["value_num"]:
                counts[round(b["value_num"], 2)] = counts.get(round(b["value_num"], 2), 0) + 1
        low = min(counts) if counts else None
        for b in bids:
            v = round(b["value_num"], 2) if b["value_num"] else None
            got = pcts.get(v)
            b["pct"] = got[1] if got else None
            b["est"] = got[0] if got else None
            b["same"] = counts.get(v, 0) if v is not None else 0
            b["lowest"] = v == low
            firms.add(b["bidder"])
        tenders.append({"t": tid, "title": t["title"], "est": t["tender_value_num"],
                        "date": (t["published_date"] or "")[:10],
                        "office": (t["organisation_chain"] or "").split("||")[1:2],
                        "bids": bids, "remarks": remarks,
                        "docs": [{"id": d["id"], "name": d["filename"]} for d in docs]})
    return {"tenders": tenders, "firms": firm_history(conn, sorted(firms))}


def firm_history(conn, firms: list[str]) -> list[dict]:
    """For each named firm: Corporation tenders entered with a priced bid, how
    many of those had it quoting the same amount as another firm, and who it
    most often matched."""
    out = []
    for f in firms:
        rows = conn.execute(
            "SELECT a.tender_id, a.value_num,"
            "       (SELECT group_concat(b.bidder, char(31)) FROM tender_bids b"
            "         WHERE b.tender_id = a.tender_id AND b.bidder <> a.bidder"
            "           AND round(b.value_num,2) = round(a.value_num,2)) same"
            "  FROM tender_bids a JOIN tenders t ON t.tender_id = a.tender_id"
            " WHERE a.bidder = ? AND a.value_num > 0"
            "   AND t.organisation_chain >= 'Corporation of Chennai'"
            "   AND t.organisation_chain < 'Corporation of Chennaj'"
            "   AND t.published_date >= ?", (f, FIRST_YEAR)).fetchall()
        partners: dict[str, int] = {}
        ident = 0
        for r in rows:
            if r["same"]:
                ident += 1
                for p in r["same"].split(chr(31)):
                    partners[p] = partners.get(p, 0) + 1
        top = sorted(partners.items(), key=lambda kv: -kv[1])[:4]
        out.append({"firm": f, "priced": len(rows), "ident": ident,
                    "partners": [{"firm": k, "n": n} for k, n in top]})
    return out
