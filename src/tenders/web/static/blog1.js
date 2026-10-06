/* /db/blog/1, "Anatomy of a tender scam".
 *
 * Three kinds of figure, all drawn from the JSON the page carries
 * (blog_scams.py), so the story follows the archive as it grows:
 *
 *   * pixel scenes (pixel.js, three.js): the street, the bids, the desk,
 *     the shopfronts. Animated, each a pure function of time;
 *   * Mermaid diagrams in the hand-drawn look, with animated edges: how the
 *     process and the ring run;
 *   * SVG data charts, in a soft palette, that animate in once on scroll.
 *
 * Every figure carries Snapshot (PNG with title, sources and credit) and,
 * where it moves, Record (MP4, WebM fallback): capture.js, from the NCRB site.
 * With prefers-reduced-motion nothing moves; each figure shows its final
 * state.
 */
const V = new URL(import.meta.url).search;
const el = document.getElementById("blog-data");
const D = el ? JSON.parse(el.textContent) : null;
document.documentElement.classList.add("bl-js");
const REDUCED = matchMedia("(prefers-reduced-motion: reduce)").matches;
const SOURCE = "Source: tntenders.gov.in bid records, as preserved by tenders.reclaimchennai.city";

let T = {};
function isDark() {
  const t = document.documentElement.dataset.theme;
  if (t === "dark") return true;
  if (t === "light") return false;
  return matchMedia("(prefers-color-scheme: dark)").matches;
}
/* A soft palette, after the ngrok blog: muted ink, pale lines, and accents
   that are present without shouting. The first draft's saturated reds and
   blues read as harsh. */
function theme() {
  const d = isDark();
  T = {
    text: d ? "#dfe3ea" : "#2b3340", muted: d ? "#9aa4b2" : "#5f6b7a", faint: d ? "#717b88" : "#8c96a3",
    line: d ? "#2c323c" : "#e1e5eb", panel: d ? "#151821" : "#ffffff", soft: d ? "#1b2029" : "#f5f7f9",
    blue: d ? "#6fb7e6" : "#3a8bc4", teal: d ? "#5fcfa8" : "#3a9e7e", amber: d ? "#e9c46a" : "#d29a2e",
    coral: d ? "#ee8b84" : "#d8675f", slate: d ? "#8792a2" : "#7c8796", violet: d ? "#b9a3e3" : "#8b74c4",
  };
}

/* Mobile first: a chart is drawn for the width it actually has (clamped to
   340-720) rather than drawn at 720 and shrunk, which turned 13px labels into
   7px ones on a phone. narrow() switches layouts that cannot simply narrow. */
let FWV = 720;
function measureWidth() {
  const body = document.querySelector(".bl-body");
  FWV = Math.round(Math.max(340, Math.min(720, (body ? body.clientWidth : 720) - 18)));
}
const fw = () => FWV;
const narrow = () => FWV < 520;

const esc = (s) => String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;")
  .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
const inr = (n, dp = 0) => "₹" + Number(n || 0).toLocaleString("en-IN",
  { minimumFractionDigits: dp, maximumFractionDigits: dp });
const firm = (s) => (window.TNFirm ? window.TNFirm.display(s) : String(s || ""));
const d = (ms) => ` style="--d:${ms}ms"`;
function svg(w, h, label, body) {
  return `<svg class="bl-svg" viewBox="0 0 ${w} ${h}" role="img" aria-label="${esc(label)}" ` +
    `xmlns="http://www.w3.org/2000/svg">${body}</svg>`;
}
function t(x, y, s, o = {}) {
  return `<text x="${x}" y="${y}" fill="${o.fill || T.text}" font-size="${o.size || 13}" ` +
    `font-family="${o.mono ? "JetBrains Mono, ui-monospace, monospace" : "system-ui,-apple-system,sans-serif"}"` +
    (o.weight ? ` font-weight="${o.weight}"` : "") + (o.anchor ? ` text-anchor="${o.anchor}"` : "") +
    (o.cls ? ` class="${o.cls}"` : "") + (o.d != null ? ` style="--d:${o.d}ms"` : "") + `>${esc(s)}</text>`;
}
// Labels wrap; they are never cut short (front-end rule: no silent truncation).
function wrapText(x, y, str, per, lh, o) {
  const lines = [""];
  String(str || "").split(/\s+/).forEach((w) => {
    const cur = lines[lines.length - 1];
    if (cur && (cur + " " + w).length > per) lines.push(w);
    else lines[lines.length - 1] = cur ? cur + " " + w : w;
  });
  return lines.map((l, i) => t(x, y + i * lh, l, o)).join("");
}

/* ---------- data charts ---------- */

function split() {
  const g = D.grid, n = g.tenders.length;
  if (!n) return "";
  const W = fw(), cols = narrow() ? 2 : 5, gap = 9, x0 = 14, y0 = 54;
  const cw = Math.floor((W - 2 * x0 - gap * (cols - 1)) / cols), ch = 84;
  const rows = Math.ceil(n / cols), H = y0 + rows * (ch + gap) + 70;
  let s = t(x0, 26, `One afternoon, one office, one ward: ${n} tenders`, { size: 14, weight: 600 });
  g.tenders.forEach((tt, i) => {
    const x = x0 + (i % cols) * (cw + gap), y = y0 + Math.floor(i / cols) * (ch + gap);
    const mine = tt.tender_id === D.story.tender_id;
    s += `<g class="a bl-pop"${d(150 + i * 90)}><a href="/tender/${esc(tt.tender_id)}">` +
      `<rect x="${x}" y="${y}" width="${cw}" height="${ch}" rx="10" fill="${mine ? T.blue : T.soft}" stroke="${T.line}"/>` +
      wrapText(x + 9, y + 18, tt.street, Math.floor((cw - 14) / 6.2), 13, { size: 11, fill: mine ? T.panel : T.muted }) +
      t(x + 9, y + ch - 12, `₹${(tt.estimate / 1e5).toFixed(2)} L`,
        { size: 13.5, weight: 650, fill: mine ? T.panel : T.text, mono: true }) +
      `<title>${esc(tt.street)}: ${inr(tt.estimate)}</title></a></g>`;
  });
  const total = g.total, y = y0 + rows * (ch + gap) + 14, bw = W - 2 * x0;
  const cap = Math.max(total, 5e6) * 1.15;
  s += `<rect x="${x0}" y="${y}" width="${bw}" height="14" rx="7" fill="${T.soft}"/>` +
    `<rect class="a bl-grow" x="${x0}" y="${y}" width="${bw * total / cap}" height="14" rx="7" fill="${T.blue}"${d(150 + n * 90)}/>`;
  const lx = x0 + bw * 5e6 / cap;
  s += `<line x1="${lx}" y1="${y - 6}" x2="${lx}" y2="${y + 20}" stroke="${T.coral}" stroke-width="2"/>` +
    t(lx, y + 36, "₹50 lakh", { size: 11.5, fill: T.coral, anchor: "middle", weight: 600 }) +
    t(x0, y + 36, `together: ₹${(total / 1e5).toFixed(1)} lakh`, { size: 12.5, weight: 600 });
  return svg(W, H, "One ward's road cuts as separate tenders", s);
}

