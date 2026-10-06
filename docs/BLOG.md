# Writing a `/db/blog/<n>` investigation

How the first post, *Anatomy of a tender scam* (`/db/blog/1`), is built and
written, so the next one can be made the same way. Read `CLAUDE.md` first; its
front-end and data rules apply here in full.

## What a post is

A long-form, mobile-first investigation that follows **one real, named case**
through the tender process and then widens to the city, with every number
computed from the archive at request time. It is not a static article: the
figures are drawn in the browser from a JSON payload and change as the archive
grows. A post that freezes its numbers on the day it was written is a different
(and worse) thing.

## Files, for post 1

| Piece | File | Notes |
|---|---|---|
| Data builder | `src/tenders/web/blog_scams.py` | `build(conn, collusion)`: the story tender, the ward batch, the catalogue (`PATTERNS`) with live `metrics` |
| Shared analysis it reads | `src/tenders/web/procurement_collusion.py` | the same payload `/db` uses (`orgdb["collusion"]`), so the post and `/db` cannot disagree |
| Route + share/SEO fields | `src/tenders/web/app.py` (`blog_tender_scams`, `og_blog_1`) | `og` dict, `modified`, `?embed=1` |
| Page | `src/tenders/web/templates/blog_1.html` | prose, figure placeholders, `head_extra` (canonical, article meta, JSON-LD) |
| Figures | `static/blog1.js` (module) | SVG charts, Mermaid, ward explorer, capture bars |
| Pixel scenes | `static/pixel.js` | three.js renderer, 5x7 pixel font, sprites (worker, temple, car, pushcart, X/tick marks) |
| Ward map | `static/wardmap.js`, `static/geo/gcc_*.json` | MapLibre + OpenFreeMap positron/dark |
| Snapshot / Record | `static/capture.js`, `static/webm.js`, `static/vendor/mp4-muxer.js` | ported from the NCRB site |
| Firm display names | `src/tenders/firm_names.py` + `static/firmnames.js` | one alias table, kept identical by a test |
| Share card | `src/tenders/web/blogcard.py`, served at `/og/blog/1.png` | same frame as the tender cards (`sharecard.py`) |
| Ghost | `scripts/ghost_publish.py`, `deploy/ghost-embed.html` | see "Publishing to Ghost" |
| Styles | `static/style.css`, `.bl-*`, `.wm-*`, `.cap-*` | |

## Adding post `<n>`

1. **Data**: `src/tenders/web/blog_<topic>.py` with `build(conn, collusion)`.
   Compute everything; type nothing. Reuse `procurement_collusion` outputs
   where they exist, so `/db` and the post agree. Keep the payload small
   (rows as arrays when there are thousands).
2. **Route** in `app.py`, cached on `PROCUREMENT_TTL` like `_blog_scams()`,
   passing `blog`, `stats`, `og` (title, description, image, alt,
   `type: "article"`), `modified` and `embed`. Add a share-card route
   (generalise `blogcard.py` or copy it) and add the URL to `sitemap_xml()`.
3. **Template** `blog_<n>.html` extending `base.html`, with
   `{% block wrapclass %} wrap-blog{% endblock %}` and a `head_extra` block:
   canonical, `article:*` meta, keywords, JSON-LD `NewsArticle`.
4. **Figures** in a module script; reuse `pixel.js`, `wardmap.js`,
   `capture.js` rather than copying them. Give each figure `<figure
   class="bl-fig" data-fig="...">` with a `.bl-canvas` host and a
   `<figcaption>`; `bars()` then attaches Snapshot/Record automatically.
5. **Link it** from `/db` (the lede) and from the previous post.
6. **Ghost**: add an entry to `POSTS` in `scripts/ghost_publish.py` and run
   it (see below).
7. **Tests**: catalogue/structure tests like `test_collusion.py`; keep
   `test_web_layout.py` and `test_the_blog_never_cuts_a_label_short` passing.

## Structure (the storyline)

Post 1's chapters, which is the pattern to reuse:

1. **The short version**: five bullets of the findings, each with its number.
2. **A map** under it that opens on the city and flies to where the story is.
3. **The concrete case**: one real place (street, ward, zone, pincode), shown
   as a pixel scene.
4. **How it became a tender**: the record, the date, the estimate, the deposit.
5. **How a bid gets in**: the process, then the case's real timeline.
6. **The opening / the evaluation / accepted or rejected**: what happened to
   this tender at each gate, then the same gate across the city.
7. **How it works**: the mechanism, shown in this case's own data (the ward
   grid), then at scale, then the outliers (one taxpayer, two bidders).
8. **The playbook**: every scheme the process is open to, each marked
   *shown in the records / partly visible / not visible on the portal /
   tested, not found*. Saying what was looked for and **not** found is part
   of the method.
9. **What would settle it**: the specific records (RTI) that would.
10. **About this analysis**: indicators, not proof; firms as the portal
    recorded them; corrections welcome.

## Voice

