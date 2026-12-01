# Working notes for this repository

Read `ARCHITECTURE.md` first. Two sections in it are binding rather than
advisory:

- **"⚠️ Read first: 2026-09-02 disk-full incident"** — the disk floors and the
  order in which jobs yield to each other.
- **"Front-end rules: never clip, never silently truncate"** — the `/db` layout
  and charting rules below are a summary of it.

Writing or changing a `/db/blog/<n>` investigation, or publishing one to the
Ghost blog: follow `docs/BLOG.md` (structure, voice, figure kinds, the fact
rules learned on post 1, verification, Ghost).

Recurring purchases (price over the years), the Tenders Act and Rules text, or
the statutory checks on tender pages: follow `docs/RECURRING.md`.

Chennai Metro Rail, or anything that reads tenders from a second portal: follow
`docs/CMRL.md`. Its tenders come from eprocure.gov.in and are fenced from every
tntenders job by keeping `detail_url` and `sp_token` NULL; a new job that
queues on `tenders` must keep them out.

The public JSON API (`/api/v1`), `/llms.txt` and the bulk files (`bulk_export.py`):
follow `docs/API.md`.

The tender map (`/db/map`, `geo.py`): follow `docs/MAP.md`. Every tender is
placed only as finely as its own record supports, and the precision is shown.

## Hard rules

**Never `overflow: hidden` on anything containing data.** It clips numbers
silently. Use `min-width: 0` to keep a grid track honest and put
`overflow-x: auto` on a dedicated wrapper.

**Never restyle a table's internals to fix layout.** `display:block` on a table
with `display:table` children splits the header from the body and the columns
stop aligning. Wrap the table; do not change it.

**Every grid item gets `min-width: 0`.** Otherwise it refuses to shrink below
its content and draws over its neighbour.

**Axis ticks land on round numbers.** `niceMax()` in `orgcharts.js`.

**SVG carries no stylesheet.** Colours in charts are literal hex resolved at
render time, never `var(--token)`, or the exported PNG is black on black.
Legend data is structured (`{label, color}`), never pre-built HTML, so the
export can redraw it.

**Static assets are cache-busted** via `?v={{ js_v }}` / `?v={{ css_v }}`.
Without it a fix looks like it did not work and gets re-debugged.

**Verify against the served page, not the source.** Every front-end fault this
project has shipped passed a source read and failed on screen.

## Data rules

**Never modify stored portal data to make it read better.** Firm names are
cleaned for display only; the raw string is what links and filters use, so a row
always traces back to what the portal published. Two firms differing only by
punctuation stay distinct — merging them is a claim about identity.

**Label what the number is, not what it resembles.** The award bars are
"documents recovered", not "awards made": coverage is 96% for 2025 and under 2%
before 2022, and an unlabelled bar reads as a department that stopped awarding
work.

**Denominators are stated.** `/db` said "across 482,872 tenders" when the
archive holds 725,019; the first figure was tenders *with bid records*.

**A red flag needs a baseline before it goes on the page.** "Technical
rejection recorded after the price bids were opened" looked damning on the
article's tenders and is true of 99% of all Corporation tenders: it is the
portal's workflow. Every collusion signal on `/db` is shown against the other
large departments in the same period.

**Win rates exclude sole-bidder tenders** on both sides. A firm that never faced
a competitor is ranked first every time, and an unfiltered rate puts it top of a
table about winning.

## Operational rules

**Bound every batch job so it can finish.** Jobs sized so they can never
complete also never stop contending: retention was SIGTERMed every cycle for
three days, and the extraction retry pass moved 5 documents in 18 hours.

**Guards are sized for loops, not for rare events.** A poison input turns a
rare-event guard into a metronome. When adding a guard, ask what happens when
the failure repeats every two minutes.

**Measure before re-fixing.** Two wrong fixes for the extraction OOM cost four
days; a 90-second memory probe settled it.