function gapLabel(ms) {
  const h = Math.round(ms / 36e5);
  if (h < 1) return Math.round(ms / 6e4) + " min later";
  if (h < 48) return h + " h later";
  return Math.round(h / 24) + " days later";
}
function timeline() {
  const ev = D.story.events || [];
  if (!ev.length) return "";
  // On a phone the gap note moves under the date and labels wrap.
  const W = fw(), nar = narrow(), rh = nar ? 54 : 40, x0 = nar ? 96 : 150, H = 24 + ev.length * rh;
  let s = `<line x1="${x0}" y1="20" x2="${x0}" y2="${H - 20}" stroke="${T.line}" stroke-width="3"/>`;
  ev.forEach((e, i) => {
    const y = 24 + i * rh, bid = /^Bid in/.test(e.label), close = /closes/.test(e.label);
    const col = bid ? T.amber : close ? T.coral : T.blue;
    const day = `${e.at.slice(8, 10)}/${e.at.slice(5, 7)} ${e.at.slice(11)}`;
    s += `<g class="a bl-slide"${d(150 + i * 160)}>` + t(x0 - 16, y + 4, day, { size: nar ? 10.5 : 12, anchor: "end", fill: T.faint, mono: true }) +
      `<circle cx="${x0}" cy="${y}" r="${bid ? 6 : 7}" fill="${col}" stroke="${T.panel}" stroke-width="3"/>` +
      wrapText(x0 + 16, y + 4, bid ? "Bid received from " + firm(e.label.replace("Bid in: ", "")) : e.label,
        Math.floor((W - x0 - (nar ? 24 : 120)) / 7), 15, { size: 13, weight: bid ? null : 600, fill: close ? T.coral : T.text });
    if (i) {
      const g = gapLabel(Date.parse(e.at) - Date.parse(ev[i - 1].at));
      s += nar ? t(x0 - 16, y + 18, g, { size: 10.5, anchor: "end", fill: T.faint })
               : t(W - 10, y + 4, g, { size: 11, anchor: "end", fill: T.faint });
    }
    s += "</g>";
  });
  return svg(W, H, "The tender's timeline", s);
}

function sliderFig(v) {
  const est = D.story.estimate || 0, h = D.hist;
  const W = fw(), H = 300, x0 = 24, x1 = W - 20, yb = 200, lo = 0, hi = 25;
  const X = (p) => x0 + (x1 - x0) * (p - lo) / (hi - lo);
  const bars = []; let max = 1;
  (h.all || []).forEach((c, i) => {
    const p = h.lo + i * h.step;
    if (p < lo - 0.01 || p > hi + 0.01) return;
    bars.push([p, c, (h.ident || [])[i] || 0]); max = Math.max(max, c);
  });
  const bw = (x1 - x0) / ((hi - lo) / h.step + 1);
  let s = "";
  bars.forEach(([p, a, b]) => {
    const hA = 120 * a / max, hI = 120 * b / max, x = X(p) - bw / 2;
    s += `<rect x="${x + 0.5}" y="${yb - hA}" width="${Math.max(1, bw - 1)}" height="${hA}" rx="1.5" fill="${T.slate}" opacity=".35"><title>${p}% below: ${a.toLocaleString("en-IN")} bids</title></rect>`;
    if (hI) s += `<rect x="${x + 0.5}" y="${yb - hI}" width="${Math.max(1, bw - 1)}" height="${hI}" rx="1.5" fill="${T.coral}"/>`;
  });
  const tiers = narrow() ? [[0, 5, "none", T.teal], [5, 15, "extra", T.amber], [15, 25, "larger", T.coral]]
    : [[0, 5, "no extra deposit", T.teal], [5, 15, "extra deposit", T.amber], [15, 25, "larger extra deposit", T.coral]];
  tiers.forEach(([a, b, l, c]) => {
    s += `<rect x="${X(a)}" y="${yb + 8}" width="${X(b) - X(a) - 2}" height="20" rx="6" fill="${c}" opacity=".85"/>` +
      t((X(a) + X(b)) / 2, yb + 22, l, { size: 11, anchor: "middle", fill: T.panel, weight: 600 });
  });
  [0, 5, 10, 15, 20, 25].forEach((p) => { s += t(X(p), yb + 46, p + "%", { size: 11, anchor: "middle", fill: T.faint, mono: true }); });
  const x = X(v), tier = v <= 5 ? "No extra deposit" : v <= 15 ? "Extra deposit owed" : "Larger extra deposit owed";
  s += `<line x1="${x}" y1="40" x2="${x}" y2="${yb + 30}" stroke="${T.blue}" stroke-width="2.5"/>`;
  if (narrow()) {
    s += t(W / 2, 16, `you bid ${inr(est * (1 - v / 100), 2)}`, { size: 13, anchor: "middle", weight: 650, fill: T.blue }) +
      t(W / 2, 32, tier, { size: 12, anchor: "middle", fill: T.blue });
    s += t(x0, H - 22, "grey: every priced Corporation bid since 2019", { size: 10.5, fill: T.faint }) +
      t(x0, H - 8, "coral: identical to another firm's", { size: 10.5, fill: T.faint });
  } else {
    s += t(Math.min(Math.max(x, 120), W - 120), 30, `you bid ${inr(est * (1 - v / 100), 2)} \u00b7 ${tier}`, { size: 13, anchor: "middle", weight: 650, fill: T.blue });
    s += t(x0, H - 10, "grey: every priced Corporation bid since 2019 \u00b7 coral: bids identical to another firm's", { size: 11, fill: T.faint });
  }
  return svg(W, H, "Deposit thresholds and where bids sit", s);
}

/* Pixel marks, as in the desk scene: an X for rejected, a tick for accepted.
   Each cell pops in after the one before, so the mark draws itself. */
const X_MARK = [[0,0],[1,1],[2,2],[3,3],[4,4],[5,5],[6,6],[6,0],[5,1],[4,2],[2,4],[1,5],[0,6]];
const TICK = [[0,4],[1,5],[2,6],[3,5],[4,4],[5,3],[6,2],[7,1],[8,0]];
function pixMark(x, y, kind, delay, sc = 3) {
  const cells = kind === "x" ? X_MARK : TICK, col = kind === "x" ? T.coral : T.teal;
  return cells.map(([cx, cy], i) => `<rect class="a bl-pop" x="${x + cx * sc}" y="${y + cy * sc}" width="${sc}" height="${sc}" fill="${col}"${d(delay + i * 45)}/>`).join("");
}

