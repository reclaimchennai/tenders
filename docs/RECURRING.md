# Recurring purchases, and checks against the Act and Rules

## Recurring purchases (`series.py`, `series_curated.py`)

A department buys the same thing every year. A series puts those tenders side by
side so a price rise, or a change in the tender's conditions, shows.

**Three kinds of price, never mixed:**

| Kind | Where from | Drawn as |
|---|---|---|
| L1 bid | the portal's BOQ Comparative Chart, item-wise sheet (`tender_item_rates`) | solid line |
| Fixed / final price | the department's purchase order, curated with doc id and quote | dashed line, diamonds |
| Reported | anything from outside the portal, with its source stated | grey dotted, hollow points |

**Detected series** group tenders from one buying office (full organisation
chain) whose titles share most of their distinctive words, in three or more
years, averaging at most three tenders a year. Seeded, not chained: chaining
merged 9,815 Sugar Department tenders into one "series" on the first try. The
page labels detected series as grouped automatically.

**Curated series** (`series_curated.py`): membership fixed by hand, item keys
by regex, and final prices, quantities and notes, each citing a document id
and the words it was read from. Add one by appending a dict to `CURATED`; the
daily `tenders-series` job picks it up. Check every figure against the
document, and the arithmetic against something independent (for the bicycles,
the 5% security deposits reproduce the order values to the rupee).

**Notes** on each year are generated from the record (item wording, EMD,
window, validity, form of contract, tax share in the L1 bid, who bid) and
extended by curated notes for reasons. Formatting-only differences ("( ONE)")
are ignored (`series._same`).

**Item rates** come from the BOQ Comparative Chart workbook, in three formats:
the item-wise sheet (2024 on); BoQ sheets with Rate Without Tax / Rate With Tax
pairs; and older BoQ sheets with Rate / Amount pairs (tax not stated). Some
charts print the *line amount* under "Rate" (Rs 1,42,380 for 900 cross arms),
and nothing in the chart says which (`series._unit_rates`):

- A bidder who quoted two or more items decides it: values summing to its bid
  amount are amounts and are divided by quantity.
- Otherwise (one item, or one item per bidder) the bid amount cannot: the
  portal's figure for a one-item BOQ is sometimes the total and sometimes the
  unit rate. The tender's estimate decides (published value, or 100 x EMD;
  values under Rs 25,000 are placeholders): the reading whose L1 total lands
  within 4x of it, when the printed reading does not. No estimate, no change.
- A with-tax figure equal to the without-tax one times the quantity is an
  amount beside a rate, and is divided back. "TOTAL" rows are not items. A tax
  share over 40% is not shown (the Without Tax column held something else).

Left as read: sugar-mill series with neither an estimate nor bid amounts
(pipe fittings, tool bits, wire mesh), where some years are line amounts.

Items in detected series are matched by description,
never by the portal's item code, which named a single-phase cross arm one year
and a three-phase one the next; a leading "Supply of" is ignored.

Most charts were released from disk by retention (the portal keeps them for
years). `series.run` fetches them again chart-only (three requests, no file
kept) for 25 minutes a day at one request a second, curated and longest series
first, and records each attempt so a chart the portal no longer serves is not
asked for again for 90 days. About 200 charts a day.

**Query traps met building this**, all from SQLite choosing `idx_docs_status`
(millions of captured documents) over the per-tender index: write `+status`,
or select in two simple queries and join in Python. Each was a CPU-bound
query running for ten minutes or more.

The bicycle series is the worked example: 2024-25 and 2025-26 were fixed rate
contracts under Rule 31-A, and both years' fixed rates (Rs 4,900 boy's, Rs 4,760
girl's) came in below the L1 bids; 2026-27's item now includes a helmet and a
water bottle, and its tax share is about half, both stated beside the jump.

## The Act and Rules (`law.py`, `scripts/law_ingest.py`)

Source: the consolidated edition tntenders.gov.in links as "TN Tenders Act"
(amended up to 9 July 2024). Its text layer has the contents pages clipped
off-page under the body, so every extractor interleaves the two; the script
renders each page at 300 dpi and OCRs it. `python scripts/law_ingest.py`
re-downloads and re-OCRs; `--parse` re-parses existing OCR into
`src/tenders/data/tntt_law.json`. `/law` shows it, and `tests/test_law.py`
fails if a provision a check cites goes missing.

## Statutory checks (`statutory.py`)

Each check cites its provision, states the rule's own exception, and is shown
with how common the same finding is (`statutory_baselines`, daily). Rule 20 is
the reason: 57% of tenders above the low-value limits allow less than its
minimum, so on its own a finding says little about one tender.

Applicability is decided from the record: Section 16(d) and Rule 33 exclude
low-value procurement (thresholds by date in `LOW_VALUE`); Rule 20's value
line moved from Rs 2 crore to Rs 10 crore on 20 January 2023
(`RULE20_LIMIT`); an unpublished value is bounded as 100 x EMD (Rule 14(1)),
which can establish the 15-day minimum but never the 30-day one.

To add a check: write it in `checks()` with its citation, add it to
`CATALOGUE`, give it an eligibility test in `compute_baselines`, and test it
in `tests/test_statutory.py`. Wording: what the record shows against what the
rule says; never "unlawful".