- Plain declarative sentences. Short paragraphs. No em-dash flourishes.
- **State what the record shows; let the reader draw the conclusion.** "Five
  firms quoted the identical amount" is a fact; "the cartel rigged it" is a
  claim the record cannot carry. Explain the mechanism as *the textbook
  shape*, not as an accusation against a named firm.
- **Officials by role only** ("the Zonal Officer, Zone 14"), never by name,
  even when the portal prints the name.
- **Firms by their display name** (`firm_names.py`), with the raw name in the
  link's title, and the link filtering on the raw string.
- **Indian number formats**: Rs 16,47,629 (`inr_whole`), counts with
  `num_in`; lakh and crore in prose.
- Ward, not division. Zone by number and name: "Zone 14 (Perungudi)".

## Figures

Three kinds, each for what it is good at:

- **Pixel scenes** (`pixel.js`) for the human story: places, people,
  envelopes, desks. A scene is a pure function of time `draw(layers, t)`,
  which is what makes it recordable frame-exactly. Text uses the built-in
  5x7 font and must fit: widen the scene or wrap (`wrapText`), never cut.
  Layers that hold text and its background must share a parallax value.
- **Mermaid** in the hand-drawn look for process and mechanism: flowcharts with
  animated edges (`animateEdges`), sequence diagrams, sankey, quadrant charts.
  Render only after the Kalam font has loaded (`document.fonts.load`), or
  boxes are sized for the fallback font and clip their labels. Number points
  and give a key when labels would collide.
- **SVG data charts** for numbers, in the soft palette (`theme()` in
  `blog1.js`): muted ink, pale lines, coral/blue/teal/amber accents. Literal
  hex, never CSS variables (they must survive Snapshot).

Every figure: drawn for the width it has (`fw()`, `narrow()`), wraps rather
than truncates, animates once on scroll, honours `prefers-reduced-motion`,
redraws on theme change, and has a caption saying exactly what it shows and
what it leaves out.

## Facts: rules learned writing post 1

- **Compute the sentence, do not type it.** A first draft said "nobody crossed
  the 4.99% line in Ward 181"; three streets did. Counts in the prose now come
  from Jinja over the payload (`ns` in `blog_1.html`).
- **Match on every spelling.** A title search for "DIVISION-181" found 14
  tenders; three more were written "DN-181". Use the shared `WARD_RE`.
- **A red flag needs a baseline** (CLAUDE.md). "Technically rejected after the
  prices were opened" looked damning and was true of 99% of all tenders.
- **Check the extreme against the rest.** Ward 181 is the extreme case among
  209 batches; the post says so and shows all 209.
- **Verify identity claims against the source document by eye** (the GST
  number was confirmed in the signed PDF, and on the GST portal), and record
  manual verifications with their date (`tax_ids.GST_VERIFIED`).
- **Before publishing, reread the prose against the data and fix what does not
  match.** Do it every time, not just once.

## Verifying before you say it is done

- Serve the page and drive it with Playwright at 1440px and at 390px (phone,
  DPR 2). Scroll the whole page so every figure animates, then check:
  no page errors; `document.documentElement.scrollWidth === innerWidth`; no
  `.bl-canvas` scrolls sideways except deliberately wide tables.
- Screenshot every figure on both widths and **look at them**: overlapping or
  clipped text has shipped every time it was only checked in source.
- Download a Snapshot and record one Record; open both.
- `pytest -q tests` (the captcha OCR test is a known, unrelated failure).
- `/db` rebuild time and memory: it shares the build; check
  `memory.events` shows no `oom_kill` after a cold rebuild.

## Publishing to Ghost (blog.reclaimchennai.city)

- Keys live in `~/.config/tenders/ghost.env` (chmod 600), never in the repo:
  `GHOST_URL`, `GHOST_CONTENT_KEY`, `GHOST_ADMIN_KEY` (`id:hexsecret`).
- `python scripts/ghost_publish.py --blog <n>` creates or updates the post by
  slug: a native introduction, the live post embedded via `?embed=1` in an HTML
  card (it reports its height so the frame fits), the share card as feature
  image, meta/OG/Twitter fields, and `canonical_url` pointing at the original.
  New posts are **drafts**; a person publishes in Ghost admin
  (`--publish` exists but is not the default).
- Ghost's API keys cannot change site settings (the API returns 501); title,
  description, navigation and social accounts are set in Ghost admin.

### Light and dark in Ghost

Ghost's "Source" theme is white only. `deploy/ghost-theme.html` adds both: it
follows the reader's system setting, adds a toggle (bottom right, remembered),
and messages embedded tenders posts so they always match the blog. The embed
(`?embed=1`) takes its theme from the host page (`&theme=` first, then those
messages), never from its own saved choice, and its light ground is white to
blend with Ghost's. `ghost_publish.py` sets the theme code on each post; for
the home page and every other page, paste its two parts into Ghost admin >
Settings > Code injection.

### Mobile reveal

Scroll-triggered reveals use `threshold: 0`. A fractional threshold is never
met by an element taller than the screen divided by that fraction: the
playbook block is ten phone screens tall, and at 0.2 its cards never appeared.