function funnel() {
  const bids = ((D.amma || {}).bids || []).slice().sort((a, b) => (a.value_num || 0) - (b.value_num || 0));
  if (!bids.length) return "";
  const W = fw(), nar = narrow(), rh = nar ? 58 : 42, H = 40 + bids.length * rh + (nar ? 76 : 60);
  const cheapest = bids[0].value_num;
  let s = "";
  bids.forEach((b, i) => {
    const y = 30 + i * rh, rej = /^Rejected/.test(b.status || "");
    const pct = b.pct != null ? String(b.pct).replace(/^-/, "\u2212") + "%" : "";
    const status = rej ? "Rejected: " + (b.remarks || "") : `${b.rank || ""} \u00b7 ${b.remarks || ""}`;
    s += `<g class="a ${rej ? "bl-reject" : "bl-pop"}"${d(300 + i * 240)}>` +
      `<rect x="10" y="${y}" width="${W - 20}" height="${rh - 8}" rx="10" fill="${rej ? T.soft : T.panel}" stroke="${b.same > 1 ? T.coral : T.line}"/>` +
      pixMark(22, y + (nar ? 14 : 6), rej ? "x" : "tick", 500 + i * 240) +
      t(58, y + 22, firm(b.bidder), { size: 13, weight: 600, fill: rej ? T.faint : T.text });
    if (nar) {
      s += t(58, y + 40, `${pct}  ${inr(b.value_num, 2)}`, { size: 12, fill: rej ? T.faint : T.muted, mono: true }) +
        t(W - 20, y + 40, rej ? "Rejected" : (b.rank || ""), { size: 12, anchor: "end", fill: rej ? T.coral : T.teal, weight: 600 });
    } else {
      s += t(310, y + 22, pct, { size: 13, fill: T.muted, mono: true }) +
        t(390, y + 22, inr(b.value_num, 2), { size: 13, weight: 650, fill: rej ? T.faint : T.text, mono: true }) +
        t(W - 26, y + 22, status, { size: 12, anchor: "end", fill: rej ? T.coral : T.teal, weight: 600 });
    }
    s += "</g>";
    if (rej) s += `<line class="a bl-strike" x1="54" y1="${y + 17}" x2="${W - 20}" y2="${y + 17}" stroke="${T.coral}" stroke-width="2"${d(1800 + i * 200)}/>`;
  });
  const won = bids.filter((b) => /^Accepted/.test(b.status || ""));
  if (won.length) {
    const msg = `${won.length} firms tied at ${inr(won[0].value_num, 2)}, ${inr(won[0].value_num - cheapest, 2)} above the cheapest bid received`;
    s += wrapText(14, H - (nar ? 44 : 18), msg, Math.floor((W - 28) / 7.4), 17, { size: 13, weight: 650, fill: T.coral, cls: "a", d: 2500 });
  }
  return svg(W, H, "Six bids, two rejected", s);
}

function remarks() {
  const L = D.lowrej, cls = (L.classes || []).filter((k) => L.remarks_case[k] || L.remarks_all[k]);
  let na = 0, nc = 0;
  cls.forEach((k) => { na += L.remarks_all[k] || 0; nc += L.remarks_case[k] || 0; });
  if (!nc) return "";
  const W = fw(), nar = narrow(), rh = nar ? 72 : 54, x0 = nar ? 10 : 200, w = W - x0 - 70;
  const H = 20 + cls.length * rh + (nar ? 46 : 30);
  let s = "";
  cls.forEach((k, i) => {
    const y = (nar ? 30 : 14) + i * rh, pc = 100 * (L.remarks_case[k] || 0) / nc, pa = 100 * (L.remarks_all[k] || 0) / na;
    s += (nar ? t(x0, y - 6, k, { size: 13, weight: 600 }) : t(x0 - 12, y + 24, k, { size: 13, anchor: "end" })) +
      `<rect class="a bl-grow" x="${x0}" y="${y}" width="${Math.max(2, w * pc / 100)}" height="18" rx="5" fill="${T.coral}"${d(200 + i * 150)}/>` +
      t(x0 + w * pc / 100 + 8, y + 14, pc.toFixed(1) + "%", { size: 12, weight: 650, mono: true }) +
      `<rect class="a bl-grow" x="${x0}" y="${y + 22}" width="${Math.max(2, w * pa / 100)}" height="18" rx="5" fill="${T.slate}" opacity=".7"${d(300 + i * 150)}/>` +
      t(x0 + w * pa / 100 + 8, y + 36, pa.toFixed(1) + "%", { size: 12, fill: T.muted, mono: true });
  });
  if (nar) s += t(x0, H - 22, `coral: rejected while cheapest (${nc})`, { size: 11, fill: T.faint }) +
    t(x0, H - 8, `grey: every rejected priced bid (${na.toLocaleString("en-IN")})`, { size: 11, fill: T.faint });
  else s += t(x0, H - 6, `coral: rejected while cheapest (${nc}) \u00b7 grey: every rejected priced bid (${na.toLocaleString("en-IN")})`, { size: 11, fill: T.faint });
  return svg(W, H, "What the office wrote on rejected bids", s);
}

/* Words onto lines of at most `per` characters. */
function wrapLines(str, per) {
  const lines = [""];
  String(str || "").split(/\s+/).forEach((w) => {
    const cur = lines[lines.length - 1];
    if (cur && (cur + " " + w).length > per) lines.push(w);
    else lines[lines.length - 1] = cur ? cur + " " + w : w;
  });
  return lines;
}
/* A legend laid out in rows that wrap inside the chart width; on a narrow
   grid the last items used to run off the right edge. */
function legendRows(items, x0, y0, W) {
  let s = "", x = x0, y = y0;
  items.forEach(([c, l, outline]) => {
    const w = 26 + l.length * 6.6;
    if (x > x0 && x + w > W - 10) { x = x0; y += 22; }
    s += outline ? `<rect x="${x}" y="${y - 11}" width="14" height="14" rx="4" fill="none" stroke="${c}" stroke-width="2"/>`
      : `<rect x="${x}" y="${y - 11}" width="14" height="14" rx="4" fill="${c}"/>`;
    s += t(x + 20, y, l, { size: 12, fill: T.muted });
    x += w + 14;
  });
  return { svg: s, bottom: y + 12 };
}

/* The street-by-firm grid, for any ward batch. Each row is as tall as its
   wrapped street name: some titles list five or six streets, and a fixed row
   height let them run into the next row. */
