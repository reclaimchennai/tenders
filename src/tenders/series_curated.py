"""Recurring purchases curated by hand, where getting the series exactly right
matters more than finding it automatically.

Every figure here is either read from a document this archive holds (cited by
document id, with the words it was read from) or labelled as reported
elsewhere. The bid rates themselves are not here: they come from the portal's
comparative charts (series.read_item_rates), so they cannot drift from it.

To add a series: list its tenders and the year each is for, say how to tell
its items apart, and add any final prices, quantities and notes with the
document each came from. series.build() picks it up on the next run.
"""

from __future__ import annotations

BICYCLES = {
    "series_id": "tn-free-bicycles",
    "label": "Free bicycles for Class 11 students",
    "org": "Directorate of Backward Classes Welfare",
    "note": ("Tendered each year by the Directorate of Backward Classes Welfare for "
             "Class 11 students in Government and aided schools, on behalf of the Backward "
             "Classes, Most Backward Classes, Adi Dravidar Welfare and School Education "
             "departments. Each year's purchase is a fixed rate contract: after the bids are "
             "opened a Purchase Committee negotiates, and the agreed rate is offered to more "
             "than one maker (Rule 31-A of the Rules, 2000)."),
    "members": {
        "2024_DBCW_446940_1": 2024,
        "2025_DBCW_574802_1": 2025,
        "2026_DBCW_698548_1": 2026,
    },
    "items": [
        {"key": "boy", "label": "Boy's bicycle", "match": r"\bboy"},
        {"key": "girl", "label": "Girl's bicycle", "match": r"\bgirl"},
    ],
    # Final prices: what the department actually agreed to pay, after
    # negotiation, from its own purchase orders.
    "points": [
        {"fy": 2024, "item": "boy", "kind": "final", "value": 4900, "pre_tax": 4375,
         "tender_id": "2024_DBCW_446940_1", "doc_id": 4305107,
         "quote": "Boy's Rs.4900/-(Basic price Rs.4375+IGST 12% Rs.525)"},
        {"fy": 2024, "item": "girl", "kind": "final", "value": 4760, "pre_tax": 4250,
         "tender_id": "2024_DBCW_446940_1", "doc_id": 4305107,
         "quote": "Girl's Rs.4760/-(Basic price Rs.4250+IGST 12% Rs.510)"},
        {"fy": 2025, "item": "boy", "kind": "final", "value": 4900, "pre_tax": 4375,
         "tender_id": "2025_DBCW_574802_1", "doc_id": 58526,
         "quote": "Boy's Rs.4900/-(Basic price Rs.4375+IGST 12% Rs.525)"},
        {"fy": 2025, "item": "girl", "kind": "final", "value": 4760, "pre_tax": 4250,
         "tender_id": "2025_DBCW_574802_1", "doc_id": 58526,
         "quote": "Girl's Rs.4760/-(Basic price Rs.4250+IGST 12% Rs.510)"},
        # 2026-27: the bicycle alone, so the line compares with the years
        # before; the set with helmet and water bottle is in the notes.
        {"fy": 2026, "item": "boy", "kind": "final", "source": "Purchase Committee record", "value": 4587.45, "pre_tax": 4369,
         "tender_id": "2026_DBCW_698548_1", "doc_id": 5680235,
         "quote": ("9th round Dt:12.11.2026: Modern Bicycle - Boys (Hero VIPER 26T), fully "
                   "assembled 4,369.00 5% 218.45 4,587.45")},
        {"fy": 2026, "item": "girl", "kind": "final", "source": "Purchase Committee record", "value": 4457.57, "pre_tax": 4245.30,
         "tender_id": "2026_DBCW_698548_1", "doc_id": 5680235,
         "quote": ("9th round Dt:12.11.2026: Modern Bicycle - Girls (Hero AVIRA 26T), fully "
                   "assembled 4,245.30 5% 212.27 4,457.57")},
    ],
    # Years where what is bought changed, so a bid is not comparable with the
    # year before's: the chart starts a new line and the table gives no change.
    "breaks": {
        2026: "each item is now a set with a helmet and a water bottle (see notes)",
    },
    "quantities": [
        {"fy": 2026, "tender_id": "2026_DBCW_698548_1", "doc_id": 5680235,
         "boy": 237133, "girl": 295255, "total": 532388, "value": 2761977730,
         "basis": ("The Purchase Committee's resolution of 12 November 2026: \"the entire "
                   "tendered quantity of 2,37,133 Boys' and 2,95,255 Girls' Modern Bicycles along "
                   "with Helmet and Water Bottle\" from Hero Cycles; \"the total amount required "
                   "for 5,32,388 sets is Rs.276,19,77,730\". Value is for the sets (bicycle, "
                   "helmet and water bottle).")},
        {"fy": 2025, "tender_id": "2025_DBCW_574802_1", "doc_id": 58526,
         "boy": 164704 + 74263, "girl": 205109 + 89941, "total": 534017,
         "value": 2575376300,
         "basis": ("Two purchase orders in the same document: Avon Cycles 3,69,813 "
                   "(1,64,704 boys', 2,05,109 girls') and Hero Cycles 1,64,204 (74,263 boys', "
                   "89,941 girls'), for all four departments. Value at the final prices; it "
                   "agrees with the two 5% security deposits (Rs 8,91,68,422 and "
                   "Rs 3,96,00,393).")},
        {"fy": 2024, "tender_id": "2024_DBCW_446940_1", "doc_id": 4305107,
         "boy": 35230 + 52153, "girl": 46617 + 64781, "total": 198781, "value": None,
         "partial": True,
         "basis": ("Backward Classes Welfare's own share only: Avon Cycles 81,847 and Hero "
                   "Cycles 1,16,934. The same document carries orders for other departments "
                   "in annexures that are not read here, so this is not the year's total. The "
                   "order also says the 2023-24 numbers were used as a tentative indent, to be "
                   "revised.")},
    ],
    "notes": {
        "2024_DBCW_446940_1": [
            ("Bought under the fixed rate contract procedure of Rule 31-A, with the Government's "
             "prior approval in G.O.Ms.No.28 (BC, MBC & MW), 4 March 2024. The Purchase Committee "
             "negotiated and fixed boy's Rs 4,900 (Rs 4,375 + 12% IGST) and girl's Rs 4,760 "
             "(Rs 4,250 + 12% IGST), against L1 bids of Rs 5,705.28 and Rs 5,561.92."),
            ("Both makers given orders at the fixed rates, as Rule 31-A(2)(d) provides: Avon "
             "(L1 for boys') and Hero (L1 for girls')."),
            "Colour specified: metallic ocean blue with a golden line on frame and mudguards.",
        ],
        "2025_DBCW_574802_1": [
            ("Fixed rate contract again (G.O.Ms.No.34, 3 June 2025). The fixed rates came out at "
             "exactly the previous year's, boy's Rs 4,900 and girl's Rs 4,760, against L1 bids of "
             "Rs 5,488 and Rs 5,236. Rule 31-A(2)(b) and (c) compare the bids with the rates of "
             "the previous period."),
            "Hero Ecotech, a third bidder, was L3 on both items and rejected at the financial stage.",
        ],
        "2026_DBCW_698548_1": [
            ("Not compared with earlier years' bids: from 2026-27 each item is a set, the bicycle "
             "with a helmet and a water bottle, and the bids are for the set. The fixed price shown "
             "for this year is the bicycle alone, from the Purchase Committee's item-wise "
             "break-up, and is comparable with earlier years' fixed prices."),
            ("Price agreed on 12 November 2026 after nine rounds of negotiation with the L1 bidder, "
             "Hero Cycles (financial summary, signed by the Director of Backward Classes Welfare). "
             "Per set of bicycle, helmet and water bottle, all-inclusive: boy's Rs 5,260 and girl's "
             "Rs 5,130, against Hero's quoted Rs 7,235.10 and Rs 7,476.60 (27.29% and 31.38% lower)."),
            ("The bicycle alone: boy's Rs 4,369 + 5% GST = Rs 4,587.45, girl's Rs 4,245.30 + 5% GST "
             "= Rs 4,457.57. The basic prices are Rs 6 and Rs 4.70 below 2025-26's (Rs 4,375 and "
             "Rs 4,250), as the Committee notes; the GST on a bicycle is 5% now against 12% then. "
             "Helmet Rs 475 + 18% and water bottle Rs 95 + 18% are new this year."),
            ("The Committee negotiated because Hero's quoted rates came to Rs 392.32 crore, above "
             "the Government's administrative sanction of Rs 276.55 crore (G.O.(Ms.) No.43, BC, MBC "
             "& MW, 21 August 2026). At the agreed prices 5,32,388 sets cost Rs 276.20 crore."),
            ("Unlike 2024-25 and 2025-26, the whole quantity goes to one maker: the Committee "
             "resolved to accept Hero's offer \"for the entire tendered quantity\". The portal "
             "records Avon Cycles (L2) and S.K. Bikes (L3) as rejected at the financial stage "
             "on 12 November. Tendered as a rate contract this year, not a fixed rate contract."),
            ("The three quotes per set before GST were within 3.2% of one another: boy's Rs 6,820 "
             "(Hero), Rs 6,992 (S.K. Bikes), Rs 7,020 (Avon); girl's Rs 7,050 (Hero), Rs 7,173 "
             "(Avon), Rs 7,272 (S.K. Bikes)."),
            ("Purchase orders follow only after the security deposit, the agreement and approval "
             "of revised helmet and water-bottle samples."),
        ],
    },
    # Figures from outside the portal, shown apart from the archive's own and
    # never mixed into its numbers.
    "external": {
        "label": "Reported scheme totals",
        "source": ("Table supplied to this archive on 24 October 2026. Its original sources "
                   "(Assembly replies, budget papers, news reports) are not yet cited here, and "
                   "its figures are not checked against the portal, which holds this tender only "
                   "from 2024-25."),
        "unit": "Average per bicycle (reported cost / bicycles)",
        "rows": [
            {"year": "2004-05", "fy": 2004, "qty": 298000, "cost_cr": 52.56, "avg": 1764},
            {"year": "2005-06", "fy": 2005, "qty": 636000, "cost_cr": 114.15, "avg": 1795},
            {"year": "2006-07", "fy": 2006, "qty": 484000, "cost_cr": 102.82, "avg": 2124},
            {"year": "2007-08", "fy": 2007, "qty": 524000, "cost_cr": 112.47, "avg": 2146},
            {"year": "2008-09", "fy": 2008, "qty": 560000, "cost_cr": 136.81, "avg": 2443},
            {"year": "2013-14", "fy": 2013, "qty": 630000, "cost_cr": 200.98, "avg": 3190},
            {"year": "2014-15", "fy": 2014, "qty": 630000, "cost_cr": 216.04, "avg": 3429},
            {"year": "2015-16", "fy": 2015, "qty": 638000, "cost_cr": 219.50, "avg": 3440},
            {"year": "2016-17", "fy": 2016, "qty": 621000, "cost_cr": 243.96, "avg": 3929},
            {"year": "2018-19", "fy": 2018, "qty": 1178000, "cost_cr": 437.86, "avg": 3717},
            {"year": "2020-21", "fy": 2020, "qty": 545166, "cost_cr": 214.79, "avg": 3940},
            {"year": "2021-22", "fy": 2021, "qty": 635947, "cost_cr": 323.04, "avg": 5080},
            {"year": "2022-23", "fy": 2022, "qty": 489600, "cost_cr": 235.92, "avg": 4819},
            {"year": "2023-24", "fy": 2023, "qty": 547676, "cost_cr": 264.14, "avg": 4823},
            {"year": "2024-25", "fy": 2024, "qty": 547676, "cost_cr": 264.10, "avg": 4822},
            {"year": "2025-26", "fy": 2025, "qty": 534017, "cost_cr": 241.00, "avg": 4513,
             "check": ("The archive's purchase orders give Rs 257.54 crore for these 5,34,017 "
                       "bicycles (every one at Rs 4,760 or Rs 4,900), not Rs 241.00 crore.")},
            {"year": "2026-27 (budget)", "fy": 2026, "qty": 532388, "cost_cr": 277.00, "avg": 5203},
        ],
    },
}

CURATED = [BICYCLES]
BY_ID = {c["series_id"]: c for c in CURATED}
