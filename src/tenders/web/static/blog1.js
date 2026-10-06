/* /db/blog/1, "Anatomy of a tender scam".
 *
 * Every figure is drawn here from the JSON the page carries (blog_scams.py),
 * so the story follows the archive as it grows. Figures animate once, when
 * scrolled into view; with prefers-reduced-motion they are drawn in their
 * final state and nothing moves.
 *
 * Colours are literal hex resolved at render time (the same rule as /db: an
 * SVG carries no stylesheet), and every figure is redrawn on theme change.
 */
(function () {
  "use strict";
  var el = document.getElementById("blog-data");
  if (!el) return;
  var D;
  try { D = JSON.parse(el.textContent); } catch (e) { return; }

  document.documentElement.classList.add("bl-js");
  var REDUCED = matchMedia("(prefers-reduced-motion: reduce)").matches;
  var T = {};
  function isDark() {
    var t = document.documentElement.dataset.theme;
    if (t === "dark") return true;
    if (t === "light") return false;
    return matchMedia("(prefers-color-scheme: dark)").matches;
  }
  function theme() {
    var d = isDark();
    T = {
      text: d ? "#e8eaed" : "#16202e", muted: d ? "#9aa3b4" : "#566174",
      faint: d ? "#6b7382" : "#8590a1", line: d ? "#2a303b" : "#dfe4ec",
      panel: d ? "#151821" : "#ffffff", soft: d ? "#1c212c" : "#f3f5f9",
      accent: d ? "#60a5fa" : "#1d4ed8", teal: d ? "#2dd4bf" : "#0d9488",
      amber: d ? "#fbbf24" : "#b45309", rose: d ? "#fb7185" : "#be123c",
      slate: d ? "#94a3b8" : "#475569", violet: d ? "#c084fc" : "#7e22ce",
      road: d ? "#3b4150" : "#9aa3b0", soil: d ? "#7c5a3c" : "#a47148",
      fill: d ? "#5b4a3a" : "#c9a27a", pipe: d ? "#60a5fa" : "#2563eb"
    };
  }

  function esc(s) {
    return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;")
      .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }
  function inr(n, dp) {
    return "₹" + Number(n || 0).toLocaleString("en-IN",
      { minimumFractionDigits: dp || 0, maximumFractionDigits: dp || 0 });
  }
  function svg(w, h, label, body) {
    return '<svg class="bl-svg" viewBox="0 0 ' + w + " " + h + '" role="img" aria-label="' +
      esc(label) + '" xmlns="http://www.w3.org/2000/svg">' + body + "</svg>";
  }
  function t(x, y, s, o) {
    o = o || {};
    return '<text x="' + x + '" y="' + y + '" fill="' + (o.fill || T.text) + '" font-size="' +
      (o.size || 13) + '" font-family="system-ui,-apple-system,sans-serif"' +
      (o.weight ? ' font-weight="' + o.weight + '"' : "") +
      (o.anchor ? ' text-anchor="' + o.anchor + '"' : "") +
      (o.cls ? ' class="' + o.cls + '"' : "") +
      (o.d != null ? ' style="--d:' + o.d + 'ms"' : "") + ">" + esc(s) + "</text>";
  }
  // Words onto lines of at most `per` characters. Labels wrap; they are never
  // cut short (front-end rule: no silent truncation). A single word longer
  // than a line is kept whole on its own line.
  function wrapText(x, y, str, per, lh, o) {
    var words = String(str || "").split(/\s+/), lines = [""];
    words.forEach(function (w) {
      var cur = lines[lines.length - 1];
      if (cur && (cur + " " + w).length > per) lines.push(w);
      else lines[lines.length - 1] = cur ? cur + " " + w : w;
    });
    return lines.map(function (l, i) { return t(x, y + i * lh, l, o); }).join("");
  }
  // Staggered entrance: an element with class "a" and --d delay transitions in
  // when its figure gains .bl-in.
  function d(ms) { return ' style="--d:' + ms + 'ms"'; }
  // Display only, as on /db: initials and short all-caps words (GRS, JP, RT)
  // stay capitals; other all-caps words become Title case. The raw name is
  // what every link and filter uses.
  function shortName(s) {
    return String(s || "").replace(/\(INDIVIDUAL\)/i, "").replace(/^M\/S\.?\s*/i, "")
      .replace(/\s+/g, " ").trim().split(" ").map(function (w) {
        var bare = w.replace(/[^A-Za-z]/g, "");
        if (bare.length <= 3 && bare === bare.toUpperCase()) return w;
        if (bare !== bare.toUpperCase()) return w;
        return w.charAt(0) + w.slice(1).toLowerCase();
      }).join(" ");
  }

  /* ---------- 1. the road cut ---------- */
  function road() {
    var W = 720, H = 300, s = "";
    s += '<rect width="' + W + '" height="' + H + '" fill="' + T.soft + '"/>';
    // sky line and houses
    for (var i = 0; i < 6; i++) {
      var x = 20 + i * 120, h = 60 + (i % 3) * 18;
      s += '<rect x="' + x + '" y="' + (120 - h) + '" width="96" height="' + h + '" rx="3" fill="' +
        T.line + '"/>';
      s += '<rect x="' + (x + 14) + '" y="' + (132 - h) + '" width="16" height="14" fill="' +
        T.panel + '"/><rect x="' + (x + 62) + '" y="' + (132 - h) + '" width="16" height="14" fill="' +
        T.panel + '"/>';
    }
    // road surface with the cut
    s += '<rect x="0" y="130" width="' + W + '" height="34" fill="' + T.road + '"/>';
    s += '<rect x="0" y="164" width="' + W + '" height="' + (H - 164) + '" fill="' + T.soil + '" opacity=".55"/>';
    // dashes
    for (var k = 0; k < 12; k++) {
      s += '<rect x="' + (12 + k * 62) + '" y="145" width="30" height="4" fill="' + T.panel + '" opacity=".7"/>';
    }
    // trench: dug (grows down), pipe drops in, backfill rises, pothole
    s += '<rect class="a bl-dig" x="300" y="130" width="120" height="120" fill="' + T.soft + '"' + d(200) + "/>";
    s += '<rect class="a bl-fillup" x="300" y="150" width="120" height="100" fill="' + T.fill + '"' + d(2300) + "/>";
    // The pipe is drawn after the backfill so it stays visible inside it.
    s += '<circle class="a bl-drop" cx="360" cy="226" r="18" fill="' + T.soft + '" stroke="' + T.pipe +
      '" stroke-width="8"' + d(1400) + "/>";
    s += '<path class="a bl-hole" d="M318 150 Q360 176 402 150 Z" fill="' + T.soft + '" stroke="' +
      T.text + '" stroke-opacity=".25"' + d(3300) + "/>";
    s += '<ellipse class="a bl-hole" cx="360" cy="156" rx="26" ry="4" fill="' + T.accent + '" opacity=".45"' + d(3700) + "/>";
    // labels
    s += t(300, 118, "1. Metrowater cuts the road", { size: 12.5, cls: "a", d: 300, fill: T.muted });
    s += t(440, 228, "2. pipe in", { size: 12.5, cls: "a", d: 1500, fill: T.muted });
    s += t(440, 196, "3. trench backfilled", { size: 12.5, cls: "a", d: 2400, fill: T.muted });
    s += t(440, 170, "4. rain: a pothole", { size: 12.5, cls: "a", d: 3400, fill: T.rose, weight: 600 });
    s += t(20, H - 16, "Kallathumedu 1st Cross Street · Division 181 · Zone 14 · " + (D.story.pincode || ""),
           { size: 12, fill: T.panel, weight: 600 });
    return svg(W, H, "A road cut becoming a pothole", s);
  }

  /* ---------- 2. one job, split ---------- */
  function split() {
    var g = D.grid, n = g.tenders.length;
    if (!n) return "";
    // Five to a row: street names like "Thullukanathamman Koil Cross Street"
    // need the width, and they wrap rather than being cut.
    var W = 720, cols = 5, cw = 127, ch = 84, gap = 9, x0 = 20, y0 = 54;
    var rows = Math.ceil(n / cols), H = y0 + rows * (ch + gap) + 70, s = "";
    var total = 0;
    s += t(x0, 26, "One afternoon, one office, one division: " + n + " tenders",
           { size: 14, weight: 600 });
    g.tenders.forEach(function (tt, i) {
      var x = x0 + (i % cols) * (cw + gap), y = y0 + Math.floor(i / cols) * (ch + gap);
      total += tt.estimate || 0;
      var mine = tt.tender_id === D.story.tender_id;
      s += '<g class="a bl-pop"' + d(150 + i * 110) + '><a href="/tender/' + esc(tt.tender_id) + '">' +
        '<rect x="' + x + '" y="' + y + '" width="' + cw + '" height="' + ch + '" rx="8" fill="' +
        (mine ? T.accent : T.soft) + '" stroke="' + T.line + '"/>' +
        wrapText(x + 9, y + 18, tt.street, 19, 13, { size: 11, fill: mine ? T.panel : T.muted }) +
        t(x + 9, y + ch - 12, "₹" + (tt.estimate / 1e5).toFixed(2) + " L",
          { size: 13.5, weight: 650, fill: mine ? T.panel : T.text }) +
        "<title>" + esc(tt.street) + ": " + inr(tt.estimate) + "</title></a></g>";
    });
    var y = y0 + rows * (ch + gap) + 14, bw = W - 2 * x0;
    var frac = Math.min(1, total / 6e6);
    s += '<rect x="' + x0 + '" y="' + y + '" width="' + bw + '" height="16" rx="8" fill="' + T.soft + '"/>';
    s += '<rect class="a bl-grow" x="' + x0 + '" y="' + y + '" width="' + (bw * frac) +
      '" height="16" rx="8" fill="' + T.accent + '"' + d(150 + n * 110) + "/>";
    var lx = x0 + bw * (5e6 / 6e6);
    s += '<line x1="' + lx + '" y1="' + (y - 6) + '" x2="' + lx + '" y2="' + (y + 22) +
      '" stroke="' + T.rose + '" stroke-width="2"/>';
    s += t(lx, y + 38, "₹50 lakh", { size: 11.5, fill: T.rose, anchor: "middle", weight: 600 });
    s += t(x0, y + 38, "together: ₹" + (total / 1e5).toFixed(1) + " lakh",
           { size: 12.5, weight: 600, cls: "a", d: 400 + n * 110 });
    return svg(W, H, "Fourteen tenders from one division", s);
  }

  /* ---------- 3. timeline ----------
     Vertical, one event per row, with the time elapsed between rows. A
     horizontal axis put "Bids opened" and the evaluations within a few pixels
     of each other and their labels collided. */
  function gapLabel(ms) {
    var h = Math.round(ms / 36e5);
    if (h < 1) return Math.round(ms / 6e4) + " min later";
    if (h < 48) return h + " h later";
    return Math.round(h / 24) + " days later";
  }
  function timeline() {
    var ev = D.story.events || [];
    if (!ev.length) return "";
    var W = 720, rh = 40, x0 = 150, H = 20 + ev.length * rh, s = "";
    s += '<line x1="' + x0 + '" y1="20" x2="' + x0 + '" y2="' + (H - 20) + '" stroke="' + T.line + '" stroke-width="3"/>';
    ev.forEach(function (e, i) {
      var y = 24 + i * rh, bid = /^Bid in/.test(e.label), close = /closes/.test(e.label);
      var col = bid ? T.amber : close ? T.rose : T.accent;
      var day = e.at.slice(8, 10) + "/" + e.at.slice(5, 7) + " " + e.at.slice(11);
      s += '<g class="a bl-slide"' + d(150 + i * 170) + ">" +
        t(x0 - 18, y + 4, day, { size: 12, anchor: "end", fill: T.faint }) +
        '<circle cx="' + x0 + '" cy="' + y + '" r="' + (bid ? 6 : 7) + '" fill="' + col + '" stroke="' + T.panel +
        '" stroke-width="3"/>' +
        t(x0 + 18, y + 4, bid ? e.label.replace("Bid in: ", "Bid received from ") : e.label,
          { size: 13, weight: bid ? null : 600, fill: close ? T.rose : T.text });
      if (i) {
        var gap = Date.parse(e.at) - Date.parse(ev[i - 1].at);
        s += t(W - 10, y + 4, gapLabel(gap), { size: 11, anchor: "end", fill: T.faint });
      }
      s += "</g>";
    });
    return svg(W, H, "The tender's timeline", s);
  }

  /* ---------- 4. envelopes ---------- */
  function envelopes() {
    var bids = (D.story.bids || []).slice().sort(function (a, b) {
      return (a.submitted || "") < (b.submitted || "") ? -1 : 1; });
    var n = bids.length;
    if (!n) return "";
    var W = 720, cw = 128, gap = (W - 20 - n * cw) / Math.max(n - 1, 1), H = 200, s = "";
    bids.forEach(function (b, i) {
      var x = 10 + i * (cw + gap);
      s += '<g class="a bl-flip"' + d(250 + i * 380) + ">" +
        '<rect x="' + x + '" y="20" width="' + cw + '" height="150" rx="10" fill="' + T.panel +
        '" stroke="' + T.line + '"/>' +
        wrapText(x + cw / 2, 44, shortName(b.bidder), 16, 14, { size: 11.5, anchor: "middle", fill: T.muted }) +
        t(x + cw / 2, 96, inr(b.value, 2), { size: 15.5, anchor: "middle", weight: 700 }) +
        t(x + cw / 2, 120, "4.99% below", { size: 11.5, anchor: "middle", fill: T.faint }) +
        '<rect x="' + (x + cw / 2 - 20) + '" y="136" width="40" height="22" rx="11" fill="' + T.rose + '"/>' +
        t(x + cw / 2, 151, b.rank || "L1", { size: 12, anchor: "middle", weight: 700, fill: T.panel }) +
        "</g>";
    });
    s += t(W / 2, H - 6, "five firms, one price", { size: 12, anchor: "middle", fill: T.rose,
                                                    weight: 600, cls: "a", d: 250 + n * 380 });
    return svg(W, H, "Five bids, one amount", s);
  }

  /* ---------- 5. the deposit slider ---------- */
  function sliderFig(v) {
    var est = D.story.estimate || 0, h = D.hist;
    var W = 720, H = 300, x0 = 40, x1 = W - 20, yb = 200, s = "";
    var lo = 0, hi = 25;
    function X(p) { return x0 + (x1 - x0) * (p - lo) / (hi - lo); }
    var all = h.all || [], max = 1;
    var bars = [];
    all.forEach(function (c, i) {
      var p = h.lo + i * h.step;
      if (p < lo - 0.01 || p > hi + 0.01) return;
      bars.push([p, c, (h.ident || [])[i] || 0]);
      if (c > max) max = c;
    });
    var bw = (x1 - x0) / ((hi - lo) / h.step + 1);
    bars.forEach(function (b) {
      var hA = 120 * b[1] / max, hI = 120 * b[2] / max, x = X(b[0]) - bw / 2;
      s += '<rect x="' + (x + 0.5) + '" y="' + (yb - hA) + '" width="' + Math.max(1, bw - 1) + '" height="' + hA +
        '" fill="' + T.faint + '" opacity=".55"><title>' + b[0] + "% below: " + b[1].toLocaleString("en-IN") +
        " bids</title></rect>";
      if (hI) s += '<rect x="' + (x + 0.5) + '" y="' + (yb - hI) + '" width="' + Math.max(1, bw - 1) +
        '" height="' + hI + '" fill="' + T.rose + '"/>';
    });
    // tiers
    [[0, 5, "no extra deposit"], [5, 15, "extra deposit"], [15, 25, "larger extra deposit"]].forEach(function (z, i) {
      s += '<rect x="' + X(z[0]) + '" y="' + (yb + 8) + '" width="' + (X(z[1]) - X(z[0]) - 2) +
        '" height="20" rx="4" fill="' + [T.teal, T.amber, T.rose][i] + '" opacity=".85"/>' +
        t((X(z[0]) + X(z[1])) / 2, yb + 22, z[2], { size: 11, anchor: "middle", fill: T.panel, weight: 600 });
    });
    [0, 5, 10, 15, 20, 25].forEach(function (p) {
      s += t(X(p), yb + 46, p + "%", { size: 11, anchor: "middle", fill: T.faint });
    });
    var x = X(v);
    var tier = v <= 5 ? "No extra deposit" : v <= 15 ? "Extra deposit owed" : "Larger extra deposit owed";
    s += '<line x1="' + x + '" y1="40" x2="' + x + '" y2="' + (yb + 30) + '" stroke="' + T.accent + '" stroke-width="2.5"/>';
    s += t(Math.min(Math.max(x, 110), W - 110), 30, "you bid " + inr(est * (1 - v / 100), 2) + " · " + tier,
           { size: 13, anchor: "middle", weight: 650, fill: T.accent });
    s += t(x0, H - 10, "grey: every priced Corporation bid since 2019 · red: bids identical to another firm's",
           { size: 11, fill: T.faint });
    return svg(W, H, "Deposit thresholds and where bids sit", s);
  }

  /* ---------- 6. evaluation funnel ---------- */
  function funnel() {
    var a = D.amma || {}, bids = (a.bids || []).slice().sort(function (x, y) {
      return (x.value_num || 0) - (y.value_num || 0); });
    if (!bids.length) return "";
    var W = 720, rh = 42, H = 40 + bids.length * rh + 60, s = "";
    var cheapest = bids[0].value_num;
    bids.forEach(function (b, i) {
      var y = 30 + i * rh, rej = /^Rejected/.test(b.status || "");
      var pct = b.pct != null ? String(b.pct).replace(/^-/, "−") + "%" : "";
      s += '<g class="a ' + (rej ? "bl-reject" : "bl-pop") + '"' + d(300 + i * 260) + ">" +
        '<rect x="20" y="' + y + '" width="' + (W - 40) + '" height="' + (rh - 8) + '" rx="8" fill="' +
        (rej ? T.soft : T.panel) + '" stroke="' + (b.same > 1 ? T.rose : T.line) + '"/>' +
        t(36, y + 22, shortName(b.bidder), { size: 13, weight: 600, fill: rej ? T.faint : T.text }) +
        t(290, y + 22, pct, { size: 13, fill: T.muted }) +
        t(370, y + 22, inr(b.value_num, 2), { size: 13, weight: 650, fill: rej ? T.faint : T.text }) +
        t(W - 36, y + 22, rej ? "Rejected: " + (b.remarks || "") : (b.rank || "") + " · " + (b.remarks || ""),
          { size: 12, anchor: "end", fill: rej ? T.rose : T.teal, weight: 600 }) + "</g>";
      if (rej) s += '<line class="a bl-strike" x1="30" y1="' + (y + 17) + '" x2="' + (W - 30) + '" y2="' +
        (y + 17) + '" stroke="' + T.rose + '" stroke-width="2"' + d(1900 + i * 200) + "/>";
    });
    var won = bids.filter(function (b) { return /^Accepted/.test(b.status || ""); });
    if (won.length) {
      s += t(20, H - 18, won.length + " firms tied at " + inr(won[0].value_num, 2) + ", " +
             inr(won[0].value_num - cheapest, 2) + " above the cheapest bid received",
             { size: 13, weight: 650, fill: T.rose, cls: "a", d: 2600 });
    }
    return svg(W, H, "Six bids, two rejected", s);
  }

  /* ---------- 7. remarks ---------- */
  function remarks() {
    var L = D.lowrej, cls = (L.classes || []).filter(function (k) {
      return L.remarks_case[k] || L.remarks_all[k]; });
    var na = 0, nc = 0;
    cls.forEach(function (k) { na += L.remarks_all[k] || 0; nc += L.remarks_case[k] || 0; });
    if (!nc) return "";
    var W = 720, rh = 54, H = 20 + cls.length * rh + 30, x0 = 200, w = W - x0 - 80, s = "";
    cls.forEach(function (k, i) {
      var y = 14 + i * rh, pc = 100 * (L.remarks_case[k] || 0) / nc, pa = 100 * (L.remarks_all[k] || 0) / na;
      if (!(L.remarks_case[k] || L.remarks_all[k])) return;
      s += t(x0 - 12, y + 24, k, { size: 13, anchor: "end" });
      s += '<rect class="a bl-grow" x="' + x0 + '" y="' + y + '" width="' + Math.max(2, w * pc / 100) +
        '" height="18" rx="3" fill="' + T.rose + '"' + d(200 + i * 150) + "/>" +
        t(x0 + w * pc / 100 + 8, y + 14, pc.toFixed(1) + "%", { size: 12, weight: 650 });
      s += '<rect class="a bl-grow" x="' + x0 + '" y="' + (y + 22) + '" width="' + Math.max(2, w * pa / 100) +
        '" height="18" rx="3" fill="' + T.slate + '"' + d(300 + i * 150) + "/>" +
        t(x0 + w * pa / 100 + 8, y + 36, pa.toFixed(1) + "%", { size: 12, fill: T.muted });
    });
    s += t(x0, H - 6, "red: rejected while cheapest (" + nc + ") · grey: every rejected priced bid (" +
           na.toLocaleString("en-IN") + ")", { size: 11, fill: T.faint });
    return svg(W, H, "What the office wrote on rejected bids", s);
  }

  /* ---------- 8. the Division 181 grid ---------- */
  function grid() {
    var g = D.grid, firms = g.firms.slice(0, 10), rows = g.tenders;
    if (!rows.length) return "";
    // Right padding for the last rotated column header, which ran off the
    // edge of the chart.
    var lw = 220, cw = 74, rh = 38, top = 170, W = lw + firms.length * cw + 130, H = top + rows.length * rh + 50, s = "";
    firms.forEach(function (f, j) {
      var x = lw + j * cw + cw / 2;
      s += '<text x="' + x + '" y="' + (top - 10) + '" fill="' + T.muted + '" font-size="11" ' +
        'font-family="system-ui,-apple-system,sans-serif" transform="rotate(-38 ' + x + " " + (top - 10) + ')">' +
        esc(shortName(f)) + "</text>";
    });
    rows.forEach(function (r, i) {
      var y = top + i * rh;
      var mine = r.tender_id === D.story.tender_id;
      s += '<a href="/tender/' + esc(r.tender_id) + '">' + wrapText(lw - 10, y + (r.street.length > 30 ? 15 : 22),
        r.street, 30, 13, { size: 11.5, anchor: "end", weight: mine ? 700 : null,
                           fill: mine ? T.accent : T.text }) + "</a>";
      var best = Math.max.apply(null, r.bids.map(function (b) { return b.pct == null ? -99 : b.pct; }));
      firms.forEach(function (f, j) {
        var b = r.bids.filter(function (x) { return x.bidder === f; })[0];
        var x = lw + j * cw;
        if (!b) {
          s += '<rect x="' + (x + 3) + '" y="' + (y + 3) + '" width="' + (cw - 6) + '" height="' + (rh - 6) +
            '" rx="4" fill="none" stroke="' + T.line + '" stroke-dasharray="2 3"/>';
          return;
        }
        var p = b.pct, col = Math.abs(p - 4.99) <= 0.02 ? T.slate :
          (Math.abs(p - 14.99) <= 0.02 || Math.abs(p - 15) <= 0.02) ? T.amber : T.teal;
        var win = Math.abs(p - best) < 0.005;
        s += '<g class="a bl-pop"' + d(200 + i * 120 + j * 40) + '><rect x="' + (x + 3) + '" y="' + (y + 3) +
          '" width="' + (cw - 6) + '" height="' + (rh - 6) + '" rx="4" fill="' + col + '"' +
          (win ? ' stroke="' + T.text + '" stroke-width="2"' : "") + "/>" +
          t(x + cw / 2, y + rh / 2 + 4, p.toFixed(2) + "%", { size: 11, anchor: "middle", fill: T.panel, weight: 650 }) +
          "<title>" + esc(f) + ", " + esc(r.street) + ": " + p.toFixed(2) + "% below" +
          (win ? " (lowest)" : "") + "</title></g>";
      });
    });
    var ly = top + rows.length * rh + 26, lx = 10;
    [[T.slate, "exactly 4.99% below"], [T.amber, "14.99% or 15% below"], [T.teal, "any other price"]]
      .forEach(function (k) {
        s += '<rect x="' + lx + '" y="' + (ly - 11) + '" width="14" height="14" rx="3" fill="' + k[0] + '"/>' +
          t(lx + 20, ly, k[1], { size: 12, fill: T.muted });
        lx += 200;
      });
    s += '<rect x="' + lx + '" y="' + (ly - 11) + '" width="14" height="14" rx="3" fill="none" stroke="' +
      T.text + '" stroke-width="2"/>' + t(lx + 20, ly, "lowest bid on the street", { size: 12, fill: T.muted });
    return svg(W, H, "Every bid on every Division 181 road cut", s);
  }

  /* ---------- 9. identical bids by year ---------- */
  function years() {
    var by = D.ident_by_year, ys = Object.keys(by).sort();
    var W = 720, H = 280, x0 = 50, yb = 220, s = "", max = 0;
    ys.forEach(function (y) {
      var v = by[y];
      max = Math.max(max, v[1] ? 100 * v[0] / v[1] : 0, v[3] ? 100 * v[2] / v[3] : 0);
    });
    max = Math.ceil(max / 5) * 5 || 5;
    for (var k = 0; k <= max; k += 5) {
      var yy = yb - 180 * k / max;
      s += '<line x1="' + x0 + '" y1="' + yy + '" x2="' + (W - 10) + '" y2="' + yy + '" stroke="' + T.line + '"/>' +
        t(x0 - 8, yy + 4, k + "%", { size: 11, anchor: "end", fill: T.faint });
    }
    var band = (W - x0 - 10) / ys.length, bw = Math.min(26, band * 0.3);
    ys.forEach(function (y, i) {
      var v = by[y], cx = x0 + band * i + band / 2;
      [[v[1] ? 100 * v[0] / v[1] : 0, T.rose], [v[3] ? 100 * v[2] / v[3] : 0, T.slate]].forEach(function (p, j) {
        var h = 180 * p[0] / max, x = cx - bw - 2 + j * (bw + 4);
        s += '<rect class="a bl-rise" x="' + x + '" y="' + (yb - h) + '" width="' + bw + '" height="' + h +
          '" rx="2" fill="' + p[1] + '"' + d(150 + i * 120 + j * 60) + "/>";
        if (!j) s += t(x + bw / 2, yb - h - 6, p[0].toFixed(1) + "%", { size: 10.5, anchor: "middle", weight: 650,
                                                                         cls: "a", d: 400 + i * 120 });
      });
      s += t(cx, yb + 18, y, { size: 12, anchor: "middle", fill: T.muted });
    });
    s += '<rect x="' + x0 + '" y="' + (H - 22) + '" width="12" height="12" rx="2" fill="' + T.rose + '"/>' +
      t(x0 + 18, H - 12, "Corporation of Chennai", { size: 12, fill: T.muted }) +
      '<rect x="' + (x0 + 210) + '" y="' + (H - 22) + '" width="12" height="12" rx="2" fill="' + T.slate + '"/>' +
      t(x0 + 228, H - 12, "the other large departments", { size: 12, fill: T.muted });
    return svg(W, H, "Identical bids by year", s);
  }

  /* ---------- 10. taking turns ---------- */
  var turnTimer = null;
  function turns(upto) {
    var tr = D.turns, seq = tr.seq || [];
    if (!seq.length) return "";
    var n = upto == null ? seq.length : upto;
    var cols = 30, sz = 18, gap = 4, x0 = 10, y0 = 60;
    var rows = Math.ceil(seq.length / cols), W = x0 * 2 + cols * (sz + gap), H = y0 + rows * (sz + gap) + 30, s = "";
    var ca = 0, cb = 0, co = 0;
    for (var i = 0; i < n; i++) {
      var w = seq[i][1];
      if (w === "a") ca++; else if (w === "b") cb++; else co++;
      var x = x0 + (i % cols) * (sz + gap), y = y0 + Math.floor(i / cols) * (sz + gap);
      s += '<rect x="' + x + '" y="' + y + '" width="' + sz + '" height="' + sz + '" rx="3" fill="' +
        (w === "a" ? T.accent : w === "b" ? T.teal : T.line) + '"><title>' + esc(seq[i][0]) + ": " +
        (w === "a" ? shortName(tr.a) : w === "b" ? shortName(tr.b) : "another firm or a tie") +
        " lowest" + (seq[i][2] === 2 ? ", no other bidder" : "") + "</title></rect>";
    }
    s += '<rect x="' + x0 + '" y="12" width="14" height="14" rx="3" fill="' + T.accent + '"/>' +
      t(x0 + 20, 24, shortName(tr.a) + " lowest: " + ca, { size: 13, weight: 650 }) +
      '<rect x="' + (x0 + 300) + '" y="12" width="14" height="14" rx="3" fill="' + T.teal + '"/>' +
      t(x0 + 320, 24, shortName(tr.b) + " lowest: " + cb, { size: 13, weight: 650 }) +
      t(x0, 46, "meeting " + n + " of " + seq.length + (co ? " · another firm lowest or a tie: " + co : ""),
        { size: 11.5, fill: T.faint });
    return svg(W, H, "Two firms taking turns", s);
  }
  function playTurns() {
    var host = document.getElementById("fig-turns");
    if (!host) return;
    clearInterval(turnTimer);
    var n = 0, total = D.turns.seq.length;
    if (REDUCED) { host.innerHTML = turns(); return; }
    turnTimer = setInterval(function () {
      n = Math.min(total, n + Math.max(1, Math.round(total / 120)));
      host.innerHTML = turns(n);
      if (n >= total) clearInterval(turnTimer);
    }, 40);
  }

  /* ---------- 11. one taxpayer ---------- */
  function proxy() {
    var so = (D.same_owner || [])[0];
    if (!so) return "";
    var W = 720, H = 250, s = "";
    function card(x, name, delay) {
      return '<g class="a bl-slide"' + d(delay) + '><rect x="' + x + '" y="30" width="230" height="110" rx="12" fill="' +
        T.panel + '" stroke="' + T.line + '"/>' + t(x + 20, 64, "Bidder", { size: 11, fill: T.faint }) +
        t(x + 20, 92, name, { size: 18, weight: 700 }) +
        t(x + 20, 122, "“independent” competitor", { size: 11.5, fill: T.muted }) + "</g>";
    }
    s += card(20, so.a, 200) + card(W - 250, so.b, 500);
    s += '<path class="a bl-draw" d="M135 140 C 135 200, 300 200, 360 210" fill="none" stroke="' + T.rose +
      '" stroke-width="2.5"' + d(1100) + "/>";
    s += '<path class="a bl-draw" d="M' + (W - 135) + ' 140 C ' + (W - 135) + ' 200, 420 200, 360 210" fill="none" stroke="' +
      T.rose + '" stroke-width="2.5"' + d(1100) + "/>";
    s += '<g class="a bl-pop"' + d(1700) + '><rect x="230" y="196" width="260" height="40" rx="20" fill="' + T.rose + '"/>' +
      t(360, 222, "GSTIN " + so.gstin_a, { size: 15, anchor: "middle", weight: 700, fill: T.panel }) + "</g>";
    return svg(W, H, "Two bidders, one GST registration", s);
  }

  /* ---------- 12. estimate bunching ---------- */
  function bunch() {
    var b = D.bunch["50 lakh"], bins = b.bins;
    var W = 720, H = 270, x0 = 50, yb = 210, s = "";
    var max = Math.max.apply(null, bins), bw = (W - x0 - 10) / bins.length;
    max = Math.ceil(max / 100) * 100;
    for (var k = 0; k <= max; k += max / 4) {
      var yy = yb - 170 * k / max;
      s += '<line x1="' + x0 + '" y1="' + yy + '" x2="' + (W - 10) + '" y2="' + yy + '" stroke="' + T.line + '"/>' +
        t(x0 - 8, yy + 4, Math.round(k), { size: 11, anchor: "end", fill: T.faint });
    }
    bins.forEach(function (c, i) {
      var lo = (b.lo + i * b.step) / 1e5, h = 170 * c / max, x = x0 + i * bw;
      var under = lo + b.step / 1e5 <= 50;
      s += '<rect class="a bl-rise" x="' + (x + 2) + '" y="' + (yb - h) + '" width="' + (bw - 4) + '" height="' + h +
        '" rx="2" fill="' + (under ? T.accent : T.slate) + '"' + d(100 + i * 70) + '><title>₹' + lo +
        "–" + (lo + b.step / 1e5) + " lakh: " + c + " tenders</title></rect>";
      if (i % 2 === 0) s += t(x + bw / 2, yb + 18, lo + "L", { size: 10.5, anchor: "middle", fill: T.faint });
    });
    var lx = x0 + ((50e5 - b.lo) / b.step) * bw;
    s += '<line x1="' + lx + '" y1="30" x2="' + lx + '" y2="' + yb + '" stroke="' + T.rose + '" stroke-width="2" stroke-dasharray="5 4"/>' +
      t(lx + 6, 40, "₹50 lakh", { size: 12, fill: T.rose, weight: 650 });
    s += t(x0, H - 10, "Corporation tender estimates since 2022, ₹30–70 lakh, in ₹2.5 lakh steps",
           { size: 11, fill: T.faint });
    return svg(W, H, "Estimates bunch under 50 lakh", s);
  }

  /* ---------- the playbook cards ---------- */
  var STATUS = { measured: "Shown in the records", partial: "Partly visible",
                 invisible: "Not visible on the portal", not_found: "Tested, not found" };
  function cards() {
    var host = document.getElementById("bl-cards");
    if (!host) return;
    host.innerHTML = D.patterns.map(function (p, i) {
      var m = p.metric && D.metrics[p.metric];
      // The status colours the badge only; on the card it turned every line
      // of text red, amber or green.
      return '<article class="bl-card a bl-pop" data-status="' + p.status + '"' + d(i * 60) + ">" +
        '<header><span class="bl-st bl-st-' + p.status + '">' + STATUS[p.status] + "</span>" +
        "<h3>" + esc(p.name) + "</h3><p>" + esc(p.tagline) + "</p></header>" +
        (m ? '<div class="bl-card-fig"><b>' + esc(m.value) + "</b><span>" + esc(m.label) +
             "</span><small>" + esc(m.base) + "</small></div>" : "") +
        '<ol class="bl-card-steps">' + p.steps.map(function (s) { return "<li>" + esc(s) + "</li>"; }).join("") + "</ol>" +
        '<p class="bl-card-signal"><b>What the records show:</b> ' + esc(p.signal) + "</p>" +
        ((p.example || p.where) ? '<p class="bl-card-links">' +
          (p.example ? '<a class="bl-mono" href="/tender/' + esc(p.example) + '">' + esc(p.example) + "</a>" : "") +
          (p.where ? ' <a href="/db' + esc(p.where) + '">See it on /db</a>' : "") + "</p>" : "") +
        "</article>";
    }).join("");
  }

  /* ---------- wiring ---------- */
  var FIGS = { road: road, split: split, timeline: timeline, envelopes: envelopes, funnel: funnel,
               remarks: remarks, grid: grid, years: years, proxy: proxy, bunch: bunch };

  function drawAll() {
    theme();
    Object.keys(FIGS).forEach(function (k) {
      var host = document.getElementById("fig-" + k);
      if (host) host.innerHTML = FIGS[k]();
    });
    var sl = document.getElementById("bl-disc");
    var sh = document.getElementById("fig-slider");
    if (sl && sh) sh.innerHTML = sliderFig(parseFloat(sl.value));
    var th = document.getElementById("fig-turns");
    if (th) th.innerHTML = turns(REDUCED ? null : 0);
    cards();
  }

  function observe() {
    var figs = document.querySelectorAll(".bl-fig, .bl-steps, #bl-cards");
    if (REDUCED || !("IntersectionObserver" in window)) {
      figs.forEach(function (f) { f.classList.add("bl-in"); });
      document.querySelectorAll(".bl-steps, #bl-cards").forEach(function (f) { f.classList.add("bl-in"); });
      if (!REDUCED) playTurns();
      return;
    }
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (e) {
        if (!e.isIntersecting) return;
        e.target.classList.add("bl-in");
        if (e.target.getAttribute("data-fig") === "turns") playTurns();
        io.unobserve(e.target);
      });
    }, { threshold: 0.25 });
    figs.forEach(function (f) { io.observe(f); });
  }

  drawAll();
  observe();
  var sl = document.getElementById("bl-disc"), out = document.getElementById("bl-disc-out");
  if (sl) sl.addEventListener("input", function () {
    var v = parseFloat(sl.value);
    if (out) out.textContent = v.toFixed(2) + "%";
    document.getElementById("fig-slider").innerHTML = sliderFig(v);
  });
  var pb = document.getElementById("bl-turns-play");
  if (pb) pb.addEventListener("click", playTurns);
  var mq = matchMedia("(prefers-color-scheme: dark)");
  if (mq.addEventListener) mq.addEventListener("change", function () { drawAll(); });
  new MutationObserver(function () { drawAll(); playTurnsIfDone(); })
    .observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  function playTurnsIfDone() {
    var th = document.getElementById("fig-turns");
    if (th && document.querySelector('[data-fig="turns"].bl-in')) th.innerHTML = turns();
  }
})();