function grid(b) {
  b = b || D.grid;
  const firms = b.firms.slice(0, 10), rows = b.tenders;
  if (!rows.length) return "";
  const lw = 220, cw = 74, top = 170, W = Math.max(560, lw + firms.length * cw + 130), LH = 13;
  const heights = rows.map((r) => Math.max(38, wrapLines(r.street, 30).length * LH + 12));
  const ys = []; let acc = top;
  heights.forEach((h) => { ys.push(acc); acc += h; });
  const leg = legendRows([[T.slate, "exactly 4.99% below"], [T.amber, "14.99% or 15% below"],
                          [T.teal, "any other price"], [T.text, "lowest bid on the street", true]], 10, acc + 26, W);
  const H = leg.bottom + 8;
  let s = "";
  firms.forEach((f, j) => {
    const x = lw + j * cw + cw / 2;
    s += `<text x="${x}" y="${top - 10}" fill="${T.muted}" font-size="11" font-family="system-ui,-apple-system,sans-serif" transform="rotate(-38 ${x} ${top - 10})">${esc(firm(f))}</text>`;
  });
  rows.forEach((r, i) => {
    const y = ys[i], rh = heights[i], mine = r.tender_id === D.story.tender_id;
    const lines = wrapLines(r.street, 30), ty = y + rh / 2 - ((lines.length - 1) * LH) / 2 + 4;
    s += `<a href="/tender/${esc(r.tender_id)}">` + lines.map((l, k) => t(lw - 10, ty + k * LH, l,
      { size: 11.5, anchor: "end", weight: mine ? 700 : null, fill: mine ? T.blue : T.text })).join("") + "</a>";
    const best = Math.max(...r.bids.map((x) => (x.pct == null ? -99 : x.pct)));
    const cy = y + rh / 2 - 16;
    firms.forEach((f, j) => {
      const bid = r.bids.find((x) => x.bidder === f), x = lw + j * cw;
      if (!bid) {
        s += `<rect x="${x + 3}" y="${cy}" width="${cw - 6}" height="32" rx="6" fill="none" stroke="${T.line}" stroke-dasharray="2 3"/>`;
        return;
      }
      const p = bid.pct;
      const col = Math.abs(p - 4.99) <= 0.02 ? T.slate : (Math.abs(p - 14.99) <= 0.02 || Math.abs(p - 15) <= 0.02) ? T.amber : T.teal;
      const win = Math.abs(p - best) < 0.005;
      s += `<g class="a bl-pop"${d(150 + i * 90 + j * 30)}><rect x="${x + 3}" y="${cy}" width="${cw - 6}" height="32" rx="6" fill="${col}"` +
        (win ? ` stroke="${T.text}" stroke-width="2"` : "") + "/>" +
        t(x + cw / 2, cy + 20, p.toFixed(2) + "%", { size: 11, anchor: "middle", fill: T.panel, weight: 650, mono: true }) +
        `<title>${esc(firm(f))}, ${esc(r.street)}: ${p.toFixed(2)}% below${win ? " (lowest)" : ""}</title></g>`;
    });
  });
  s += leg.svg;
  return svg(W, H, `Every bid on every road cut in Ward ${b.ward || 181}`, s).replace('class="bl-svg"', 'class="bl-svg bl-svg-wide"');
}

function wardScatter() {
  const all = (D.wards || {}).all || [];
  if (!all.length) return "";
  const W = fw(), H = 320, x0 = 50, x1 = W - 20, y0 = 20, yb = 260;
  const maxN = Math.max(...all.map((b) => b.n));
  const X = (n) => x0 + (x1 - x0) * Math.log(n) / Math.log(maxN + 1);
  const Y = (p) => yb - (yb - y0) * p;
  let s = "";
  [0, 0.25, 0.5, 0.75, 1].forEach((p) => {
    s += `<line x1="${x0}" y1="${Y(p)}" x2="${x1}" y2="${Y(p)}" stroke="${T.line}"/>` + t(x0 - 8, Y(p) + 4, Math.round(p * 100) + "%", { size: 11, anchor: "end", fill: T.faint, mono: true });
  });
  [4, 8, 16, 32, 64].filter((n) => n <= maxN + 1).forEach((n) => { s += t(X(n), yb + 18, n, { size: 11, anchor: "middle", fill: T.faint, mono: true }); });
  const shown = new Set(((D.wards || {}).shown || []).map((b) => b.day + b.ward));
  all.forEach((b, i) => {
    const p = b.line / b.bids, r = 3 + Math.min(7, b.everywhere * 1.6), hl = shown.has(b.day + b.ward);
    s += `<circle class="a bl-pop" cx="${X(b.n).toFixed(1)}" cy="${Y(p).toFixed(1)}" r="${r}" fill="${hl ? T.coral : T.blue}" fill-opacity="${hl ? 0.85 : 0.35}" stroke="${hl ? T.coral : "none"}"${d(Math.min(1500, i * 6))}>` +
      `<title>Ward ${b.ward}, ${b.day} (${esc(b.office)}): ${b.n} tenders, ${b.line} of ${b.bids} bids on the line, ${b.everywhere} firm(s) on every street</title></circle>`;
  });
  s += t((x0 + x1) / 2, H - 14, "tenders in the batch (log scale)", { size: 11, anchor: "middle", fill: T.faint });
  s += `<text x="16" y="${(y0 + yb) / 2}" fill="${T.faint}" font-size="11" font-family="system-ui,sans-serif" text-anchor="middle" transform="rotate(-90 16 ${(y0 + yb) / 2})">bids exactly at 4.99% or 14.99%</text>`;
  return svg(W, H, "Every same-day road-cut batch", s);
}

function years() {
  const by = D.ident_by_year, ys = Object.keys(by).sort();
  const W = fw(), H = 280, x0 = 44, yb = 220;
  let max = 0;
  ys.forEach((y) => { const v = by[y]; max = Math.max(max, v[1] ? 100 * v[0] / v[1] : 0, v[3] ? 100 * v[2] / v[3] : 0); });
  max = Math.ceil(max / 5) * 5 || 5;
  let s = "";
  for (let k = 0; k <= max; k += 5) {
    const yy = yb - 180 * k / max;
    s += `<line x1="${x0}" y1="${yy}" x2="${W - 10}" y2="${yy}" stroke="${T.line}"/>` + t(x0 - 8, yy + 4, k + "%", { size: 11, anchor: "end", fill: T.faint, mono: true });
  }
  const band = (W - x0 - 10) / ys.length, bw = Math.min(26, band * 0.3);
  ys.forEach((y, i) => {
    const v = by[y], cx = x0 + band * i + band / 2;
    [[v[1] ? 100 * v[0] / v[1] : 0, T.coral], [v[3] ? 100 * v[2] / v[3] : 0, T.slate]].forEach(([p, c], j) => {
      const h = 180 * p / max, x = cx - bw - 2 + j * (bw + 4);
      s += `<rect class="a bl-rise" x="${x}" y="${yb - h}" width="${bw}" height="${h}" rx="4" fill="${c}"${d(150 + i * 110 + j * 60)}/>`;
      if (!j) s += t(x + bw / 2, yb - h - 6, p.toFixed(1) + "%", { size: 10.5, anchor: "middle", weight: 650, cls: "a", d: 400 + i * 110, mono: true });
    });
    s += t(cx, yb + 18, y, { size: 12, anchor: "middle", fill: T.muted, mono: true });
  });
  s += `<rect x="${x0}" y="${H - 22}" width="12" height="12" rx="3" fill="${T.coral}"/>` + t(x0 + 18, H - 12, "Corporation of Chennai", { size: 12, fill: T.muted }) +
    `<rect x="${x0 + 190}" y="${H - 22}" width="12" height="12" rx="3" fill="${T.slate}"/>` + t(x0 + 208, H - 12, narrow() ? "other depts" : "the other large departments", { size: 12, fill: T.muted });
  return svg(W, H, "Identical bids by year", s);
}

