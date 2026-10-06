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


# Remark classes for a technically rejected bid. The remark is free text typed
# by the evaluating office; a rejection whose own remark reads "Qualified", or
# names a price rank, gives no technical reason at all.
REMARK_CLASSES = ["Says qualified", "Names a price rank", "Says not qualified",
                  "Other reason", "No remark"]


def _remark_class(r: str | None) -> str:
    t = re.sub(r"[^a-z0-9 ]", " ", (r or "").lower()).strip()
    if not t:
        return "No remark"
    if re.fullmatch(r"(l|h)\s*\d+|rank\s*\d+", t):
        return "Names a price rank"
    if re.search(r"\b(not|non|dis)\s*(technically\s*)?(qualif|eligib)", t):
        return "Says not qualified"
    if re.fullmatch(r"(technically\s*)?qualified|accept(ed)?|ok", t):
        return "Says qualified"
    return "Other reason"


# Turn-taking: two firms that keep meeting and between them win nearly every
# time, each a fair share. Counted only in tenders with at most this many priced
# bids, past which a pair meeting means little and the pair count explodes.
TURN_MAX_FIELD = 8
TURN_MIN_TOGETHER = 15
TURN_SHARE = 0.8
TURN_EACH = 0.2
TOP_TURNS = 25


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
    cases: list[dict] = []
    remarks: dict[tuple, dict] = {}
    turns: dict[tuple, list] = {}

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
        tid, _, _, _, _, est, date, chain, _ = bids[0]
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

        acc = [b for b in bids if (b[4] or "").startswith("Accepted")]
        rej = [b for b in bids if (b[4] or "").startswith("Rejected-Tech")]
        if rej:
            rk = remarks.setdefault((org, y, p), {"all": {}, "case": {}})
            for b in rej:
                c = _remark_class(b[8])
                rk["all"][c] = rk["all"].get(c, 0) + 1
        if acc and rej:
            s["with_rej"] += 1
            la = min(acc, key=lambda b: b[2])
            lr = min(rej, key=lambda b: b[2])
            if lr[2] < la[2] and _plausible(la[2], est) and _plausible(lr[2], est):
                s["lowrej"] += 1
                s["lowrej_extra"] += la[2] - lr[2]
                c = _remark_class(lr[8])
                rk["case"][c] = rk["case"].get(c, 0) + 1
                parts = (chain or "").split("||")
                cases.append({
                    "t": tid, "o": org, "year": y, "p": p, "date": date[:10],
                    "office": parts[1].strip() if len(parts) > 1 else "",
                    "est": est, "rej": lr[1], "rv": lr[2], "remark": lr[8] or "",
                    "rclass": c, "acc": la[1], "av": la[2],
                    "below": sum(1 for b in rej if b[2] < la[2]),
                    "n": len(bids),
                    "tied": sum(1 for b in acc if round(b[2], 2) == round(la[2], 2))})

        # Turn-taking. The winner is the lowest priced bid when it is
        # unique; a tie has no winner to credit.
        if len(bids) <= TURN_MAX_FIELD:
            ordered = sorted(bids, key=lambda b: b[2])
            win = ordered[0][1] if ordered[0][2] < ordered[1][2] else None
            names = sorted({b[1] for b in bids if b[1]})
            two = len(names) == 2
            for a, b2 in itertools.combinations(names, 2):
                k = (org, a, b2, y, p)
                t = turns.get(k)
                if t is None:
                    t = turns[k] = [0, 0, 0, 0, 0]
                t[0] += 1
                if win == a:
                    t[1] += 1
                elif win == b2:
                    t[2] += 1
                if two:
                    t[3] += 1

    cur = conn.execute(
        "SELECT b.tender_id, b.bidder, b.value_num, b.rank, b.status,"
        "       t.tender_value_num, t.published_date, t.organisation_chain,"
        "       b.remarks"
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

    # Turn-taking pairs qualify on their whole record, then are carried per
    # period so the page can still filter by year.
    total: dict[tuple, list] = {}
    for (org, a, b2, y, p), t in turns.items():
        tt = total.setdefault((org, a, b2), [0, 0, 0, 0])
        for i in range(4):
            tt[i] += t[i]
    keep_pairs = {k for k, t in total.items()
                  if t[0] >= TURN_MIN_TOGETHER and t[1] + t[2] >= TURN_SHARE * t[0]
                  and min(t[1], t[2]) >= TURN_EACH * t[0]}
    ranked = sorted(keep_pairs, key=lambda k: -total[k][0])
    per_org: dict[str, int] = {}
    chosen = set()
    for k in ranked:
        if per_org.get(k[0], 0) < TOP_TURNS:
            per_org[k[0]] = per_org.get(k[0], 0) + 1
            chosen.add(k)
    out_turns = [{"o": oi[org], "a": a, "b": b2, "year": y, "p": p,
                  "n": t[0], "wa": t[1], "wb": t[2], "two": t[3]}
                 for (org, a, b2, y, p), t in turns.items() if (org, a, b2) in chosen]
    turns.clear()
    turn_counts = {}
    for k in keep_pairs:
        turn_counts[oi[k[0]]] = turn_counts.get(oi[k[0]], 0) + 1

    titles_c = {}
    ids = [c["t"] for c in cases]
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        ph = ",".join("?" * len(chunk))
        for r in conn.execute(f"SELECT tender_id, title FROM tenders"
                              f" WHERE tender_id IN ({ph})", chunk):
            titles_c[r[0]] = (r[1] or "")[:140]
    for c in cases:
        c["title"] = titles_c.get(c["t"], "")
        c["o"] = oi[c["o"]]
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
        "cases": cases,
        "remark_classes": REMARK_CLASSES,
        "remarks": [{"o": oi[k[0]], "year": k[1], "p": k[2], **v}
                    for k, v in remarks.items()],
        "turns": out_turns,
        "turn_counts": turn_counts,
        "turn_rule": {"min": TURN_MIN_TOGETHER, "share": TURN_SHARE,
                      "each": TURN_EACH, "field": TURN_MAX_FIELD},
        "same_owner": same_owner(conn),
        "ward_batches": ward_batches(conn),
        "ward_stats": ward_stats(conn),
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


def same_owner(conn) -> list[dict]:
    """Bidders in one tender printed with the same tax registration, and how
    often the two names have met anywhere in the archive."""
    from ..tax_ids import GST_VERIFIED, shared

    out = []
    for e in shared(conn):
        rows = conn.execute(
            "SELECT x.tender_id, x.value_num va, y.value_num vb,"
            "       (SELECT count(*) FROM tender_bids z WHERE z.tender_id = x.tender_id) n,"
            "       t.organisation_chain oc, t.published_date pd"
            "  FROM tender_bids x JOIN tender_bids y"
            "    ON y.tender_id = x.tender_id AND y.bidder = ?"
            "  JOIN tenders t ON t.tender_id = x.tender_id"
            " WHERE x.bidder = ?", (e["b"], e["a"])).fetchall()
        wa = wb = two = 0
        years: dict[str, list] = {}
        offices: dict[str, int] = {}
        won_value = 0.0
        for r in rows:
            # [met, a lowest, b lowest, both priced]. Before 2022 most of
            # these tenders carry no published prices, so "won" is unknown
            # for them rather than lost, and the page has to say so.
            yr = years.setdefault((r["pd"] or "")[:4], [0, 0, 0, 0])
            yr[0] += 1
            off = ((r["oc"] or "").split("||") + [""])[1].strip()
            offices[off] = offices.get(off, 0) + 1
            if r["n"] == 2:
                two += 1
            if r["va"] and r["vb"]:
                yr[3] += 1
            if r["va"] and r["vb"] and r["va"] != r["vb"]:
                low = min(r["va"], r["vb"])
                lowest = conn.execute("SELECT min(value_num) FROM tender_bids"
                                      " WHERE tender_id=? AND value_num > 0",
                                      (r["tender_id"],)).fetchone()[0]
                if lowest == low:
                    won_value += low
                    if r["va"] < r["vb"]:
                        wa += 1
                        yr[1] += 1
                    else:
                        wb += 1
                        yr[2] += 1
        out.append({**e, "verified": GST_VERIFIED.get(e["gstin_a"]),
                    "together": len(rows), "wins_a": wa, "wins_b": wb,
                    "two_only": two, "won_value": round(won_value),
                    "years": years,
                    "offices": sorted(offices.items(), key=lambda kv: -kv[1])[:3]})
    return out


# Ward numbers as the titles write them: "DIVISION-181", "Div-155", "Dn 150",
# "Ward 12". The portal calls them divisions; Chennai calls them wards.
WARD_RE = re.compile(r"\b(?:DIVISION|DIVN|DIV|DN|WARD)\s*[-.:]?\s*(?:NO\.?\s*)?(\d{1,3})\b", re.I)
_STREET_RE = re.compile(r"(?:PORTION|MADE BY CMWSSB|CMWSSB)\s+(?:AT|IN)\s+(.+?)\s+(?:IN\s+)?(?:DIVISION|DIVN|DIV|DN|WARD)\b",
                        re.I)
BATCH_MIN_TENDERS = 4
BATCH_MIN_BIDS = 8
BATCH_SHOWN = 10


def _at_line(p: float) -> bool:
    return abs(p - 4.99) <= 0.02 or abs(p - 14.99) <= 0.02 or abs(p - 15.0) <= 0.02


def ward_batches(conn) -> dict:
    """Road-cut restorations the Corporation published as same-day batches,
    one tender per street, grouped by office, day and ward.

    Two measures per batch: the share of bids sitting exactly at 4.99% or
    14.99% below the estimate, and the firms that bid on every street in it.
    Division 181 on 28 July 2026 is the extreme of the first; the second is
    common, and is the shape of a market already divided up.
    """
    rows = conn.execute(
        "SELECT t.tender_id, substr(t.published_date,1,10) d, t.organisation_chain oc,"
        "       t.title, t.tender_value_num est FROM tenders t"
        " WHERE t.organisation_chain >= 'Corporation of Chennai'"
        "   AND t.organisation_chain < 'Corporation of Chennaj'"
        "   AND t.published_date >= '2022' AND upper(t.title) LIKE '%ROAD CUT%'").fetchall()
    groups: dict[tuple, list] = {}
    for r in rows:
        m = WARD_RE.search(r["title"] or "")
        if m:
            groups.setdefault((r["d"], r["oc"], int(m.group(1))), []).append(r)
    batches = []
    for (day, oc, ward), ts in groups.items():
        if len(ts) < BATCH_MIN_TENDERS:
            continue
        tenders, firms, bids, line, ties = [], {}, 0, 0, 0
        for t in sorted(ts, key=lambda x: x["tender_id"]):
            bs = conn.execute("SELECT bidder, value_num, rank FROM tender_bids"
                              " WHERE tender_id=? AND value_num > 0", (t["tender_id"],)).fetchall()
            if not t["est"]:
                continue
            m = _STREET_RE.search(t["title"] or "")
            # No street in the title: show the tender ID as published, not
            # title-cased ("2026_Coc_685535_1" read as a street name).
            street = (re.sub(r"(\d)(St|Nd|Rd|Th)\b", lambda x: x.group(1) + x.group(2).lower(),
                             m.group(1).strip().title()) if m else t["tender_id"])
            row = []
            for b in bs:
                p = round(100 * (t["est"] - b["value_num"]) / t["est"], 2)
                row.append({"bidder": b["bidder"], "pct": p, "rank": b["rank"]})
                firms[b["bidder"]] = firms.get(b["bidder"], 0) + 1
                bids += 1
                line += _at_line(p)
            if len(bs) >= 2 and len({round(b["value_num"], 2) for b in bs}) == 1:
                ties += 1
            tenders.append({"tender_id": t["tender_id"], "street": street,
                            "estimate": t["est"], "bids": row})
        if bids < BATCH_MIN_BIDS:
            continue
        n = len(tenders)
        everywhere = sorted(f for f, k in firms.items() if k == n)
        batches.append({"day": day, "office": (oc or "").split("||")[-1].replace(",CoC", "").strip(),
                        "ward": ward, "n": n, "bids": bids, "line": line, "ties": ties,
                        "everywhere": everywhere, "total": sum(t["estimate"] for t in tenders),
                        "firms": sorted(firms, key=lambda f: (-firms[f], f)),
                        "tenders": tenders})
    batches.sort(key=lambda b: (-(b["line"] / b["bids"]), -b["bids"]))
    shown = batches[:BATCH_SHOWN]
    # The batch the blog follows is always shown, whatever its rank.
    for b in batches:
        if b["ward"] == 181 and b["day"] == "2026-07-28" and b not in shown:
            shown.insert(0, b)
    summary = [{"day": b["day"], "ward": b["ward"], "office": b["office"], "n": b["n"],
                "bids": b["bids"], "line": b["line"], "ties": b["ties"],
                "everywhere": len(b["everywhere"])} for b in batches]
    return {"shown": shown, "all": summary,
            "rule": {"min_tenders": BATCH_MIN_TENDERS, "min_bids": BATCH_MIN_BIDS}}


def ward_stats(conn) -> list[dict]:
    """Per ward, per year: what the map colours. Corporation of Chennai only,
    since the ward is read from the title ("DIVISION-181", "Dn 150", ...) and
    other bodies number their wards differently. About three in four contested
    Corporation tenders name a ward; the rest are city-wide or unnamed, and are
    left off the map rather than guessed.
    """
    acc: dict[tuple, dict] = {}
    cur = conn.execute(
        "SELECT t.tender_id, t.title, t.published_date, t.tender_value_num,"
        "       b.bidder, b.value_num, b.status"
        "  FROM tenders t JOIN tender_bids b ON b.tender_id = t.tender_id"
        " WHERE t.organisation_chain >= 'Corporation of Chennai'"
        "   AND t.organisation_chain < 'Corporation of Chennaj'"
        "   AND t.published_date >= ? AND b.value_num > 0"
        " ORDER BY t.tender_id", (FIRST_YEAR,))

    def flush(rows):
        if len(rows) < 2:
            return
        m = WARD_RE.search(rows[0][1] or "")
        if not m or not 1 <= int(m.group(1)) <= 200:
            return
        date, est = rows[0][2], rows[0][3]
        k = (int(m.group(1)), date[:4], _part(date))
        a = acc.setdefault(k, {"contested": 0, "ident": 0, "bids": 0, "line": 0, "lowrej": 0})
        a["contested"] += 1
        vals = [round(r[5], 2) for r in rows]
        if len(set(vals)) < len(vals):
            a["ident"] += 1
        for r in rows:
            if est and _plausible(r[5], est):
                a["bids"] += 1
                a["line"] += _at_line(100 * (est - r[5]) / est)
        acc_b = [r[5] for r in rows if (r[6] or "").startswith("Accepted")]
        rej_b = [r[5] for r in rows if (r[6] or "").startswith("Rejected-Tech")]
        if acc_b and rej_b and min(rej_b) < min(acc_b):
            a["lowrej"] += 1

    current, rows = None, []
    for r in cur:
        if r[0] != current:
            flush(rows)
            current, rows = r[0], []
        rows.append(tuple(r))
    flush(rows)
    # Rows as arrays, not objects: 2,000-odd rows with repeated key names were
    # 206 KB of payload for a map that needs five numbers per ward and year.
    # Order: [ward, year, part, contested, identical, bids, on the line, cheaper rejected]
    return [[k[0], k[1], k[2], v["contested"], v["ident"], v["bids"], v["line"], v["lowrej"]]
            for k, v in acc.items()]
