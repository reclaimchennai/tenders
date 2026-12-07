# TN Tenders Mirror & Archive

An independent, public-interest archive of Tamil Nadu government e-procurement
tenders (the NIC **GePNIC** portal at `tntenders.gov.in`).

The official portal **deletes tender documents once a tender closes**, which
makes it hard for journalists and activists to scrutinise the scope and
requirements of past procurement. This project:

1. **Captures documents while tenders are still active** (the official site
   removes them after close — once gone, they are unrecoverable).
2. **Mirrors all tender metadata** into a local database, including tenders whose
   documents are already lost.
3. **Full-text indexes the contents of every captured document** (PDF text +
   OCR for scans, XLS/XLSX), so you can search inside the requirements.
4. Serves a simple **searchable mirror website** with downloads.

## The mirror

Live at **[tenders.reclaimchennai.city](https://tenders.reclaimchennai.city)**.
Built phone-first, because that is where it gets read — and installable as an
app, so a reporter can carry the archive into a meeting.

<table>
<tr>
<td width="50%" valign="top">

**Dashboard** — what is open, what is closing, what has just been published.

<img src="docs/screenshots/01-home.png" alt="Dashboard on a phone: live ticker of recently published tenders, 95,805 tenders archived, 4,753 live tenders worth Rs 2152 Cr, a short-bidding-window alert card, and a publication chart" width="100%">

</td>
<td width="50%" valign="top">

**Short bidding windows** — the reason the project exists.

<img src="docs/screenshots/02-short-windows.png" alt="History page listing closed tenders whose bidding window was under 24 hours, each showing the window length in hours" width="100%">

</td>
</tr>
<tr>
<td width="50%" valign="top">

**A tender, with its documents preserved** — the dates the portal buries at the
bottom of a sixty-row table, then the files themselves.

<img src="docs/screenshots/03-tender.png" alt="Tender page showing a critical-dates timeline for publication, bid submission and bid opening, followed by the captured document list with file sizes" width="100%">

</td>
<td width="50%" valign="top">

**Documents readable in place** — rendered locally, never handed to a
third-party viewer.

<img src="docs/screenshots/04-viewer.png" alt="The in-page spreadsheet viewer showing a bill of quantities with its work description and line items" width="100%">

</td>
</tr>
</table>

## How the portal works (what the scraper relies on)

Hands-on findings that shape the design:

| Aspect | Finding |
| --- | --- |
| Tender detail permalinks | `…&page=FrontEndViewTender&…&sp=<token>` are **stable** over time (verified 10 months later). A `session=T` variant is session-bound; we strip it. |
| Document deletion | After close, filenames render as plain text — **the files are gone**. |
| Listing search | The keyword search is **captcha-gated**. |
| Enumeration | **"Tenders by Organisation"** is an org tree whose drill-down links are plain GET links — **no captcha**. Walking it yields every active tender. |
| Document download | Gated by a **per-tender image captcha** (`DocDownCaptcha`). After a correct captcha the page re-renders each document as a tokenised `DirectLink` that streams the file. Solved by a locally-trained CNN — see below. |

## Install

```bash
# Debian / Ubuntu. fonts-dejavu-core is not optional: the synthetic captcha
# generator reconstructs the portal's own font, and without it a fresh install
# cannot train a solver from scratch.
sudo apt install tesseract-ocr poppler-utils fonts-dejavu-core libarchive-tools
# macOS: brew install tesseract poppler font-dejavu libarchive

python3 -m venv .venv && source .venv/bin/activate
pip install -e .            # add ".[ml]" for the trained captcha solver
```

Or run the whole thing in a container — see
[docs/SELF-HOSTING.md](docs/SELF-HOSTING.md).

Everything runs locally. There is no API key to obtain, no hosted model, and no
account to create: the only host this software talks to is the tender portal
itself (plus your browser's push service, if you turn notifications on).

## Usage

```bash
# 1. Seed metadata from your existing CSV export (one-time).
tenders-import "/path/to/all_detailed_tenders.csv"

# 2. Discover active tenders (captcha-free org-tree walk).
tenders-backfill --listing active

# 3. Fetch detail pages + download live documents (solves captchas).
tenders-detail --download --limit 200

# 4. Extract text (+OCR) from captured documents and refresh the index.
tenders-extract

# 5. Run the mirror website.
tenders-web                # http://127.0.0.1:8000

# Daily forward capture (does 2–4 for currently-active tenders):
tenders-forward

# Anytime:
tenders-stats              # counts of tenders / captured vs lost docs
tenders-index              # rebuild FTS indexes
tenders-value-estimate     # recover contract values the portal published as "NA"
```

### Values the portal publishes as "NA"

30% of detailed tenders (14,337 of 47,426) carry no tender value — whole
departments omit it as policy, TNPL Unit-2 on 1,458 of 1,462 tenders. Where the
department printed the figure in the tender notice it uploaded,
`tenders-value-estimate` reads it back out, anchored on the tender's own EMD
because one notice PDF routinely covers several tenders at once.

It is stored in **`value_estimated_num`, never in `tender_value_num`** — a figure
this archive derived and a figure a department published are different claims,
and every money total on the site sums the published one alone. Measured blind
against the 5,984 tenders where the portal *did* publish a value and a notice was
captured, it extracts 1,754 and 98.5% of those land within 1% of the portal's own
figure. It declines the rest, including the 9,636 tenders whose only document is
an award of contract: that states the accepted bid, which is a different number
and already lives in `award_value_num`.

### Document-download captcha — a solver you train yourself

Document downloads are gated by a per-tender image captcha. **Nothing in this
project sends a captcha to an outside service to be read.** That is a hard
constraint, not a preference: an archive that depends on somebody else's API to
function can be switched off by that somebody, and this one exists precisely
because the material it preserves is inconvenient to powerful people.

Tesseract manages only ~15% here — the portal stamps solid black squares over
the glyphs and they fuse with the letters — so the real solver is a small CNN
trained locally. Measured against every captcha the portal itself confirmed an
answer for, it reads **1,640 of 1,640**.

**Skipping the cold start.** The trained model and every real captcha it was
built from (22,070 images; 21,313 answers the portal itself accepted) are
published as a release, [`captcha-model-2026-12-07`](https://github.com/reclaimchennai/tenders/releases/tag/captcha-model-2026-12-07):

```bash
gh release download captcha-model-2026-12-07 -R reclaimchennai/tenders
tar -xzf tntenders-captcha-2026-12-07.tar.gz -C data/   # -> data/captcha/
pip install -e ".[ml]"
```

Without it:

**The cold start bootstraps itself, but it is not instant.** A fresh checkout
has no model, so `solve_image` falls back to Tesseract. That is slow and mostly
wrong, but the caller retries with a *fresh* captcha up to 15 times per tender,
so downloads do succeed — and every solve the portal **accepts** is written back
as a server-verified training label (`save_verified_label`). The training set
therefore grows on its own while the mirror runs, with no labelling work at all.

Once 30 verified labels exist, train:

```bash
pip install -e ".[ml]"      # PyTorch, CPU-only is fine
tenders-captcha-corpus      # optional: pre-render synthetic shards to train against
tenders-captcha-train       # writes data/captcha/model.pt
```

Training **augments** those real labels with synthetic images from
`captcha_synth.py`, which reconstructs the portal's own generator (DejaVu Sans
at 38px, matched by ink-coverage fingerprinting) — that is what lets a few dozen
real captchas go a long way. It does not replace them: `tenders-captcha-train`
requires at least 30 real verified labels and exits telling you so if it has
fewer. Synthetic-only training is not currently supported.

To go faster than the automatic path, label some by hand:

```bash
tenders-captcha-collect --target 500   # gather raw captchas (polite, rate-limited;
                                       # only visits tenders that already have a
                                       # live download gate)
tenders-captcha-label                  # http://127.0.0.1:8001 — each is pre-filled
                                       # with a Tesseract guess; glance, fix, Enter
tenders-captcha-train
```

Once `data/captcha/model.pt` exists, `solve_image` uses it automatically. Until
then, setting `captcha_manual = true` in `config.toml` lets you type captchas
yourself instead of waiting on Tesseract.

### Running it continuously

`deploy/` holds systemd **user** units (no root, no system-wide install) for the
whole set: the capture loop, text extraction, the award sweep, push
notifications, a nightly database-maintenance job, and a watchdog. Install and
enable them:

```bash
cp deploy/*.service deploy/*.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now tenders-web tenders-scraper tenders-extract \
    tenders-watch.timer tenders-healthcheck.timer tenders-dbmaint.timer \
    tenders-award-sweep.timer
loginctl enable-linger "$USER"      # so they survive logout and reboot
```

Three of those exist because of failures that actually happened:

- **`tenders-healthcheck.timer`** probes the site every two minutes and restarts
  it if it has wedged. On 2026-08-15 the web process stopped answering entirely
  while still looking healthy to systemd — the port accepted connections and
  returned nothing — so a liveness check has to require a complete response, not
  a successful connect.
- **`tenders-dbmaint.timer`** truncates the SQLite WAL nightly. An unchecked WAL
  reached **44 GB against a 1.9 GB database** and took the site down with it;
  SQLite reuses a WAL but never shrinks one on its own.
- **`tenders-award-sweep.timer`** re-runs the award sweep daily. The sweep is a
  queue-drainer that exits when every closed tender has been probed, so it
  finished cleanly and then never ran again — `Restart=on-failure` does not fire
  on success, and nothing else probes awards. Within a day of the first sweep
  completing, 1,134 closed tenders had gone unprobed. The award is the one field
  that records who actually received the money.

Prefer containers? See [docs/SELF-HOSTING.md](docs/SELF-HOSTING.md).

### Backups

```bash
scripts/backup.sh /Volumes/Backup/tenders   # DB snapshot + docs + raw HTML
```

## Architecture

```
src/tenders/
  config.py            config.toml loader + path resolution
  db.py                SQLite schema (tenders, documents, doc_text, FTS5, …)
  util.py              date / money / whitespace normalisation
  http_client.py       polite session: rate-limit, retries, request cap
  csv_import.py        seed metadata from the CSV export
  parse_listing.py     org-tree + tender-list parsers
  enumerate_listings.py captcha-free org-tree walk (resumable, idempotent)
  parse_detail.py      73-field detail parser + live-vs-deleted doc detection
  jsf.py               GePNIC stateful-form field extraction
  captcha.py           decode + denoise; local CNN solve (Tesseract/manual fallback)
  captcha_model.py     the trained CTC network and its loader
  captcha_synth.py     reconstructs the portal's generator — train with no labels
  download_docs.py     captcha-gated document download (stream, dedup, hash)
  pipeline.py          fetch → archive HTML → parse → store (→ download)
  extract_text.py      PDF text-layer → OCR fallback; XLS/XLSX
  index_fts.py         (re)build FTS5 search indexes
  forward_capture.py   the daily job: enumerate → detail → download → index
  capture_retry.py     progressive re-probe (1m/5m/15m/30m/60m) for new tenders
  latest_active.py     newest-first poll — catches same-day open-and-close tenders
  redflags.py          short-bidding-window detection
  value_estimate.py    reads a contract value out of the tender notice for the
                       30% of tenders whose portal value is "NA" (stored in its
                       own column — never merged with the published figure)
  watches.py           saved searches, bookmark alerts, Web Push
  stats.py             summary counts
  web/                 FastAPI + Jinja2 mirror site
```

The **SQLite database is the single source of truth and the work queue**: tenders
advance `discovered → detailed → failed`; documents advance
`pending → captured | lost | failed`. Every stage is idempotent and resumable.
Documents live on disk under `data/docs/<tender_id>/`; raw detail HTML is archived
gzipped under `data/html/<tender_id>/` for provenance.

## Ethics & rate limiting

This archives **public procurement records** for public-interest scrutiny. The
scraper is deliberately polite: single-threaded, multi-second jittered delays
(`config.toml [scrape]`), a per-run request cap kill-switch, and no access to any
authenticated/non-public area. Run large backfills over days, not hours.

## Licence

[AGPL-3.0-or-later](LICENSE).

The network clause is the point. Under an ordinary GPL, someone could take this
archive, change how it decides what counts as a red flag or which documents it
surfaces, run the result as a public website, and never publish that change. The
AGPL's section 13 closes that: if you offer a modified version over a network,
the people using it can ask you for the source. An archive whose whole value is
that it can be checked has to be checkable in the version people are actually
reading.

Run it, fork it, mirror it. If you improve it, the improvement stays available
to the next person who needs it.

**Bundled third-party assets are not covered by that licence** — in particular
the Noun Project icons, which are licensed to this project and do not travel
with a fork. See [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) before
redistributing; swapping them out is straightforward and expected.

The tender records themselves are public documents published by Tamil Nadu
government departments. This project claims no copyright over them, and none of
them are stored in this repository.