let turnTimer = null;
function turns(upto) {
  const tr = D.turns, seq = tr.seq || [];
  if (!seq.length) return "";
  const n = upto == null ? seq.length : upto;
  const sz = narrow() ? 13 : 18, gap = narrow() ? 3 : 4, x0 = 10, y0 = narrow() ? 76 : 60;
  const cols = Math.floor((fw() - 2 * x0) / (sz + gap));
  const rows = Math.ceil(seq.length / cols), W = x0 * 2 + cols * (sz + gap), H = y0 + rows * (sz + gap) + 30;
  let s = "", ca = 0, cb = 0, co = 0;
  for (let i = 0; i < n; i++) {
    const w = seq[i][1];
    if (w === "a") ca++; else if (w === "b") cb++; else co++;
    const x = x0 + (i % cols) * (sz + gap), y = y0 + Math.floor(i / cols) * (sz + gap);
    s += `<rect x="${x}" y="${y}" width="${sz}" height="${sz}" rx="5" fill="${w === "a" ? T.blue : w === "b" ? T.teal : T.line}"><title>${esc(seq[i][0])}: ${w === "a" ? firm(tr.a) : w === "b" ? firm(tr.b) : "another firm or a tie"} lowest${seq[i][2] === 2 ? ", no other bidder" : ""}</title></rect>`;
  }
  const nar = narrow(), bx = nar ? x0 : x0 + 300, by2 = nar ? 34 : 12;
  s += `<rect x="${x0}" y="12" width="14" height="14" rx="4" fill="${T.blue}"/>` + t(x0 + 20, 24, `${firm(tr.a)} lowest: ${ca}`, { size: 13, weight: 650 }) +
    `<rect x="${bx}" y="${by2}" width="14" height="14" rx="4" fill="${T.teal}"/>` + t(bx + 20, by2 + 12, `${firm(tr.b)} lowest: ${cb}`, { size: 13, weight: 650 }) +
    t(x0, nar ? 66 : 46, `meeting ${n} of ${seq.length}${co ? ` \u00b7 another firm or a tie: ${co}` : ""}`, { size: 11.5, fill: T.faint, mono: true });
  return svg(W, H, "Two firms taking turns", s);
}
function playTurns() {
  const host = document.getElementById("fig-turns");
  if (!host) return;
  clearInterval(turnTimer);
  const total = D.turns.seq.length;
  if (REDUCED) { host.innerHTML = turns(); return; }
  let n = 0;
  turnTimer = setInterval(() => {
    n = Math.min(total, n + Math.max(1, Math.round(total / 120)));
    host.innerHTML = turns(n);
    if (n >= total) clearInterval(turnTimer);
  }, 40);
}

function bunch() {
  const b = D.bunch["50 lakh"], bins = b.bins;
  const W = fw(), H = 270, x0 = 44, yb = 210;
  let max = Math.max(...bins); max = Math.ceil(max / 100) * 100;
  const bw = (W - x0 - 10) / bins.length;
  let s = "";
  for (let k = 0; k <= max; k += max / 4) {
    const yy = yb - 170 * k / max;
    s += `<line x1="${x0}" y1="${yy}" x2="${W - 10}" y2="${yy}" stroke="${T.line}"/>` + t(x0 - 8, yy + 4, Math.round(k), { size: 11, anchor: "end", fill: T.faint, mono: true });
  }
  bins.forEach((c, i) => {
    const lo = (b.lo + i * b.step) / 1e5, h = 170 * c / max, x = x0 + i * bw, under = lo + b.step / 1e5 <= 50;
    s += `<rect class="a bl-rise" x="${x + 2}" y="${yb - h}" width="${bw - 4}" height="${h}" rx="4" fill="${under ? T.blue : T.slate}" opacity="${under ? 0.85 : 0.6}"${d(100 + i * 60)}><title>₹${lo}–${lo + b.step / 1e5} lakh: ${c} tenders</title></rect>`;
    if (i % 2 === 0) s += t(x + bw / 2, yb + 18, lo + "L", { size: 10.5, anchor: "middle", fill: T.faint, mono: true });
  });
  const lx = x0 + ((50e5 - b.lo) / b.step) * bw;
  s += `<line x1="${lx}" y1="30" x2="${lx}" y2="${yb}" stroke="${T.coral}" stroke-width="2" stroke-dasharray="5 4"/>` + t(lx + 6, 40, "₹50 lakh", { size: 12, fill: T.coral, weight: 650 });
  s += wrapText(x0, H - 22, "Corporation tender estimates since 2022, \u20b930\u201370 lakh, in \u20b92.5 lakh steps", Math.floor((W - x0) / 6.2), 14, { size: 11, fill: T.faint });
  return svg(W, H, "Estimates bunch under 50 lakh", s);
}

const STATUS = { measured: "Shown in the records", partial: "Partly visible", invisible: "Not visible on the portal", not_found: "Tested, not found" };
function cards() {
  const host = document.getElementById("bl-cards");
  if (!host) return;
  host.innerHTML = D.patterns.map((p, i) => {
    const m = p.metric && D.metrics[p.metric];
    return `<article class="bl-card a bl-pop" data-status="${p.status}"${d(i * 60)}>` +
      `<header><span class="bl-st bl-st-${p.status}">${STATUS[p.status]}</span><h3>${esc(p.name)}</h3><p>${esc(p.tagline)}</p></header>` +
      (m ? `<div class="bl-card-fig"><b>${esc(m.value)}</b><span>${esc(m.label)}</span><small>${esc(m.base)}</small></div>` : "") +
      `<div class="bl-mm bl-mm-mini" data-steps="${esc(JSON.stringify(p.steps))}" id="mm-card-${esc(p.id)}"></div>` +
      `<p class="bl-card-signal"><b>What the records show:</b> ${esc(p.signal)}</p>` +
      ((p.example || p.where) ? `<p class="bl-card-links">${p.example ? `<a class="bl-mono" href="/tender/${esc(p.example)}">${esc(p.example)}</a>` : ""}${p.where ? ` <a href="/db${esc(p.where)}">See it on /db</a>` : ""}</p>` : "") +
      "</article>";
  }).join("");
}

/* ---------- ward explorer ---------- */

let wardIdx = 0, wardInit = false;
function wardChips() {
  const host = document.getElementById("bl-ward-chips");
  const shown = (D.wards || {}).shown || [];
  if (!host || !shown.length) return;
  if (!wardInit) {
    const story = shown.findIndex((b) => b.ward === 181 && b.day === "2026-07-28");
    if (story >= 0) wardIdx = story;
    wardInit = true;
  }
  host.innerHTML = shown.map((b, i) => `<button type="button" role="tab" class="bl-chip${i === wardIdx ? " is-on" : ""}" aria-selected="${i === wardIdx}" data-i="${i}">` +
    `Ward ${b.ward} <small>${b.day.slice(8, 10)}/${b.day.slice(5, 7)}/${b.day.slice(0, 4)} · ${b.n} tenders · ${Math.round(100 * b.line / b.bids)}% on the line</small></button>`).join("");
}
function drawWard() {
  const host = document.getElementById("fig-wards"), cap = document.getElementById("bl-wards-cap");
  const b = ((D.wards || {}).shown || [])[wardIdx];
  if (!host || !b) return;
  host.innerHTML = grid(b);
  if (cap) cap.textContent = `Ward ${b.ward}, ${b.office}, published ${b.day}: ${b.n} tenders worth ₹${(b.total / 1e5).toFixed(1)} lakh. ` +
    `${b.line} of ${b.bids} bids sit exactly on the 4.99% or 14.99% line; ${b.ties} street(s) ended in an all-way tie. ` +
    (b.everywhere.length ? `Bid on every street in the batch: ${b.everywhere.map(firm).join(", ")}.` : "No firm bid on every street.");
  host.closest(".bl-fig")?.classList.add("bl-in");
}

/* ---------- Mermaid ---------- */

let mermaid = null;
async function loadMermaid() {
  if (mermaid) return mermaid;
  mermaid = (await import("https://cdn.jsdelivr.net/npm/mermaid@11.17.2/dist/mermaid.esm.min.mjs")).default;
  // Mermaid sizes every box by measuring its text. Measured before Kalam has
  // loaded, the boxes fit the fallback font and the real one is clipped.
  try { await Promise.all([document.fonts.load("16px Kalam"), document.fonts.load("700 16px Kalam")]); } catch (e) { /* fallback font */ }
  const dk = isDark();
  mermaid.initialize({
    startOnLoad: false, securityLevel: "strict", look: "handDrawn", theme: "base",
    fontFamily: "Kalam, 'Comic Sans MS', cursive",
    themeVariables: {
      fontFamily: "Kalam, 'Comic Sans MS', cursive", fontSize: "16px",
      background: dk ? "#151821" : "#ffffff",
      primaryColor: dk ? "#1d2633" : "#eef5fa", primaryBorderColor: dk ? "#6fb7e6" : "#3a8bc4",
      primaryTextColor: dk ? "#dfe3ea" : "#2b3340", lineColor: dk ? "#8792a2" : "#7c8796",
      secondaryColor: dk ? "#2a2219" : "#fbf2e2", tertiaryColor: dk ? "#1a2a24" : "#eaf6f1",
      noteBkgColor: dk ? "#2a2219" : "#fbf2e2", noteBorderColor: dk ? "#e9c46a" : "#d29a2e",
      actorBkg: dk ? "#1d2633" : "#eef5fa", actorBorder: dk ? "#6fb7e6" : "#3a8bc4",
      quadrant1Fill: dk ? "#2b1f1f" : "#fbecea", quadrant2Fill: dk ? "#1d2633" : "#eef5fa",
      quadrant3Fill: dk ? "#1a1f24" : "#f5f7f9", quadrant4Fill: dk ? "#2a2219" : "#fbf2e2",
      quadrantPointFill: dk ? "#ee8b84" : "#d8675f",
    },
    flowchart: { curve: "basis", htmlLabels: true, padding: 14 },
    sequence: { mirrorActors: false, showSequenceNumbers: true },
    sankey: { showValues: true, linkColor: "gradient", width: 900, height: 460, nodeAlignment: "left" },
    quadrantChart: { chartWidth: 720, chartHeight: 540, pointLabelFontSize: 14, pointRadius: 7 },
  });
  return mermaid;
}

const q = (s) => String(s).replace(/"/g, "'").replace(/[<>]/g, "");
function animateEdges(code) {
  // Mermaid 11 animates an edge given an id: A e1@--> B, then e1@{ animate: true }.
  let k = 0;
  code = code.replace(/ --> /g, () => ` e${++k}@--> `);
  for (let i = 1; i <= k; i++) code += `\n  e${i}@{ animate: true }`;
  return code;
}
function mmLife() {
  const s = D.story, ev = s.events || [];
  const at = (re) => { const e = ev.find((x) => re.test(x.label)); return e ? `${e.at.slice(8, 10)}/${e.at.slice(5, 7)} ${e.at.slice(11)}` : ""; };
  const bids = ev.filter((e) => /^Bid in/.test(e.label));
  // Two rows: nine boxes in one line were squeezed until their labels clipped.
  return animateEdges(`flowchart TB
  subgraph R1[" "]
    direction LR
    A(["Metrowater cuts<br/>the road"]) --> B["Zone 14 estimates<br/>${q(inr(s.estimate))}"]
    B --> C["Published<br/>${q(at(/^Published/))}"]
    C --> D{{"${bids.length} sealed bids<br/>on the last morning"}}
  end
  subgraph R2[" "]
    direction LR
    E["Opened<br/>${q(at(/^Bids opened/))}"] --> F["Technical evaluation<br/>by a committee of one"]
    F --> G["Financial evaluation<br/>${q(at(/^Financial/))}"]
    G --> H(("All ${bids.length}<br/>tied at L1"))
    H --> I["Award: the<br/>officer chooses"]
  end
  R1 --> R2
  style R1 fill:none,stroke:none
  style R2 fill:none,stroke:none
  classDef hot fill:#fbecea,stroke:#d8675f,color:#2b3340
  class H,I hot`);
}
function mmRing() {
  return `sequenceDiagram
  autonumber
  participant G as The group
  participant C as Cover firms
  participant W as This street's winner
  participant P as tntenders.gov.in
  participant O as Evaluating officer
  G->>W: You take this street
  G->>C: Bid, but at 4.99% below
  C->>P: Quote -4.99%
  W->>P: Quote -14.99%
  Note over P: Several bids. It looks contested.
  P->>O: Bids opened
  O-->>W: Lowest bid, L1
  Note over C,W: Next street, swap roles
  rect rgba(216,103,95,0.10)
    Note over C,O: An outsider quotes -18.5%
    O-->>P: Outsider: Not qualified
  end`;
}
function mmGate() {
  const bids = ((D.amma || {}).bids || []).slice().sort((a, b) => (a.value_num || 0) - (b.value_num || 0));
  const rej = bids.filter((b) => /^Rejected/.test(b.status || "")), acc = bids.filter((b) => /^Accepted/.test(b.status || ""));
  const gap = acc.length && rej.length ? acc[0].value_num - rej[0].value_num : 0;
  return animateEdges(`flowchart TD
  A["${bids.length} bids received"] --> B{"Technical<br/>evaluation"}
  B --> R["${rej.length} cheapest<br/>${q(rej.map((b) => firm(b.bidder)).join(", "))}<br/>Not qualified"]
  B --> K["${acc.length} at exactly -14.99%<br/>${q(inr(acc[0] ? acc[0].value_num : 0, 2))} each"]
  K --> T(("${acc.length}-way tie<br/>at L1"))
  T --> X["The public pays<br/>${q(inr(gap, 2))} more"]
  classDef out fill:#fbecea,stroke:#d8675f,color:#2b3340
  class R,X out`);
}
function mmFlow() {
  const c = D.coc_totals;
  if (!c || !c.contested) return "";
  const none = c.contested - c.ident, l1 = c.l1tie, losing = Math.max(0, c.ident - c.l1tie);
  return `sankey-beta
Contested tenders,No identical bids,${none}
Contested tenders,Identical bids,${c.ident}
Identical bids,Tied at the lowest price,${l1}
Identical bids,Tied group lost to another firm,${losing}
`;
}
function mmQuad() {
  const f = (D.firms || []).filter((x) => x.priced >= 5);
  if (!f.length) return "";
  const maxP = Math.max(...f.map((x) => x.priced));
  // Points are numbered and the key below names them: firms that bid alike sit
  // close together, and their names drawn on the chart ran over each other.
  const key = document.getElementById("mm-quad-key");
  if (key) key.innerHTML = f.map((x, i) => `<li><b>${i + 1}</b> ${esc(firm(x.firm))}: ` +
    `${x.ident} of ${x.priced} priced bids matched another firm's (${Math.round(100 * x.ident / x.priced)}%)</li>`).join("");
  const pts = f.map((x, i) => {
    const name = String(i + 1);
    // Kept inside 0.05-0.9 so no point or its label sits on the chart edge.
    const px = (0.05 + 0.85 * Math.log(x.priced) / Math.log(maxP + 1)).toFixed(3);
    const py = (0.04 + 0.9 * Math.min(1, x.ident / x.priced)).toFixed(3);
    return `  ${name}: [${px}, ${py}]`;
  }).join("\n");
  return `quadrantChart
  x-axis Few priced bids --> Many priced bids
  y-axis Rarely matches another firm --> Usually matches another firm
  quadrant-1 Busy and matching
  quadrant-2 Few bids, mostly matching
  quadrant-3 Few bids, rarely matching
  quadrant-4 Busy, rarely matching
${pts}`;
}
function mmSteps(steps) {
  return animateEdges("flowchart TD\n" + steps.map((s, i) => `  S${i}["${q(s)}"]`).join("\n") + "\n" +
    steps.slice(1).map((_, i) => `  S${i} --> S${i + 1}`).join("\n"));
}

let mmSeq = 0;
async function renderMermaid(host, code) {
  if (!host || !code) return;
  try {
    const m = await loadMermaid();
    const { svg: out } = await m.render(`mmx${++mmSeq}`, code);
    host.innerHTML = out;
    const s = host.querySelector("svg");
    if (s) { s.setAttribute("data-capture-raw", "1"); s.classList.add("bl-mmsvg"); }
  } catch (e) {
    host.innerHTML = `<p class="bl-small">This diagram could not be drawn (${esc(e.message || e)}).</p>`;
  }
}
function mermaidAll() {
  const figs = { "mm-life": mmLife, "mm-ring": mmRing, "mm-gate": mmGate, "mm-flow": mmFlow, "mm-quad": mmQuad };
  const io = new IntersectionObserver((es) => es.forEach((e) => {
    if (!e.isIntersecting) return;
    io.unobserve(e.target);
    const id = e.target.id;
    if (figs[id]) renderMermaid(e.target, figs[id]());
    else if (e.target.dataset.steps) renderMermaid(e.target, mmSteps(JSON.parse(e.target.dataset.steps)));
    e.target.closest(".bl-fig, .bl-card")?.classList.add("bl-in");
  }), { rootMargin: "300px 0px" });
  document.querySelectorAll(".bl-mm").forEach((n) => { n.innerHTML = ""; io.observe(n); });
}

/* ---------- pixel scenes ---------- */

const scenes = {};
async function pixelAll() {
  if (!document.querySelector(".bl-px")) return;
  let P;
  try { P = await import(`./pixel.js${V}`); } catch (e) {
    document.querySelectorAll(".bl-px").forEach((h) => { h.innerHTML = '<p class="bl-small">This animation needs WebGL.</p>'; });
    return;
  }
  const so = (D.same_owner || [])[0] || {};
  const defs = {
    "px-road": () => P.roadScene(document.getElementById("px-road"), D.story),
    "px-bids": () => P.bidsScene(document.getElementById("px-bids"), D.story),
    "px-desk": () => P.deskScene(document.getElementById("px-desk"), D.amma || {}),
    "px-proxy": () => P.proxyScene(document.getElementById("px-proxy"),
      { a_display: firm(so.a), b_display: firm(so.b), gstin: so.gstin_a }),
  };
  for (const id in defs) {
    const host = document.getElementById(id);
    if (!host) continue;
    try { scenes[id] = defs[id](); P.autoplay(scenes[id], host); } catch (e) {
      host.innerHTML = '<p class="bl-small">This animation needs WebGL.</p>';
    }
  }
  bars(true);
}

/* ---------- the ward map ---------- */

let wmap = null, wmStory = null;
async function mapAll() {
  const host = document.getElementById("fig-map");
  if (!host || !D.ward_stats) return;
  let W;
  try { W = await import(`./wardmap.js${V}`); } catch (e) { host.innerHTML = '<p class="bl-small">The map could not load.</p>'; return; }
  const legend = document.getElementById("fig-map-legend");
  const start = () => {
    if (wmap) return;
    wmap = new W.WardMap(host, { rows: D.ward_stats, metric: "line", story: { ward: 181, zone: 14 } });
    legend.innerHTML = W.legendHtml("line");
    wmap.ready.then(() => {
      if (!REDUCED) wmStory = wmap.playStory(); else wmap.focus(181);
      bars(true);
    }).catch(() => { host.innerHTML = '<p class="bl-small">The map needs WebGL.</p>'; });
  };
  new IntersectionObserver((es, io) => es.forEach((e) => {
    if (e.isIntersecting) { io.disconnect(); start(); }
  }), { threshold: 0.25 }).observe(host);
  document.querySelector('[data-fig="map"] .wm-controls')?.addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b || !wmap) return;
    if (b.dataset.metric) {
      b.parentElement.querySelectorAll("[data-metric]").forEach((x) => x.classList.toggle("is-on", x === b));
      wmap.refresh({ metric: b.dataset.metric });
      legend.innerHTML = W.legendHtml(b.dataset.metric);
    } else if (b.id === "wm-replay") wmap.playStory();
    else if (b.id === "wm-city") wmap.city();
  });
  window.__wmRetheme = () => { if (wmap) { wmap.retheme(); legend.innerHTML = W.legendHtml(wmap.metric); } };
}

/* ---------- capture bars ---------- */

const TITLES = {
  "px-road": "A road cut in Ward 181, Zone 14", "mm-life": "One tender, from trench to award",
  "fig-split": "One afternoon, one office, one ward", "fig-timeline": "The tender's timeline",
  "px-bids": "Five sealed bids, one price", "fig-slider": "Where Corporation bids sit against the estimate",
  "px-desk": "The evaluation desk", "mm-gate": "The rejection gate", "fig-funnel": "Six bids, two rejected",
  "fig-remarks": "What the office wrote on rejected bids", "fig-grid": "Every bid on every road cut in Ward 181",
  "fig-wards": "Same-day road-cut batches, ward by ward", "fig-ward-scatter": "Every same-day road-cut batch",
  "mm-ring": "How a cover-bidding ring runs a batch", "mm-flow": "Where contested tenders go",
  "fig-years": "Identical bids by year", "fig-turns": "Two firms taking turns", "px-proxy": "One taxpayer, two bidders",
  "mm-quad": "The named firms, matched", "fig-bunch": "Estimates bunch under ₹50 lakh",
};
function bars(pixelReady) {
  if (!window.TNCapture) { setTimeout(() => bars(pixelReady), 300); return; }
  document.querySelectorAll(".bl-fig").forEach((fig) => {
    const host = fig.querySelector(".bl-canvas");
    if (!host) return;
    const id = host.id, scene = scenes[id];
    // A pixel scene's bar waits for the scene, so it can offer Record.
    if (host.classList.contains("bl-px") && !scene && !pixelReady) return;
    if (fig.querySelector(".cap-bar")) return;
    const cap = fig.querySelector("figcaption");
    const meta = () => ({
      kicker: "Anatomy of a tender scam", title: TITLES[id] || "",
      subtitle: cap ? cap.textContent.replace(/\s+/g, " ").trim() : "", source: SOURCE,
    });
    const opts = { getSources: () => [host.querySelector("canvas, svg")], meta, name: id };
    if (id === "fig-map") {
      if (!wmap) return;          // attached once the map exists
      opts.getSources = () => [wmap.canvas()];
      // The map's story is real time (tiles load as it flies), so a recording
      // plays it and takes a frame every 1/30 s.
      opts.frames = 30 * 13;
      opts.onFrame = async (i) => { if (i === 0) wmap.playStory(); await new Promise((r) => setTimeout(r, 33)); };
    } else if (scene) {
      opts.frames = Math.min(30 * 30, Math.round(scene.duration * 30));
      opts.onFrame = async (i) => { scene.pause(); scene.render(i / 30); };
      opts.after = () => { if (!REDUCED) scene.play(); };
    } else if (id === "fig-turns") {
      opts.frames = 150;
      opts.onFrame = async (i) => { host.innerHTML = turns(Math.round(D.turns.seq.length * i / 149)); };
      opts.after = () => { host.innerHTML = turns(); };
    }
    window.TNCapture.attachBar(fig, opts);
  });
}

/* ---------- wiring ---------- */

const FIGS = { split, timeline, funnel, remarks, grid: () => grid(D.grid), years, bunch, "ward-scatter": wardScatter };
function drawAll() {
  theme();
  measureWidth();
  for (const k in FIGS) {
    const host = document.getElementById("fig-" + k);
    if (host) host.innerHTML = FIGS[k]();
  }
  const sl = document.getElementById("bl-disc"), sh = document.getElementById("fig-slider");
  if (sl && sh) sh.innerHTML = sliderFig(parseFloat(sl.value));
  const th = document.getElementById("fig-turns");
  if (th) th.innerHTML = turns(REDUCED || document.querySelector('[data-fig="turns"].bl-in') ? null : 0);
  wardChips(); drawWard();
  cards();
}

function observe() {
  const figs = document.querySelectorAll(".bl-fig, .bl-steps, #bl-cards");
  if (REDUCED || !("IntersectionObserver" in window)) {
    figs.forEach((f) => f.classList.add("bl-in"));
    return;
  }
  const io = new IntersectionObserver((es) => es.forEach((e) => {
    if (!e.isIntersecting) return;
    e.target.classList.add("bl-in");
    if (e.target.getAttribute("data-fig") === "turns") playTurns();
    io.unobserve(e.target);
  // Any part on screen, not a fraction: on a phone the playbook block is ten
  // screens tall, so a 20% threshold could never be met and its cards stayed
  // invisible. The bottom margin waits until the top edge is well in view.
  }), { threshold: 0, rootMargin: "0px 0px -12% 0px" });
  figs.forEach((f) => io.observe(f));
}

if (D) {
  drawAll();
  observe();
  mermaidAll();
  pixelAll();
  mapAll();
  bars(false);
  const sl = document.getElementById("bl-disc"), out = document.getElementById("bl-disc-out");
  sl?.addEventListener("input", () => {
    const v = parseFloat(sl.value);
    if (out) out.textContent = v.toFixed(2) + "%";
    document.getElementById("fig-slider").innerHTML = sliderFig(v);
  });
  document.getElementById("bl-turns-play")?.addEventListener("click", playTurns);
  document.getElementById("bl-ward-chips")?.addEventListener("click", (e) => {
    const b = e.target.closest(".bl-chip");
    if (!b) return;
    wardIdx = +b.dataset.i; wardChips(); drawWard();
  });
  let lastW = FWV, rt = null;
  addEventListener("resize", () => {
    clearTimeout(rt);
    rt = setTimeout(() => { measureWidth(); if (Math.abs(FWV - lastW) > 30) { lastW = FWV; drawAll(); } }, 200);
  });
  const rethemed = () => { drawAll(); mermaid = null; mermaidAll(); window.__wmRetheme?.(); };
  matchMedia("(prefers-color-scheme: dark)").addEventListener?.("change", rethemed);
  new MutationObserver(rethemed).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
}
