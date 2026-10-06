/* Department / bidder / tender-shape analysis for /db.
 *
 * Every section on this page is rendered here from one JSON payload and
 * filtered by the department and year controls at the top. That is the point:
 * an earlier build left half the page server-rendered and global, so changing
 * a control moved some tables and not others, which reads as a broken page
 * rather than a deliberate scope.
 *
 * The payload is ~590 KB and the queries behind it take about a minute against
 * 725k tenders and 1.24M bid rows, so it is built once per cache period and
 * filtered in the browser. A round trip per click is not affordable.
 *
 * Colours resolve to literal hex at render time rather than staying as CSS
 * variables, because an SVG serialised for the download button carries no
 * stylesheet with it — var(--text) in an exported PNG renders as black on
 * black. Re-rendering on theme change keeps the live page correct.
 */
(function () {
  "use strict";

  var el = document.getElementById("orgdb-data");
  if (!el) return;
  var DATA;
  try { DATA = JSON.parse(el.textContent); } catch (e) { return; }

  var SOURCE = "Source: tenders.reclaimchennai.city, mirror of tntenders.gov.in";
  var CREDIT = "Reclaim Chennai";

  /* ---------- theme ---------- */

  function isDark() {
    var t = document.documentElement.dataset.theme;
    if (t === "dark") return true;
    if (t === "light") return false;
    return matchMedia("(prefers-color-scheme: dark)").matches;
  }
  var T = {};
  function readTheme() {
    var dark = isDark();
    T = {
      text: dark ? "#e8eaed" : "#16202e",
      muted: dark ? "#9aa3b4" : "#566174",
      faint: dark ? "#6b7382" : "#8590a1",
      lineSoft: dark ? "#21262f" : "#e6eaf0",
      panel: dark ? "#151821" : "#ffffff",
      // Series step in lightness as well as hue, and every series is also named
      // in a legend, so identity never rests on colour alone.
      series: dark
        ? ["#60a5fa", "#2dd4bf", "#fbbf24", "#c084fc", "#fb7185", "#94a3b8"]
        : ["#1d4ed8", "#0d9488", "#b45309", "#7e22ce", "#be123c", "#475569"]
    };
  }
  function series(i) { return T.series[i % T.series.length]; }

  /* ---------- helpers ---------- */

  // mode: "cal" for the calendar year, "fy" for the Indian financial year
  // (April to March). Both are offered because the bodies themselves quote
  // financial years — the Corporation's own figure of 14,543 tenders was for
  // "the last financial year", and read as a calendar year it looked like
  // 3,000 tenders were missing when they were simply in a different bucket.
  var state = {
    mode: "cal",
    year: "all",
    org: (function () {
      for (var i = 0; i < DATA.orgs.length; i++) {
        if (DATA.orgs[i] === "Corporation of Chennai") return DATA.orgs[i];
      }
      return DATA.orgs[0] || "";
    })()
  };

  function fmt(n) { return (n || 0).toLocaleString("en-IN"); }
  function esc(s) {
    return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;")
      .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  var ORG_FULL = {
    "MAWS": "Municipal Administration and Water Supply (MAWS)",
    "TNEB Limited": "Tamil Nadu Electricity Board (TNEB) Limited",
    "PWD": "Public Works Department (PWD)",
    "TWAD": "Tamil Nadu Water Supply and Drainage Board (TWAD)",
    "Corporation of Chennai": "Corporation of Chennai (CoC)",
    "Rural Development and Panchayat Raj Department":
      "Rural Development and Panchayat Raj Department (RDPR)",
    "Directorate of Town Panchayats": "Directorate of Town Panchayats (DTP)",
    "Directorate Of Municipal Administration":
      "Directorate of Municipal Administration (DMA)",
    "Directorate of Technical Education": "Directorate of Technical Education (DoTE)",
    "Tamilnadu Newsprint and Papers Limited":
      "Tamil Nadu Newsprint and Papers Limited (TNPL)",
    "Highways": "Highways Department"
  };
  function orgName(s) { return ORG_FULL[s] || s; }
  function unitName(s) {
    return String(s || "").replace(/\s*,\s*CoC\s*$/i, "").replace(/\s+/g, " ").trim();
  }

  /* ---------- firm names: display only ----------
   * The portal's bidder field is free text: "KSKENGINEERS", "solanki
   * electricals", "ASIAN TRADING COMPANY,", "P.RADHA KRISHNAN(INDIVIDUAL)".
   * Cleaned for reading; the stored value is never touched and every name links
   * with the RAW string, so a row always traces back to what the portal
   * published. Firms differing only by punctuation stay distinct — merging them
   * would be a claim about identity this has no business making.
   */
  var FIRM_WORDS = ["ENGINEERS", "ENGINEERING", "ENTERPRISES", "ENTERPRISE",
    "CONSTRUCTIONS", "CONSTRUCTION", "CONTRACTORS", "CONTRACTOR", "ASSOCIATES",
    "INDUSTRIES", "CORPORATION", "ELECTRICALS", "ELECTRICAL", "AGENCIES",
    "TRADERS", "TRADING", "COMPANY", "BUILDERS", "SERVICES", "SYSTEMS",
    "PRODUCTS", "SUPPLIERS", "STORES", "WORKS", "INFRA", "AGENCY"];

  function splitGlued(word) {
    var up = word.toUpperCase();
    for (var i = 0; i < FIRM_WORDS.length; i++) {
      var w = FIRM_WORDS[i];
      if (up.length > w.length + 1 && up.slice(-w.length) === w) {
        return [word.slice(0, word.length - w.length), word.slice(-w.length)];
      }
    }
    return [word];
  }
  function capWord(w) {
    if (!w) return w;
    var bare = w.replace(/[^A-Za-z]/g, "");
    if (bare.length <= 3 && bare === bare.toUpperCase()) return w.toUpperCase();
    if (bare.length <= 5 && bare === bare.toUpperCase() && !/[AEIOU]/.test(bare)) {
      return w.toUpperCase();
    }
    return w.toLowerCase().replace(/[a-z]/, function (c) { return c.toUpperCase(); });
  }
  function firmName(raw) {
    var t = String(raw || "").trim();
    if (!t) return "";
    // Named exceptions first (firmnames.js, shared with every page).
    var A = window.TNFirm && window.TNFirm.aliases;
    if (A && Object.prototype.hasOwnProperty.call(A, t)) return A[t];
    // "(INDIVIDUAL)" is the portal's bidder category, not part of a name.
    t = t.replace(/\s*\((?:INDIVIDUAL|PROPRIETOR|PROPRIETORSHIP)\)\s*$/i, "");
    t = t.replace(/[,;.\s]+$/, "").replace(/\s+/g, " ");
    t = t.replace(/\(\s*/g, " (").replace(/\s*\)/g, ")");
    t = t.replace(/\.(?=[A-Za-z])/g, ". ");
    var parts = [];
    t.split(" ").forEach(function (w) {
      splitGlued(w).forEach(function (p) { if (p) parts.push(p); });
    });
    return parts.map(capWord).join(" ").replace(/\( /g, "(").trim();
  }

  /* ---------- links into the tender browser ---------- */

  function browseUrl(params) {
    var q = [];
    Object.keys(params).forEach(function (k) {
      if (params[k]) q.push(encodeURIComponent(k) + "=" + encodeURIComponent(params[k]));
    });
    return "/browse?" + q.join("&");
  }
  function yearParams() {
    if (state.year === "all") return {};
    return { date_from: state.year + "-01-01", date_to: state.year + "-12-31" };
  }
  function merge(a, b) {
    var o = {}, k;
    for (k in a) if (Object.prototype.hasOwnProperty.call(a, k)) o[k] = a[k];
    for (k in b) if (Object.prototype.hasOwnProperty.call(b, k)) o[k] = b[k];
    return o;
  }
  function firmLink(raw, extra) {
    var p = merge(merge({ bidder: raw }, yearParams()), extra || {});
    return '<a class="oc-link" href="' + esc(browseUrl(p)) +
      '" title="As published: ' + esc(raw) + '">' + esc(firmName(raw)) + "</a>";
  }
  function numLink(n, params, title) {
    if (!n) return '<span class="oc-zero">0</span>';
    return '<a class="oc-link oc-num" href="' + esc(browseUrl(params)) + '" title="' +
      esc(title || "Open in the tender browser") + '">' + fmt(n) + "</a>";
  }

  /* ---------- svg + image export ---------- */

  var charts = {};
  var hidden = {};   // chart id -> {series index: true} hidden by a legend click

  // items: [{label, color}]. Structured rather than pre-built HTML because the
  // export has to redraw the legend on the canvas — the on-page legend is HTML
  // beside the SVG, so serialising the SVG alone dropped it from every saved
  // image, leaving four unlabelled colours.
  function chartShell(id, title, items, svg, legendBelow) {
    charts[id] = { title: title, items: items };
    // Legend items are buttons: clicking one hides or shows that series.
    var off = hidden[id] || {};
    var legend = (items || []).map(function (it, i) {
      return '<button type="button" class="oc-leg' + (off[i] ? " is-off" : "") + '" data-chart="' +
        esc(id) + '" data-i="' + i + '" aria-pressed="' + (off[i] ? "false" : "true") +
        '"><i class="oc-sw" style="background:' + it.color + '"></i>' + esc(it.label) + "</button>";
    }).join("");
    var legendHtml = legend ? '<div class="oc-legend">' + legend + "</div>" : "";
    return (legendBelow ? "" : legendHtml) +
      // Snapshot and Record live on the card (attachBars), not here: a chart is
      // redrawn on every filter change and a button inside it would vanish
      // in the middle of a recording.
      '<div class="oc-chartwrap" data-chart="' + esc(id) + '">' +
      '<div class="oc-scroll">' + svg + "</div></div>" +
      (legendBelow ? legendHtml : "");
  }

  function svgOpen(w, h, label) {
    return '<svg viewBox="0 0 ' + w + " " + h + '" role="img" class="oc-svg" ' +
      'xmlns="http://www.w3.org/2000/svg" aria-label="' + esc(label) + '">' +
      '<rect width="' + w + '" height="' + h + '" fill="' + T.panel + '"/>';
  }
  function txt(x, y, s, fill, size, weight, anchor) {
    return '<text x="' + x + '" y="' + y + '" fill="' + fill + '" font-size="' + size +
      '" font-family="system-ui, -apple-system, sans-serif"' +
      (weight ? ' font-weight="' + weight + '"' : "") +
      (anchor ? ' text-anchor="' + anchor + '"' : "") + ">" + esc(s) + "</text>";
  }
  // Ticks land on round numbers, not on fractions of the maximum. Dividing the
  // max by four gave axes reading 4,994 / 9,988 / 14,981 / 19,975, which are
  // precise about nothing and hard to read a bar against.
  function niceStep(rough) {
    var pow = Math.pow(10, Math.floor(Math.log(rough) / Math.LN10));
    var n = rough / pow;
    return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 2.5 ? 2.5 : n <= 5 ? 5 : 10) * pow;
  }
  function niceMax(max, ticks) {
    if (!(max > 0)) return { max: 1, step: 1 };
    var step = niceStep(max / ticks);
    return { max: Math.ceil(max / step) * step, step: step };
  }
  function axisY(x0, x1, yTop, yBase, max, ticks) {
    var out = "";
    for (var i = 0; i <= ticks; i++) {
      var v = Math.round(max * i / ticks);
      var y = yBase - (yBase - yTop) * (i / ticks);
      out += '<line x1="' + x0 + '" y1="' + y + '" x2="' + x1 + '" y2="' + y +
        '" stroke="' + T.lineSoft + '" stroke-width="1"/>' +
        txt(x0 - 8, y + 4, fmt(v), T.faint, 11, null, "end");
    }
    return out;
  }
  function swatch(i, label) { return { label: label, color: series(i) }; }
  function empty() {
    return '<p class="db-sub">Nothing recorded for this department and year.</p>';
  }
  // A row carries its calendar year plus which half of it the row falls in:
  // "J" for January-March, "A" for April-December. Calendar year is the row's
  // own year; financial year is the same year for an "A" row and the previous
  // year for a "J" row.
  function inPeriod(r) {
    if (state.year === "all") return true;
    if (state.mode === "cal") return r.year === state.year;
    if (r.p === "A") return r.year === state.year;
    return String(parseInt(r.year, 10) - 1) === state.year;
  }
  function periods() {
    // Financial years are labelled by their opening year, so the list is the
    // calendar years minus the last one, which has no complete FY yet.
    var ys = DATA.years.slice().sort();
    if (state.mode === "cal") return ys;
    return ys.slice(0, ys.length - 1);
  }
  function periodOf(r) {
    if (state.mode === "cal") return r.year;
    return r.p === "A" ? r.year : String(parseInt(r.year, 10) - 1);
  }
  function periodLabel(y) {
    if (y === "all") return state.mode === "cal" ? "all years" : "all financial years";
    if (state.mode === "cal") return y;
    var n = parseInt(y, 10) + 1;
    return "FY " + y + "\u2013" + String(n).slice(2);
  }
  function forOrgYear(list) {
    return list.filter(function (r) {
      return r.org === state.org && inPeriod(r);
    });
  }

  /* ---------- 1. tenders by office ---------- */

  function drawUnits() {
    var host = document.getElementById("oc-units");
    if (!host) return;
    var years = state.year === "all" ? periods() : [state.year];
    var rows = DATA.units.filter(function (u) {
      return u.org === state.org && inPeriod(u) &&
        (state.year !== "all" || years.indexOf(periodOf(u)) >= 0);
    });
    if (!rows.length) { host.innerHTML = empty(); return; }

    var totals = {};
    DATA.units.forEach(function (r) {
      if (r.org === state.org) totals[r.unit] = (totals[r.unit] || 0) + r.n;
    });
    var units = Object.keys(totals).sort(function (a, b) { return totals[b] - totals[a]; });
    var named = units.slice(0, 5), useOther = units.length > 5;
    var idx = {};
    named.forEach(function (u, i) { idx[u] = i; });

    var byYear = {};
    years.forEach(function (y) { byYear[y] = {}; });
    rows.forEach(function (r) {
      var k = idx[r.unit] === undefined ? "__other" : r.unit;
      var pk = periodOf(r);
      if (!byYear[pk]) return;
      byYear[pk][k] = (byYear[pk][k] || 0) + r.n;
    });
    var max = 0;
    years.forEach(function (y) {
      var t = 0;
      Object.keys(byYear[y]).forEach(function (k) { t += byYear[y][k]; });
      if (t > max) max = t;
    });
    if (!max) { host.innerHTML = empty(); return; }
    max = niceMax(max, 4).max;

    var W = 720, H = 300, x0 = 62, yTop = 24, yBase = 240;
    var band = (W - x0 - 16) / years.length, bw = Math.min(56, band * 0.55);
    var s = svgOpen(W, H, "Tenders published per year by office");
    s += axisY(x0, W - 8, yTop, yBase, max, 4);
    var keys = named.concat(useOther ? ["__other"] : []);
    years.forEach(function (y, i) {
      var cx = x0 + band * i + band / 2, acc = 0, total = 0;
      keys.forEach(function (k, ki) {
        var v = byYear[y][k] || 0;
        if (!v) return;
        var h = (yBase - yTop) * v / max, yy = yBase - acc - h;
        acc += h; total += v;
        s += '<rect x="' + (cx - bw / 2) + '" y="' + yy + '" width="' + bw +
          '" height="' + Math.max(1, h - 2) + '" fill="' + series(ki) + '" data-s="' + ki +
          '" data-year="' + y + '"><title>' +
          esc(unitName(k === "__other" ? "Other offices" : k)) + ": " + fmt(v) +
          " in " + y + "</title></rect>";
      });
      s += txt(cx, yBase - acc - 8, fmt(total), T.text, 11, 600, "middle");
      s += txt(cx, yBase + 20, periodLabel(y), T.muted,
               state.mode === "fy" ? 10 : 12, null, "middle");
    });
    s += "</svg>";
    var leg = named.map(function (u, i) { return swatch(i, unitName(u)); });
    if (useOther) leg.push(swatch(5, "Other offices"));
    host.innerHTML = chartShell("units", "Tenders published each year, by office", leg, s);
  }

  /* ---------- 2. published / bid-covered / award recovered ---------- */

  function drawProfile() {
    var host = document.getElementById("oc-profile");
    if (!host) return;
    var years = state.year === "all" ? periods() : [state.year];
    var by = {};
    DATA.profile.forEach(function (r) {
      if (r.org !== state.org) return;
      var k = periodOf(r);
      if (years.indexOf(k) < 0) return;
      var t = by[k] || (by[k] = { published: 0, with_bids: 0, awarded: 0 });
      t.published += r.published; t.with_bids += r.with_bids; t.awarded += r.awarded;
    });
    var max = 0;
    years.forEach(function (y) {
      if (by[y] && by[y].published > max) max = by[y].published;
    });
    if (!max) { host.innerHTML = empty(); return; }
    max = niceMax(max, 4).max;

    var W = 720, H = 300, x0 = 62, yTop = 24, yBase = 240;
    var band = (W - x0 - 16) / years.length, bw = Math.min(20, band * 0.2);
    var s = svgOpen(W, H, "Published, bid-covered and award-recovered per year");
    s += axisY(x0, W - 8, yTop, yBase, max, 4);
    var fields = [["published", "Published"], ["with_bids", "Has bid records"],
                  ["awarded", "Award document recovered"]];
    years.forEach(function (y, i) {
      var r = by[y] || {}, cx = x0 + band * i + band / 2;
      fields.forEach(function (f, k) {
        var v = r[f[0]] || 0, h = (yBase - yTop) * v / max;
        s += '<rect x="' + (cx - bw * 1.6 + k * (bw + 3)) + '" y="' + (yBase - h) +
          '" width="' + bw + '" height="' + Math.max(1, h) + '" rx="2" fill="' +
          series(k) + '" data-s="' + k + '" data-year="' + y + '"><title>' + f[1] + ": " + fmt(v) + " in " + y +
          "</title></rect>";
      });
      s += txt(cx, yBase + 20, periodLabel(y), T.muted,
               state.mode === "fy" ? 10 : 12, null, "middle");
    });
    s += "</svg>";
    host.innerHTML = chartShell(
      "profile", "Published, bid-covered and award recovered",
      fields.map(function (f, i) { return swatch(i, f[1]); }), s);
  }

  /* ---------- 3. how many firms actually bid ---------- */

  function drawSpread() {
    var host = document.getElementById("oc-spread");
    if (!host) return;
    var rows = forOrgYear(DATA.spread);
    if (!rows.length) { host.innerHTML = empty(); return; }
    var buckets = {}, total = 0, thin = 0;
    rows.forEach(function (r) {
      var k = r.bidders >= 6 ? "6+" : String(r.bidders);
      buckets[k] = (buckets[k] || 0) + r.tenders;
      total += r.tenders;
      if (r.bidders <= 2) thin += r.tenders;
    });
    var s = '<div class="oc-tablewrap"><table class="db-table oc-table"><thead><tr><th>Bidders</th>' +
      '<th class="num">Tenders</th><th class="num">Share</th></tr></thead><tbody>';
    ["1", "2", "3", "4", "5", "6+"].forEach(function (k) {
      if (!buckets[k]) return;
      s += "<tr><td>" + k + "</td><td class=\"num\">" + fmt(buckets[k]) + "</td>" +
        '<td class="num">' + (Math.round(1000 * buckets[k] / total) / 10) +
        "%</td></tr>";
    });
    s += "</tbody></table></div><p class=\"db-note\">" + fmt(thin) + " tenders (" +
      (Math.round(1000 * thin / total) / 10) +
      "%) drew <b>two bidders or fewer</b>.</p>";

    host.innerHTML = '<div class="oc-split"><div>' + s + "</div><div>" +
      spreadCurve(buckets, total) + "</div></div>";
  }

  /* The same numbers as a distribution. Bidders per tender is a shape, not a
     list — right-skewed with its mode at two — and the shape is the finding:
     the mass sits at the left-hand end, where a tender is decided between two
     firms. Drawn beside the table rather than instead of it, because the exact
     counts are what anyone checking the claim will want to quote. */
  function spreadCurve(buckets, total) {
    var order = ["1", "2", "3", "4", "5", "6+"];
    var vals = order.map(function (k) { return buckets[k] || 0; });
    var max = Math.max.apply(null, vals);
    if (!max) return "";
    max = niceMax(max, 4).max;

    var W = 400, H = 260, x0 = 52, yTop = 30, yBase = 196;
    var band = (W - x0 - 18) / order.length;
    var s = svgOpen(W, H, "Distribution of bidders per tender");
    s += axisY(x0, W - 10, yTop, yBase, max, 4);

    var pts = vals.map(function (v, i) {
      return [x0 + band * i + band / 2, yBase - (yBase - yTop) * v / max];
    });

    // Columns first, then the curve over them: the bars carry the values, the
    // curve carries the shape.
    var bw = Math.min(40, band * 0.62);
    vals.forEach(function (v, i) {
      var h = yBase - pts[i][1];
      s += '<rect x="' + (pts[i][0] - bw / 2) + '" y="' + pts[i][1] + '" width="' + bw +
        '" height="' + Math.max(1, h) + '" rx="3" fill="' + series(0) +
        '" opacity="0.30"><title>' + order[i] + " bidder" +
        (order[i] === "1" ? "" : "s") + ": " + fmt(v) + " tenders (" +
        (Math.round(1000 * v / total) / 10) + "%)</title></rect>";
    });

    // Cardinal spline through the column tops. Six discrete buckets read as a
    // distribution once joined; a straight polyline reads as a line chart of
    // unrelated categories.
    var d = "M" + pts[0][0].toFixed(1) + " " + pts[0][1].toFixed(1);
    for (var i = 0; i < pts.length - 1; i++) {
      var p0 = pts[i === 0 ? 0 : i - 1], p1 = pts[i], p2 = pts[i + 1];
      var p3 = pts[i + 2 < pts.length ? i + 2 : pts.length - 1];
      var t = 0.22;
      d += " C" + (p1[0] + (p2[0] - p0[0]) * t).toFixed(1) + " " +
        (p1[1] + (p2[1] - p0[1]) * t).toFixed(1) + " " +
        (p2[0] - (p3[0] - p1[0]) * t).toFixed(1) + " " +
        (p2[1] - (p3[1] - p1[1]) * t).toFixed(1) + " " +
        p2[0].toFixed(1) + " " + p2[1].toFixed(1);
    }
    s += '<path d="' + d + '" fill="none" stroke="' + series(0) +
      '" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"/>';
    pts.forEach(function (p, i) {
      s += '<circle cx="' + p[0].toFixed(1) + '" cy="' + p[1].toFixed(1) +
        '" r="3.5" fill="' + series(0) + '" stroke="' + T.panel + '" stroke-width="2"/>';
      // Clear of both the marker and the spline. The curve overshoots a point
      // when its neighbours are higher, so 11px above the point was not above
      // the line: at bidders=3 the label sat on top of it. 20px, and the chart
      // reserves the headroom for it.
      s += txt(p[0], p[1] - 20, (Math.round(1000 * vals[i] / total) / 10) + "%",
               T.text, 11, 600, "middle");
      s += txt(p[0], yBase + 19, order[i], T.muted, 12, null, "middle");
    });
    s += txt((x0 + W - 10) / 2, H - 10, "bidders per tender", T.faint, 11, null, "middle");
    s += "</svg>";
    return chartShell("spread", "Bidders per tender", [], s);
  }

  /* ---------- 4. what kinds of tender: pies ---------- */

  function pie(id, title, rows) {
    var total = 0;
    rows.forEach(function (x) { total += x.n; });
    if (!total) return "";
    var W = 330, H = 240, cx = 165, cy = 112, r = 84;
    var s = svgOpen(W, H, title);
    var ang = -Math.PI / 2;
    rows.forEach(function (x, i) {
      var frac = x.n / total, a2 = ang + frac * Math.PI * 2;
      if (frac > 0.999) {
        s += '<circle cx="' + cx + '" cy="' + cy + '" r="' + r + '" fill="' +
          series(i) + '"><title>' + esc(x.value) + ": " + fmt(x.n) +
          " (100%)</title></circle>";
      } else {
        var big = frac > 0.5 ? 1 : 0;
        var x1 = (cx + r * Math.cos(ang)).toFixed(1);
        var y1 = (cy + r * Math.sin(ang)).toFixed(1);
        var x2 = (cx + r * Math.cos(a2)).toFixed(1);
        var y2 = (cy + r * Math.sin(a2)).toFixed(1);
        s += '<path d="M' + cx + " " + cy + " L" + x1 + " " + y1 + " A" + r + " " + r +
          " 0 " + big + " 1 " + x2 + " " + y2 + ' Z" fill="' + series(i) +
          '" stroke="' + T.panel + '" stroke-width="2"><title>' + esc(x.value) + ": " +
          fmt(x.n) + " (" + (Math.round(1000 * frac) / 10) + "%)</title></path>";
      }
      ang = a2;
    });
    // Donut hole carries the total, so the chart answers "how many" as well as
    // "what share" without a second look.
    s += '<circle cx="' + cx + '" cy="' + cy + '" r="' + (r * 0.52) + '" fill="' +
      T.panel + '"/>';
    s += txt(cx, cy - 1, fmt(total), T.text, 17, 600, "middle");
    s += txt(cx, cy + 16, "tenders", T.faint, 11, null, "middle");
    s += "</svg>";
    var leg = rows.map(function (x, i) {
      return swatch(i, x.value + " · " + (Math.round(1000 * x.n / total) / 10) + "%");
    });
    // Chart above legend for the pies. With the legend on top, a one-line
    // legend and a three-line legend pushed their donuts to different heights
    // and the row stopped reading as a set.
    return '<div class="oc-pie"><h3 class="oc-h3">' + esc(title) + "</h3>" +
      chartShell(id, title, leg, s, true) + "</div>";
  }

  function drawChars() {
    var host = document.getElementById("oc-chars");
    if (!host) return;
    var blocks = [["category", "Tender category"], ["type", "Tender type"],
                  ["product", "Work / product category"]];
    var out = "";
    blocks.forEach(function (blk) {
      var rows = DATA.characteristics[blk[0]].filter(function (r) {
        return inPeriod(r);
      });
      var agg = {};
      rows.forEach(function (r) { agg[r.value] = (agg[r.value] || 0) + r.n; });
      var keys = Object.keys(agg).sort(function (a, b) { return agg[b] - agg[a]; });
      // Six slices at most. Past that a pie stops being readable and the tail is
      // better named than drawn.
      var top = keys.slice(0, 5).map(function (k) { return { value: k, n: agg[k] }; });
      var rest = keys.slice(5).reduce(function (a, k) { return a + agg[k]; }, 0);
      if (rest) top.push({ value: "Other", n: rest });
      out += pie("pie-" + blk[0], blk[1], top);
    });
    host.innerHTML = out || empty();
  }

  /* ---------- 5/6. who bids, and win rate ---------- */

  function aggregateBidders(rows) {
    var agg = {};
    rows.forEach(function (r) {
      var a = agg[r.bidder] ||
        (agg[r.bidder] = { bidder: r.bidder, bids: 0, wins: 0, fs: 0 });
      a.bids += r.bids; a.wins += r.wins; a.fs += r.avg_field * r.bids;
    });
    return Object.keys(agg).map(function (k) {
      var a = agg[k];
      return { bidder: a.bidder, bids: a.bids, wins: a.wins,
               win_pct: Math.round(1000 * a.wins / a.bids) / 10,
               avg_field: Math.round(10 * a.fs / a.bids) / 10 };
    });
  }

  function bidderTable(rows, firstCol) {
    var s = '<div class="oc-tablewrap"><table class="db-table oc-table"><thead><tr><th>' + firstCol +
      '</th><th class="num">Contested bids</th><th class="num">Ranked first</th>' +
      '<th class="num">Win rate</th><th class="num">Avg field</th></tr></thead><tbody>';
    rows.forEach(function (r) {
      var p = merge({ bidder: r.bidder, org: state.org }, yearParams());
      s += "<tr><td>" + firmLink(r.bidder, { org: state.org }) + "</td>" +
        '<td class="num">' + numLink(r.bids, p,
          "Open the tenders this firm bid on in this department") + "</td>" +
        '<td class="num">' + fmt(r.wins) + "</td>" +
        '<td class="num"><b>' + r.win_pct + "%</b></td>" +
        '<td class="num">' + r.avg_field + "</td></tr>";
    });
    return s + "</tbody></table></div>";
  }

  function drawBidders() {
    var host = document.getElementById("oc-bidders");
    if (!host) return;
    var rows = aggregateBidders(forOrgYear(DATA.bidders));
    rows.sort(function (a, b) { return b.bids - a.bids; });
    rows = rows.slice(0, 15);
    host.innerHTML = rows.length ? bidderTable(rows, "Bidder") : empty();
  }

  function drawWins() {
    var host = document.getElementById("oc-wins");
    if (!host) return;
    var rows = aggregateBidders(forOrgYear(DATA.bidders))
      .filter(function (r) { return r.bids >= 25; });
    rows.sort(function (a, b) { return b.win_pct - a.win_pct; });
    rows = rows.slice(0, 15);
    host.innerHTML = rows.length ? bidderTable(rows, "Contractor") :
      '<p class="db-sub">No firm entered 25 or more contested tenders in this ' +
      "department and year.</p>";
  }

  /* ---------- 7. firms that keep appearing together ---------- */

  function drawPairs() {
    var host = document.getElementById("oc-pairs");
    if (!host) return;
    var rows = forOrgYear(DATA.org_pairs);
    if (state.year === "all") {
      var agg = {};
      rows.forEach(function (r) {
        var k = r.a + "\u0001" + r.b;
        agg[k] = (agg[k] || 0) + r.shared;
      });
      rows = Object.keys(agg).map(function (k) {
        var p = k.split("\u0001");
        return { a: p[0], b: p[1], shared: agg[k] };
      });
    }
    rows.sort(function (x, y) { return y.shared - x.shared; });
    rows = rows.slice(0, 15);
    if (!rows.length) { host.innerHTML = empty(); return; }
    var s = '<div class="oc-tablewrap"><table class="db-table oc-table"><thead><tr><th>Contractor</th>' +
      '<th>Contractor</th><th class="num">Tenders shared</th></tr></thead><tbody>';
    rows.forEach(function (r) {
      s += "<tr><td>" + firmLink(r.a, { org: state.org }) + "</td><td>" +
        firmLink(r.b, { org: state.org }) + "</td>" +
        '<td class="num">' + numLink(r.shared,
          merge({ bidder: r.a, org: state.org }, yearParams()),
          "Open this firm's tenders in this department") + "</td></tr>";
    });
    host.innerHTML = s + "</tbody></table></div>";
  }

  /* ---------- 8. estimate vs accepted bid ---------- */

  function drawSavings() {
    var host = document.getElementById("oc-savings");
    if (!host) return;
    var rows = forOrgYear(DATA.savings);
    if (!rows.length) {
      host.innerHTML = '<p class="db-sub">No tender in this selection has both a ' +
        "published estimate and a recorded award value.</p>";
      return;
    }
    rows.sort(function (a, b) { return a.year < b.year ? -1 : 1; });
    var tn = 0;
    var s = '<div class="oc-tablewrap"><table class="db-table oc-table"><thead><tr><th>Year</th>' +
      '<th class="num">Tenders</th><th class="num">Median saving</th>' +
      '<th class="num">Mean</th></tr></thead><tbody>';
    rows.forEach(function (r) {
      tn += r.n;
      s += "<tr><td>" + esc(periodLabel(periodOf(r))) + "</td><td class=\"num\">" +
        fmt(r.n) + "</td>" +
        '<td class="num"><b>' + r.median + "%</b></td>" +
        '<td class="num">' + r.mean + "%</td></tr>";
    });
    host.innerHTML = s + "</tbody></table></div><p class=\"db-note\">Median, not mean: a " +
      "few rows carry unit errors that drag an average. Ratios outside " +
      "−100%…+99% are dropped as parse noise. " + fmt(tn) +
      " tenders here have both an estimate and an award value.</p>";
  }

  /* ---------- 9. how far tenders get ---------- */

  var STAGE_COLOUR = {
    "To be opened": 0, "Bid opening": 1, "Technical evaluation": 2,
    "Financial evaluation": 3, "AOC": 4, "Cancelled": 5, "No stage record": 5
  };

  function stageBar(agg, total, W) {
    var order = DATA.stage_order, x = 0, s = "";
    order.forEach(function (st) {
      var v = agg[st] || 0;
      if (!v) return;
      var w = W * v / total;
      s += '<rect x="' + x.toFixed(1) + '" y="0" width="' + Math.max(1, w - 1).toFixed(1) +
        '" height="26" rx="2" fill="' + series(STAGE_COLOUR[st]) + '"><title>' +
        esc(st) + ": " + fmt(v) + " (" + (Math.round(1000 * v / total) / 10) +
        "%)</title></rect>";
      x += w;
    });
    return s;
  }

  function stageTable(agg, total) {
    var s = '<div class="oc-tablewrap"><table class="db-table oc-table"><thead><tr>' +
      "<th>Stage reached</th><th class=\"num\">Tenders</th>" +
      "<th class=\"num\">Share</th></tr></thead><tbody>";
    DATA.stage_order.forEach(function (st) {
      var v = agg[st] || 0;
      if (!v) return;
      s += '<tr><td><i class="oc-sw" style="background:' + series(STAGE_COLOUR[st]) +
        '"></i> ' + esc(st) + "</td>" +
        '<td class="num">' + fmt(v) + "</td>" +
        '<td class="num"><b>' + (Math.round(1000 * v / total) / 10) + "%</b></td></tr>";
    });
    return s + "</tbody></table></div>";
  }

  function drawStages() {
    var host = document.getElementById("oc-stages");
    if (!host) return;
    var rows = DATA.stage_flow.filter(function (r) {
      return r.org === state.org && inPeriod(r);
    });
    if (!rows.length) { host.innerHTML = empty(); return; }
    var agg = {}, total = 0;
    rows.forEach(function (r) { agg[r.stage] = (agg[r.stage] || 0) + r.n; total += r.n; });

    var W = 720, H = 92;
    var svg = svgOpen(W, H, "How far tenders got");
    svg += '<g transform="translate(0,14)">' + stageBar(agg, total, W) + "</g>";
    svg += txt(0, 62, "earlier in the process", T.faint, 11);
    svg += txt(W, 62, "concluded", T.faint, 11, null, "end");
    svg += "</svg>";
    var items = DATA.stage_order.filter(function (st) { return agg[st]; })
      .map(function (st) {
        return { label: st + " · " + (Math.round(1000 * agg[st] / total) / 10) + "%",
                 color: series(STAGE_COLOUR[st]) };
      });
    host.innerHTML = '<div class="oc-split"><div>' + stageTable(agg, total) + "</div>" +
      "<div>" + chartShell("stages", "How far tenders get", items, svg, true) + "</div></div>";
  }

  /* ---------- 10. compare two bodies ---------- */

  var cmp = { a: null, b: null };

  function bodyAgg(idx) {
    var agg = {}, total = 0;
    DATA.body_stats.forEach(function (r) {
      if (r.b !== idx) return;
      if (!inPeriod(r)) return;
      agg[r.stage] = (agg[r.stage] || 0) + r.n;
      total += r.n;
    });
    return { agg: agg, total: total };
  }

  function bodyCard(idx) {
    var b = DATA.bodies[idx];
    var d = bodyAgg(idx);
    if (!d.total) {
      return '<div class="oc-cmp-side"><h3 class="oc-h3">' + esc(b.label) +
        '</h3><p class="db-sub">Nothing published in this year.</p></div>';
    }
    var aoc = d.agg["AOC"] || 0, open0 = d.agg["To be opened"] || 0;
    var W = 340;
    var svg = svgOpen(W, 46, "Stage distribution for " + b.label);
    svg += '<g transform="translate(0,10)">' + stageBar(d.agg, d.total, W) + "</g></svg>";
    return '<div class="oc-cmp-side"><h3 class="oc-h3">' + esc(b.label) + "</h3>" +
      '<p class="oc-cmp-meta">' + esc(b.kind) +
      (b.parent ? " · " + esc(orgName(b.parent)) : "") + "</p>" +
      '<div class="oc-cmp-figs">' +
      '<div><span class="oc-fig">' + fmt(d.total) + "</span><span>tenders</span></div>" +
      '<div><span class="oc-fig">' + (Math.round(1000 * aoc / d.total) / 10) +
      '%</span><span>reached AOC</span></div>' +
      '<div><span class="oc-fig">' + (Math.round(1000 * open0 / d.total) / 10) +
      '%</span><span>still to be opened</span></div></div>' +
      '<div class="oc-scroll">' + svg + "</div>" + stageTable(d.agg, d.total) + "</div>";
  }

  function drawCompare() {
    var host = document.getElementById("oc-compare");
    if (!host) return;
    host.innerHTML = '<div class="oc-cmp">' + bodyCard(cmp.a) + bodyCard(cmp.b) + "</div>";
  }

  function bodyOptions(sel, chosen) {
    var dept = [], local = [];
    DATA.bodies.forEach(function (b, i) {
      var o = '<option value="' + i + '"' + (i === chosen ? " selected" : "") + ">" +
        esc(b.kind === "department" ? orgName(b.label) : b.label) + "</option>";
      (b.kind === "department" ? dept : local).push(o);
    });
    sel.innerHTML = '<optgroup label="Departments">' + dept.join("") + "</optgroup>" +
      '<optgroup label="City corporations and municipalities">' + local.join("") +
      "</optgroup>";
  }

  /* ---------- 11. identical bids and collusion signals ----------
   * Built from DATA.collusion (procurement_collusion.py). Identical quotes are
   * not proof of collusion and every block says what else could explain it:
   * in a percentage-rate tender two firms that independently pick -4.99% quote
   * identical amounts automatically. Each figure is offered against the other
   * large departments in the same period, because the claim worth testing is
   * whether one body looks different from its peers.
   */

  var COL = DATA.collusion || null;

  function colIdx() { return COL ? COL.orgs.indexOf(state.org) : -1; }

  function inr(n) {
    n = Math.round(n || 0);
    if (Math.abs(n) >= 1e7) return "₹" + (n / 1e7).toFixed(2) + " crore";
    if (Math.abs(n) >= 1e5) return "₹" + (n / 1e5).toFixed(2) + " lakh";
    return "₹" + fmt(n);
  }
  function rupees(v) {
    return "₹" + Number(v || 0).toLocaleString("en-IN",
      { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }
  function pctOf(a, b) { return b ? Math.round(1000 * a / b) / 10 : 0; }
  function tenderLink(id) {
    return '<a class="oc-link oc-mono" href="/tender/' + encodeURIComponent(id) +
      '">' + esc(id) + "</a>";
  }

  function colStats(pred) {
    var keys = ["contested", "ident", "ident_disc", "l1tie", "cover", "allsame",
                "with_rej", "lowrej", "lowrej_extra"];
    var acc = {};
    keys.forEach(function (k) { acc[k] = 0; });
    COL.stats.forEach(function (r) {
      if (!pred(r)) return;
      keys.forEach(function (k) { acc[k] += r[k] || 0; });
    });
    return acc;
  }

  function drawIdent() {
    var host = document.getElementById("oc-ident");
    if (!host) return;
    var oi = colIdx();
    if (!COL || oi < 0) { host.innerHTML = empty(); return; }
    var mine = colStats(function (r) { return r.o === oi && inPeriod(r); });
    var rest = colStats(function (r) { return r.o !== oi && inPeriod(r); });
    if (!mine.contested) { host.innerHTML = empty(); return; }

    function fig(n, label, sub) {
      return '<div><span class="oc-fig">' + n + "</span><span>" + label +
        (sub ? '<br><small class="oc-faint">' + sub + "</small>" : "") + "</span></div>";
    }
    var figs = '<div class="oc-cmp-figs oc-figs-4">' +
      fig(fmt(mine.contested), "tenders with two or more priced bids") +
      fig(pctOf(mine.ident, mine.contested) + "%",
          "had firms quoting the identical amount",
          fmt(mine.ident) + " tenders · other large departments " +
          pctOf(rest.ident, rest.contested) + "%") +
      fig(pctOf(mine.cover, mine.contested) + "%",
          "had a tied group that lost to another firm",
          fmt(mine.cover) + " tenders · the pattern in 2026_CoC_689091_1") +
      fig(pctOf(mine.l1tie, mine.contested) + "%",
          "were tied at the lowest price",
          fmt(mine.l1tie) + " tenders · the choice of winner falls to the department") +
      "</div>";

    // Share of contested tenders with identical quotes, per period, against
    // every other department in the payload.
    var years = periods();
    var by = {};
    COL.stats.forEach(function (r) {
      var k = periodOf(r);
      if (years.indexOf(k) < 0) return;
      var side = r.o === oi ? "m" : "o";
      var t = by[k] || (by[k] = { m: [0, 0], o: [0, 0] });
      t[side][0] += r.ident; t[side][1] += r.contested;
    });
    var max = 0;
    years.forEach(function (y) {
      var t = by[y]; if (!t) return;
      max = Math.max(max, pctOf(t.m[0], t.m[1]), pctOf(t.o[0], t.o[1]));
    });
    max = niceMax(Math.max(max, 1), 4).max;
    var W = 720, H = 280, x0 = 54, yTop = 26, yBase = 226;
    var band = (W - x0 - 16) / years.length, bw = Math.min(22, band * 0.28);
    var s = svgOpen(W, H, "Share of contested tenders with identical quotes");
    for (var i = 0; i <= 4; i++) {
      var v = max * i / 4, yy = yBase - (yBase - yTop) * i / 4;
      s += '<line x1="' + x0 + '" y1="' + yy + '" x2="' + (W - 8) + '" y2="' + yy +
        '" stroke="' + T.lineSoft + '"/>' + txt(x0 - 8, yy + 4, Math.round(v) + "%",
        T.faint, 11, null, "end");
    }
    years.forEach(function (y, i) {
      var t = by[y] || { m: [0, 0], o: [0, 0] };
      var cx = x0 + band * i + band / 2;
      [["m", 4], ["o", 5]].forEach(function (side, k) {
        var p = pctOf(t[side[0]][0], t[side[0]][1]);
        var h = (yBase - yTop) * p / max;
        var x = cx - bw - 2 + k * (bw + 4);
        s += '<rect x="' + x + '" y="' + (yBase - h) + '" width="' + bw + '" height="' +
          Math.max(1, h) + '" rx="2" fill="' + series(side[1]) + '" data-s="' + k +
          '" data-year="' + y + '"><title>' +
          (k ? "Other large departments" : orgName(state.org)) + ", " + periodLabel(y) +
          ": " + p + "% (" + fmt(t[side[0]][0]) + " of " + fmt(t[side[0]][1]) +
          ")</title></rect>";
        if (!k && t.m[1]) s += txt(x + bw / 2, yBase - h - 6, p + "%", T.text, 10, 600, "middle");
      });
      s += txt(cx, yBase + 18, periodLabel(y), T.muted, state.mode === "fy" ? 10 : 12,
               null, "middle");
    });
    s += "</svg>";
    host.innerHTML = figs + chartShell("ident", "Tenders with identical quotes",
      [{ label: orgName(state.org), color: series(4) },
       { label: "The other " + (COL.orgs.length - 1) + " largest departments",
         color: series(5) }], s);
  }

  function drawDiscounts() {
    var host = document.getElementById("oc-discounts");
    if (!host) return;
    var oi = colIdx();
    if (!COL || oi < 0) { host.innerHTML = empty(); return; }
    var H0 = COL.hist, n = 0;
    var all = [], same = [];
    H0.rows.forEach(function (r) {
      if (r.o !== oi || !inPeriod(r)) return;
      r.all.forEach(function (v, i) { all[i] = (all[i] || 0) + v; n += v; });
      r.ident.forEach(function (v, i) { same[i] = (same[i] || 0) + v; });
    });
    if (!n) { host.innerHTML = empty(); return; }
    var bins = all.length, max = Math.max.apply(null, all);
    max = niceMax(max, 4).max;
    var W = 760, H = 300, x0 = 58, yTop = 28, yBase = 236, x1 = W - 12;
    var bw = (x1 - x0) / bins;
    function xOf(d) { return x0 + ((d - H0.lo) / H0.step + 0.5) * bw; }
    var s = svgOpen(W, H, "Where bids sit against the estimate");
    s += axisY(x0, x1, yTop, yBase, max, 4);
    [5, 15].forEach(function (d) {
      s += '<line x1="' + xOf(d) + '" y1="' + (yTop - 8) + '" x2="' + xOf(d) + '" y2="' +
        yBase + '" stroke="' + series(2) + '" stroke-width="1.5" stroke-dasharray="4 3"/>' +
        txt(xOf(d) + 4, yTop - 10, d + "% below", series(2), 11, 600);
    });
    for (var i = 0; i < bins; i++) {
      var d = H0.lo + i * H0.step;
      var a = all[i] || 0, b = same[i] || 0;
      var ha = (yBase - yTop) * a / max, hb = (yBase - yTop) * b / max;
      var lbl = (d > 0 ? d + "% below" : d < 0 ? (-d) + "% above" : "at") + " estimate";
      if (a) s += '<rect x="' + (x0 + i * bw + 0.5) + '" y="' + (yBase - ha) + '" width="' +
        Math.max(1, bw - 1) + '" height="' + ha + '" fill="' + T.faint +
        '"><title>' + lbl + ": " + fmt(a) + " bids</title></rect>";
      if (b) s += '<rect x="' + (x0 + i * bw + 0.5) + '" y="' + (yBase - hb) + '" width="' +
        Math.max(1, bw - 1) + '" height="' + hb + '" fill="' + series(4) + '"><title>' +
        lbl + ": " + fmt(b) + " bids identical to another firm's</title></rect>";
    }
    for (var t = -10; t <= 30; t += 5) {
      s += txt(xOf(t), yBase + 18, t === 0 ? "at estimate" : (t > 0 ? "−" + t + "%" :
               "+" + (-t) + "%"), T.muted, 11, null, "middle");
    }
    s += txt((x0 + x1) / 2, H - 14, "quoted price against the department's estimate " +
             "(left: above it, right: below it)", T.faint, 11, null, "middle");
    s += "</svg>";
    host.innerHTML = chartShell("discounts", "Where bids sit against the estimate",
      [{ label: "All priced bids (" + fmt(n) + ")", color: T.faint },
       { label: "Bids identical to another firm's in the same tender", color: series(4) },
       { label: "5% and 15% below: the deposit thresholds a GCC official described",
         color: series(2) }], s);
  }

  function colPeriodRows(list) {
    var oi = colIdx();
    return list.filter(function (r) { return r.o === oi && inPeriod(r); });
  }

  function drawIdentPairs() {
    var host = document.getElementById("oc-ident-pairs");
    if (!host) return;
    if (!COL) { host.innerHTML = empty(); return; }
    var agg = {};
    colPeriodRows(COL.pairs).forEach(function (r) {
      var k = r.a + "\u0001" + r.b;
      agg[k] = (agg[k] || 0) + r.n;
    });
    var rows = Object.keys(agg).map(function (k) {
      var p = k.split("\u0001"); return { a: p[0], b: p[1], n: agg[k] };
    }).sort(function (x, y) { return y.n - x.n; }).slice(0, 15);
    if (!rows.length) {
      host.innerHTML = '<p class="db-sub">No two firms quoted identical amounts in ' +
        "more than one tender in this department and year.</p>";
      return;
    }
    var s = '<div class="oc-tablewrap"><table class="db-table oc-table"><thead><tr>' +
      "<th>Contractor</th><th>Contractor</th>" +
      '<th class="num">Tenders quoted identically</th></tr></thead><tbody>';
    rows.forEach(function (r) {
      s += "<tr><td>" + firmLink(r.a, { org: state.org }) + "</td><td>" +
        firmLink(r.b, { org: state.org }) + '</td><td class="num"><b>' + fmt(r.n) +
        "</b></td></tr>";
    });
    host.innerHTML = s + "</tbody></table></div>";
  }

  function drawIdentGroups() {
    var host = document.getElementById("oc-ident-groups");
    if (!host) return;
    if (!COL) { host.innerHTML = empty(); return; }
    var agg = {};
    colPeriodRows(COL.groups).forEach(function (r) {
      var k = r.firms.join("\u0001");
      var a = agg[k] || (agg[k] = { firms: r.firms, n: 0, eg: [] });
      a.n += r.n;
      r.eg.forEach(function (t) { if (a.eg.length < 3) a.eg.push(t); });
    });
    var rows = Object.keys(agg).map(function (k) { return agg[k]; })
      .sort(function (x, y) { return y.n - x.n; }).slice(0, 12);
    if (!rows.length) {
      host.innerHTML = '<p class="db-sub">No group of firms quoted identically more than ' +
        "once in this department and year.</p>";
      return;
    }
    var s = '<div class="oc-tablewrap"><table class="db-table oc-table"><thead><tr>' +
      '<th>Firms, quoting the same amount</th><th class="num">Tenders</th>' +
      "<th>For example</th></tr></thead><tbody>";
    rows.forEach(function (r) {
      s += "<tr><td>" + r.firms.map(function (f) {
        return firmLink(f, { org: state.org });
      }).join(", ") + '</td><td class="num"><b>' + fmt(r.n) + "</b></td><td>" +
        r.eg.map(tenderLink).join("<br>") + "</td></tr>";
    });
    host.innerHTML = s + "</tbody></table></div>";
  }

  function drawRejected() {
    var host = document.getElementById("oc-lowrej");
    if (!host) return;
    var oi = colIdx();
    if (!COL || oi < 0) { host.innerHTML = empty(); return; }
    var mine = colStats(function (r) { return r.o === oi && inPeriod(r); });
    var rest = colStats(function (r) { return r.o !== oi && inPeriod(r); });
    if (!mine.with_rej) {
      host.innerHTML = '<p class="db-sub">No tender in this selection records both an ' +
        "accepted and a technically rejected priced bid. The portal began publishing " +
        "per-bid evaluation status in 2024, so earlier years cannot answer this.</p>";
      return;
    }
    var cases = COL.cases.filter(function (c) { return c.o === oi && inPeriod(c); });

    var figs = '<div class="oc-cmp-figs oc-figs-4">' +
      '<div><span class="oc-fig">' + fmt(mine.with_rej) + "</span><span>tenders with " +
      "both an accepted and a technically rejected priced bid</span></div>" +
      '<div><span class="oc-fig">' + fmt(mine.lowrej) + "</span><span>rejected a bid " +
      "cheaper than every accepted one<br><small class=\"oc-faint\">" +
      pctOf(mine.lowrej, mine.with_rej) + "% · other large departments " +
      pctOf(rest.lowrej, rest.with_rej) + "%</small></span></div>" +
      '<div><span class="oc-fig">' + inr(mine.lowrej_extra) + "</span><span>paid above " +
      "the cheapest rejected bid, summed</span></div>" +
      '<div><span class="oc-fig">' + fmt(cases.filter(function (c) {
        return c.rclass !== "Says not qualified"; }).length) + "</span><span>of them " +
      "carry no “not qualified” remark from the department</span></div></div>";

    host.innerHTML = figs +
      '<div class="oc-split"><div>' + rejPeriodChart(oi) + "</div><div>" +
      remarkChart(oi) + "</div></div>" + rejScatter(cases) +
      '<div class="oc-split"><div><h3 class="oc-h3">Most often rejected while cheapest</h3>' +
      firmCount(cases, "rej", "Rejected cheapest", "rv") +
      '</div><div><h3 class="oc-h3">Won after a cheaper bid was rejected</h3>' +
      firmCount(cases, "acc", "Won", "av") + "</div></div>" +
      rejPairs(cases) +
      '<h3 class="oc-h3">Every case in this selection</h3>' + rejList(cases);
  }

  function rejPeriodChart(oi) {
    var years = periods(), by = {};
    COL.stats.forEach(function (r) {
      var k = periodOf(r);
      if (years.indexOf(k) < 0) return;
      var t = by[k] || (by[k] = { m: [0, 0], o: [0, 0] });
      var side = r.o === oi ? "m" : "o";
      t[side][0] += r.lowrej; t[side][1] += r.with_rej;
    });
    years = years.filter(function (y) { return by[y] && (by[y].m[1] || by[y].o[1]); });
    if (!years.length) return "";
    var max = 0;
    years.forEach(function (y) {
      max = Math.max(max, pctOf(by[y].m[0], by[y].m[1]), pctOf(by[y].o[0], by[y].o[1]));
    });
    max = niceMax(Math.max(max, 1), 4).max;
    var W = 420, H = 260, x0 = 46, yTop = 26, yBase = 206;
    var band = (W - x0 - 12) / years.length, bw = Math.min(26, band * 0.3);
    var s = svgOpen(W, H, "Share of tenders rejecting a cheaper bid");
    for (var i = 0; i <= 4; i++) {
      var yy = yBase - (yBase - yTop) * i / 4;
      s += '<line x1="' + x0 + '" y1="' + yy + '" x2="' + (W - 6) + '" y2="' + yy +
        '" stroke="' + T.lineSoft + '"/>' + txt(x0 - 6, yy + 4,
        Math.round(max * i / 4) + "%", T.faint, 11, null, "end");
    }
    years.forEach(function (y, i) {
      var cx = x0 + band * i + band / 2;
      [["m", 4], ["o", 5]].forEach(function (sd, k) {
        var t = by[y][sd[0]], pc = pctOf(t[0], t[1]), h = (yBase - yTop) * pc / max;
        var x = cx - bw - 2 + k * (bw + 4);
        s += '<rect x="' + x + '" y="' + (yBase - h) + '" width="' + bw + '" height="' +
          Math.max(1, h) + '" rx="2" fill="' + series(sd[1]) + '"><title>' + pc + "% (" +
          fmt(t[0]) + " of " + fmt(t[1]) + ")</title></rect>";
        if (!k && t[1]) s += txt(x + bw / 2, yBase - h - 6, pc + "%", T.text, 10, 600, "middle");
      });
      s += txt(cx, yBase + 18, periodLabel(y), T.muted, 11, null, "middle");
    });
    s += txt((x0 + W) / 2, H - 10, "of tenders with an accepted and a rejected priced bid",
             T.faint, 10.5, null, "middle");
    s += "</svg>";
    return chartShell("lowrej-years", "Tenders that rejected a cheaper bid",
      [{ label: orgName(state.org), color: series(4) },
       { label: "Other large departments", color: series(5) }], s, true);
  }

  function remarkChart(oi) {
    var all = {}, cs = {}, na = 0, nc = 0;
    COL.remarks.forEach(function (r) {
      if (r.o !== oi || !inPeriod(r)) return;
      Object.keys(r.all).forEach(function (k) { all[k] = (all[k] || 0) + r.all[k]; na += r.all[k]; });
      Object.keys(r.case).forEach(function (k) { cs[k] = (cs[k] || 0) + r.case[k]; nc += r.case[k]; });
    });
    if (!nc) return "";
    var cls = COL.remark_classes.filter(function (k) { return all[k] || cs[k]; });
    var W = 420, rowH = 40, x0 = 150, H = 30 + cls.length * rowH;
    var s = svgOpen(W, H, "What the department wrote on the rejected bid");
    cls.forEach(function (k, i) {
      var y = 14 + i * rowH;
      var pc = pctOf(cs[k] || 0, nc), pa = pctOf(all[k] || 0, na);
      s += txt(x0 - 10, y + 17, k, T.text, 12, null, "end");
      s += '<rect x="' + x0 + '" y="' + y + '" width="' + Math.max(1, (W - x0 - 50) * pc / 100) +
        '" height="13" rx="2" fill="' + series(4) + '"><title>Rejected cheaper bids: ' + pc +
        "%</title></rect>" + txt(x0 + (W - x0 - 50) * pc / 100 + 5, y + 11, pc + "%", T.text, 10.5, 600);
      s += '<rect x="' + x0 + '" y="' + (y + 16) + '" width="' + Math.max(1, (W - x0 - 50) * pa / 100) +
        '" height="13" rx="2" fill="' + series(5) + '"><title>All rejected priced bids: ' + pa +
        "%</title></rect>" + txt(x0 + (W - x0 - 50) * pa / 100 + 5, y + 27, pa + "%", T.muted, 10.5);
    });
    s += "</svg>";
    return chartShell("lowrej-remarks", "What the department wrote on the rejected bid",
      [{ label: "Rejected while cheapest (" + fmt(nc) + ")", color: series(4) },
       { label: "Every rejected priced bid (" + fmt(na) + ")", color: series(5) }], s, true);
  }

  /* Each case as a point: how far below the estimate the rejected bid was
     against how far below the winning bid was. Every point sits under the
     diagonal by construction; its distance below it is the premium paid. */
  function rejScatter(cases) {
    var pts = cases.filter(function (c) { return c.est; }).map(function (c) {
      return { c: c, x: 100 * (c.est - c.rv) / c.est, y: 100 * (c.est - c.av) / c.est };
    });
    if (!pts.length) return "";
    var lo = -15, hi = 35;
    pts.forEach(function (p) { lo = Math.min(lo, Math.floor(Math.min(p.x, p.y) / 5) * 5);
                               hi = Math.max(hi, Math.ceil(Math.max(p.x, p.y) / 5) * 5); });
    var W = 760, H = 380, x0 = 60, x1 = W - 20, yTop = 20, yBase = H - 52;
    function X(v) { return x0 + (x1 - x0) * (v - lo) / (hi - lo); }
    function Y(v) { return yBase - (yBase - yTop) * (v - lo) / (hi - lo); }
    var s = svgOpen(W, H, "Rejected bid against the bid that won");
    for (var v = lo; v <= hi; v += 5) {
      s += '<line x1="' + X(v) + '" y1="' + yTop + '" x2="' + X(v) + '" y2="' + yBase +
        '" stroke="' + T.lineSoft + '"/><line x1="' + x0 + '" y1="' + Y(v) + '" x2="' + x1 +
        '" y2="' + Y(v) + '" stroke="' + T.lineSoft + '"/>' +
        txt(X(v), yBase + 16, (v > 0 ? "−" : v < 0 ? "+" : "") + Math.abs(v) + "%", T.faint, 10.5, null, "middle") +
        txt(x0 - 8, Y(v) + 4, (v > 0 ? "−" : v < 0 ? "+" : "") + Math.abs(v) + "%", T.faint, 10.5, null, "end");
    }
    s += '<line x1="' + X(lo) + '" y1="' + Y(lo) + '" x2="' + X(hi) + '" y2="' + Y(hi) +
      '" stroke="' + T.muted + '" stroke-dasharray="5 4"/>' +
      txt(X(lo + (hi - lo) * 0.18) + 8, Y(lo + (hi - lo) * 0.18) - 8, "same price",
          T.muted, 11);
    pts.forEach(function (p) {
      s += '<a href="/tender/' + encodeURIComponent(p.c.t) + '"><line x1="' + X(p.x) + '" y1="' +
        Y(p.x) + '" x2="' + X(p.x) + '" y2="' + Y(p.y) + '" stroke="' + series(4) +
        '" stroke-opacity="0.35"/><circle cx="' + X(p.x).toFixed(1) + '" cy="' + Y(p.y).toFixed(1) +
        '" r="4" fill="' + series(4) + '" fill-opacity="0.8"><title>' + esc(p.c.t) + ": rejected " +
        esc(p.c.rej) + " at " + rupees(p.c.rv) + ", won by " + esc(p.c.acc) + " at " +
        rupees(p.c.av) + " (" + inr(p.c.av - p.c.rv) + " more)</title></circle></a>";
    });
    s += txt((x0 + x1) / 2, H - 14, "the cheapest rejected bid, against the estimate",
             T.faint, 11, null, "middle");
    s += '<text x="16" y="' + ((yTop + yBase) / 2) + '" fill="' + T.faint + '" font-size="11" ' +
      'font-family="system-ui, -apple-system, sans-serif" text-anchor="middle" transform="rotate(-90 16 ' +
      ((yTop + yBase) / 2) + ')">the bid that was accepted</text>';
    s += "</svg>";
    return '<h3 class="oc-h3">What was rejected, against what was accepted</h3>' +
      '<p class="db-sub">One dot per tender. The dashed line is where the two prices ' +
      "would be equal; the drop from it to the dot is what accepting the dearer bid " +
      "cost. Each dot opens its tender.</p>" +
      chartShell("lowrej-scatter", "Rejected cheaper bid against the accepted bid",
        [{ label: "A tender (" + fmt(pts.length) + ")", color: series(4) }], s, true);
  }

  function firmCount(cases, key, label, vkey) {
    var agg = {};
    cases.forEach(function (c) {
      var a = agg[c[key]] || (agg[c[key]] = { n: 0, extra: 0 });
      a.n += 1; a.extra += c.av - c.rv;
    });
    var rows = Object.keys(agg).map(function (k) { return { f: k, n: agg[k].n, x: agg[k].extra }; })
      .sort(function (a, b) { return b.n - a.n || b.x - a.x; }).slice(0, 10);
    var s = '<div class="oc-tablewrap"><table class="db-table oc-table"><thead><tr>' +
      '<th>Firm</th><th class="num">' + label + '</th><th class="num">Price gap</th>' +
      "</tr></thead><tbody>";
    rows.forEach(function (r) {
      s += "<tr><td>" + firmLink(r.f, { org: state.org }) + '</td><td class="num"><b>' +
        fmt(r.n) + '</b></td><td class="num">' + inr(r.x) + "</td></tr>";
    });
    return s + "</tbody></table></div>";
  }

  /* The same two firms on either side of a rejection, again and again: one
     rejected while cheapest, the other accepted. */
  function rejPairs(cases) {
    var agg = {};
    cases.forEach(function (c) {
      var k = c.rej + "\u0001" + c.acc;
      var a = agg[k] || (agg[k] = { rej: c.rej, acc: c.acc, n: 0, x: 0, eg: [] });
      a.n += 1; a.x += c.av - c.rv;
      if (a.eg.length < 3) a.eg.push(c.t);
    });
    var rows = Object.keys(agg).map(function (k) { return agg[k]; })
      .filter(function (r) { return r.n >= 2; })
      .sort(function (a, b) { return b.n - a.n || b.x - a.x; }).slice(0, 12);
    if (!rows.length) return "";
    var s = '<h3 class="oc-h3">The same firm rejected in favour of the same firm</h3>' +
      '<div class="oc-tablewrap"><table class="db-table oc-table"><thead><tr>' +
      "<th>Rejected while cheapest</th><th>Accepted instead</th>" +
      '<th class="num">Times</th><th class="num">Price gap</th><th>For example</th>' +
      "</tr></thead><tbody>";
    rows.forEach(function (r) {
      s += "<tr><td>" + firmLink(r.rej, { org: state.org }) + "</td><td>" +
        firmLink(r.acc, { org: state.org }) + '</td><td class="num"><b>' + fmt(r.n) +
        '</b></td><td class="num">' + inr(r.x) + "</td><td>" +
        r.eg.map(tenderLink).join("<br>") + "</td></tr>";
    });
    return s + "</tbody></table></div>";
  }

  // The fifteen largest gaps are shown; the rest open on request. All 105
  // Corporation cases at once made this one card fifteen screens tall.
  var REJ_SHOWN = 15;

  function rejList(cases) {
    var rows = cases.slice().sort(function (a, b) { return (b.av - b.rv) - (a.av - a.rv); });
    var head = rows.slice(0, REJ_SHOWN), tail = rows.slice(REJ_SHOWN);
    return rejTable(head) + (tail.length ? '<details class="oc-more"><summary>Show the ' +
      "other " + fmt(tail.length) + " case" + (tail.length > 1 ? "s" : "") + "</summary>" +
      rejTable(tail) + "</details>" : "");
  }

  function rejTable(rows) {
    var s = '<div class="oc-tablewrap"><table class="db-table oc-table"><thead><tr>' +
      "<th>Tender</th><th>Work</th><th>Rejected</th><th class=\"num\">Its bid</th>" +
      "<th>Department's remark</th><th>Accepted</th><th class=\"num\">Its bid</th>" +
      '<th class="num">Paid above</th></tr></thead><tbody>';
    rows.forEach(function (c) {
      s += "<tr><td>" + tenderLink(c.t) + '<br><small class="oc-faint">' + esc(c.date) +
        "</small></td><td class=\"oc-wrap\">" + esc(c.title) + "</td><td>" +
        firmLink(c.rej, { org: state.org }) + (c.below > 1 ? '<br><small class="oc-faint">+' +
        (c.below - 1) + " more cheaper, also rejected</small>" : "") +
        '</td><td class="num">' + rupees(c.rv) + "</td><td class=\"oc-wrap\">" +
        esc(c.remark || "(none)") + "</td><td>" + firmLink(c.acc, { org: state.org }) +
        (c.tied > 1 ? '<br><small class="oc-faint">tied with ' + (c.tied - 1) + " other" +
        (c.tied > 2 ? "s" : "") + "</small>" : "") + '</td><td class="num">' + rupees(c.av) +
        '</td><td class="num"><b>' + inr(c.av - c.rv) + "</b><br><small class=\"oc-faint\">" +
        (Math.round(1000 * (c.av - c.rv) / c.est) / 10) + "% of estimate</small></td></tr>";
    });
    return s + "</tbody></table></div>";
  }

  /* ---------- 12. firms that take turns ---------- */

  function drawTurns() {
    var host = document.getElementById("oc-turns");
    if (!host) return;
    var oi = colIdx();
    if (!COL || oi < 0) { host.innerHTML = empty(); return; }
    var agg = {};
    COL.turns.forEach(function (r) {
      if (r.o !== oi || !inPeriod(r)) return;
      var k = r.a + "\u0001" + r.b;
      var a = agg[k] || (agg[k] = { a: r.a, b: r.b, n: 0, wa: 0, wb: 0, two: 0 });
      a.n += r.n; a.wa += r.wa; a.wb += r.wb; a.two += r.two;
    });
    var rows = Object.keys(agg).map(function (k) { return agg[k]; })
      .filter(function (r) { return r.n >= 5; })
      .sort(function (x, y) { return y.n - x.n; }).slice(0, 15);
    var R = COL.turn_rule;
    var others = 0;
    Object.keys(COL.turn_counts).forEach(function (k) { if (+k !== oi) others += COL.turn_counts[k]; });
    var head = '<p class="db-note">' + fmt(COL.turn_counts[String(oi)] || 0) + " pairs in " +
      esc(orgName(state.org)) + " meet the rule over all years (" + fmt(others) +
      " across the other large departments). Counted in tenders since 2019 with " +
      "published prices and no more than " + R.field + " bidders, so a pair's count here " +
      "can be lower than its total elsewhere on the page.</p>";
    if (!rows.length) { host.innerHTML = head + empty(); return; }

    // Names sit above each bar at full width. In a left-hand column the
    // longest pair ran off the edge of the chart and lost its first letters.
    var W = 760, rowH = 44, x0 = 0, H = 12 + rows.length * rowH;
    var s = svgOpen(W, H, "Who won when the pair met");
    rows.forEach(function (r, i) {
      var y = 22 + i * rowH, w = W - x0 - 60, other = r.n - r.wa - r.wb;
      s += txt(x0, y - 5, firmName(r.a) + "  /  " + firmName(r.b), T.text, 12);
      var x = x0;
      [[r.wa, 0, firmName(r.a) + " lowest"], [r.wb, 1, firmName(r.b) + " lowest"],
       [other, 5, "Another firm lowest, or a tie"]].forEach(function (seg) {
        var ww = w * seg[0] / r.n;
        if (seg[0]) s += '<rect x="' + x.toFixed(1) + '" y="' + y + '" width="' +
          Math.max(1, ww - 1).toFixed(1) + '" height="20" rx="2" fill="' + series(seg[1]) +
          '"><title>' + esc(seg[2]) + ": " + fmt(seg[0]) + "</title></rect>";
        x += ww;
      });
      s += txt(x0 + w + 8, y + 15, fmt(r.n), T.muted, 12);
    });
    s += "</svg>";
    var t = '<div class="oc-tablewrap"><table class="db-table oc-table"><thead><tr>' +
      "<th>Firm</th><th>Firm</th><th class=\"num\">Met</th>" +
      '<th class="num">No other bidder</th><th class="num">First lowest</th>' +
      '<th class="num">Second lowest</th></tr></thead><tbody>';
    rows.forEach(function (r) {
      t += "<tr><td>" + firmLink(r.a, { org: state.org }) + "</td><td>" +
        firmLink(r.b, { org: state.org }) + '</td><td class="num"><b>' + fmt(r.n) +
        '</b></td><td class="num">' + fmt(r.two) + " (" + pctOf(r.two, r.n) + "%)</td>" +
        '<td class="num">' + fmt(r.wa) + '</td><td class="num">' + fmt(r.wb) + "</td></tr>";
    });
    t += "</tbody></table></div>";
    host.innerHTML = head + chartShell("turns", "Who was lowest when the pair met",
      [{ label: "First firm lowest", color: series(0) },
       { label: "Second firm lowest", color: series(1) },
       { label: "Another firm lowest, or a tie", color: series(5) }], s) + t;
  }

  /* ---------- 13. one taxpayer, two bidders ---------- */

  function drawSameOwner() {
    var host = document.getElementById("oc-sameowner");
    if (!host || !COL) return;
    var list = COL.same_owner || [];
    if (!list.length) {
      host.innerHTML = '<p class="db-sub">No two bidders in one tender are printed with ' +
        "the same tax registration in the summaries read so far.</p>";
      return;
    }
    var out = "";
    list.forEach(function (e, idx) {
      var ys = Object.keys(e.years).sort();
      var max = 0;
      ys.forEach(function (y) { max = Math.max(max, e.years[y][0]); });
      max = niceMax(max, 4).max;
      var W = 720, H = 260, x0 = 50, yTop = 20, yBase = 210;
      var band = (W - x0 - 10) / ys.length, bw = Math.min(40, band * 0.6);
      var s = svgOpen(W, H, "Tenders where both bid, by year");
      s += axisY(x0, W - 6, yTop, yBase, max, 4);
      ys.forEach(function (y, i) {
        var d = e.years[y], cx = x0 + band * i + band / 2, acc = 0;
        var other = d[3] - d[1] - d[2], noprice = d[0] - d[3];
        [[d[1], 0, firmName(e.a) + " lowest"], [d[2], 1, firmName(e.b) + " lowest"],
         [other, 5, "Another firm lowest, or a tie"], [noprice, 3, "No prices published"]]
          .forEach(function (seg) {
            if (!seg[0]) return;
            var h = (yBase - yTop) * seg[0] / max;
            s += '<rect x="' + (cx - bw / 2) + '" y="' + (yBase - acc - h) + '" width="' + bw +
              '" height="' + Math.max(1, h - 1) + '" fill="' + series(seg[1]) + '"><title>' +
              esc(seg[2]) + ", " + y + ": " + fmt(seg[0]) + "</title></rect>";
            acc += h;
          });
        s += txt(cx, yBase - acc - 6, fmt(d[0]), T.text, 11, 600, "middle");
        s += txt(cx, yBase + 18, y, T.muted, 11.5, null, "middle");
      });
      s += "</svg>";
      out += '<div class="oc-case"><h3 class="oc-h3">' + firmLink(e.a) + " and " +
        firmLink(e.b) + "</h3>" +
        '<p class="db-sub">Printed with tax registration <span class="oc-mono">' +
        esc(e.gstin_a) + "</span> (PAN <span class=\"oc-mono\">" + esc(e.pan) +
        "</span>) for both, in the signed finance summary of " +
        e.tenders.map(function (t, i) {
          return tenderLink(t) + (e.documents && e.documents[i] ?
            ' (<a class="oc-link" href="/view/' + e.documents[i] + '">the document</a>)' : "");
        }).join(", ") + ".</p>" +
        '<div class="oc-cmp-figs oc-figs-4">' +
        '<div><span class="oc-fig">' + fmt(e.together) + "</span><span>tenders in which " +
        "both names bid</span></div>" +
        '<div><span class="oc-fig">' + fmt(e.two_only) + "</span><span>of them with no " +
        "other bidder at all</span></div>" +
        '<div><span class="oc-fig">' + fmt(e.wins_a + e.wins_b) + "</span><span>where one " +
        "of the two was the lowest bid<br><small class=\"oc-faint\">" + fmt(e.wins_a) + " " +
        esc(firmName(e.a)) + " · " + fmt(e.wins_b) + " " + esc(firmName(e.b)) +
        "</small></span></div>" +
        '<div><span class="oc-fig">' + inr(e.won_value) + "</span><span>in those lowest " +
        "bids</span></div></div>" +
        chartShell("sameowner-" + idx, "Tenders where both bid, by year",
          [{ label: firmName(e.a) + " lowest", color: series(0) },
           { label: firmName(e.b) + " lowest", color: series(1) },
           { label: "Another firm lowest, or a tie", color: series(5) },
           { label: "No prices published", color: series(3) }], s) +
        '<p class="db-note">Mostly ' + e.offices.map(function (o) {
          return esc(unitName(o[0])) + " (" + fmt(o[1]) + ")"; }).join(", ") +
        ". The registration can be checked on the GST portal's public taxpayer " +
        "search" + (e.verified ? ": on " + esc(e.verified.checked) + " it listed " +
          esc(e.verified.business_name) + ", a " + esc(e.verified.entity_type.toLowerCase()) +
          " (one owner), registered " + esc(e.verified.registered) + ", pincode " +
          esc(e.verified.pincode) : "") + ".</p></div>";
    });
    host.innerHTML = out;
  }

  function drawExamples() {
    var host = document.getElementById("oc-ident-examples");
    if (!host) return;
    var oi = colIdx();
    var ex = (COL && COL.examples[String(oi)]) || [];
    ex = ex.filter(inPeriod);
    if (!ex.length) { host.innerHTML = empty(); return; }
    var s = '<div class="oc-tablewrap"><table class="db-table oc-table"><thead><tr>' +
      "<th>Tender</th><th>Work</th><th>Firms quoting the same amount</th>" +
      '<th class="num">Amount</th><th class="num">Below estimate</th>' +
      "<th>Outcome</th></tr></thead><tbody>";
    ex.forEach(function (e) {
      s += "<tr><td>" + tenderLink(e.t) + '<br><small class="oc-faint">' + esc(e.date) +
        "</small></td><td class=\"oc-wrap\">" + esc(e.title) + "</td><td class=\"oc-wrap\">" +
        e.firms.map(function (f) { return firmLink(f, { org: state.org }); }).join(", ") +
        '</td><td class="num">' + rupees(e.v) + '</td><td class="num">' +
        (e.disc == null ? "—" : e.disc + "%") + "</td><td class=\"oc-wrap\">" +
        (e.l1 ? "Tied for lowest" : "Lost to a lower bid") + " · " + e.k + " of " + e.n +
        " bids</td></tr>";
    });
    host.innerHTML = s + "</tbody></table></div><p class=\"db-note\">The " + ex.length +
      " most recent in this selection. Below estimate is computed against the " +
      "tender's published value, which the portal rounds, so it can differ from the " +
      "firm's typed percentage by a few hundredths.</p>";
  }

  /* The five tenders the article named. Not filtered by the controls: they are
     a fixed set and the point is to see them whole. */
  function drawArticle() {
    var host = document.getElementById("oc-article");
    if (!host || !COL || !COL.article) return;
    var A = COL.article, out = "";
    A.tenders.forEach(function (t) {
      if (t.missing) {
        out += "<h3 class=\"oc-h3\">" + esc(t.t) + "</h3><p class=\"db-sub\">Not in " +
          "this archive.</p>";
        return;
      }
      out += '<div class="oc-case"><h3 class="oc-h3">' + tenderLink(t.t) + "</h3>" +
        '<p class="db-sub">' + esc(t.title) + " · published " + esc(t.date) +
        " · estimate " + rupees(t.est) + "</p>";
      out += '<div class="oc-tablewrap"><table class="db-table oc-table"><thead><tr>' +
        "<th>Bidder</th><th class=\"num\">Quoted</th><th class=\"num\">Amount</th>" +
        "<th class=\"num\">Same amount as</th><th>Rank</th><th>Evaluation</th>" +
        "</tr></thead><tbody>";
      t.bids.forEach(function (b) {
        var q = b.pct != null ? String(b.pct).replace(/^-/, "\u2212") + "%" :
          (t.est && b.value_num ? "≈ −" +
            (Math.round(10000 * (t.est - b.value_num) / t.est) / 100) + "%" : "—");
        out += "<tr" + (b.same > 1 ? ' class="oc-hl"' : "") + "><td>" +
          firmLink(b.bidder, { org: "Corporation of Chennai" }) + '</td><td class="num">' +
          esc(q) + '</td><td class="num">' + (b.value_num ? rupees(b.value_num) : "—") +
          '</td><td class="num">' + (b.same > 1 ? (b.same - 1) + " other" +
          (b.same > 2 ? "s" : "") : "—") + "</td><td>" + esc(b.rank || "") +
          "</td><td class=\"oc-wrap\">" + esc(b.status || "") + (b.remarks ? " · " + esc(b.remarks) : "") +
          "</td></tr>";
      });
      out += "</tbody></table></div>";
      if (t.remarks && t.remarks.length) {
        out += '<p class="db-note">Finance remark on file: <q>' +
          esc(t.remarks.join(" / ")) + "</q></p>";
      }
      if (t.docs && t.docs.length) {
        out += '<p class="db-note">Evaluation documents: ' + t.docs.map(function (d) {
          return '<a class="oc-link" href="/view/' + d.id + '">' + esc(d.name) + "</a>";
        }).join(" · ") + "</p>";
      }
      out += "</div>";
    });

    var f = A.firms.slice().sort(function (a, b) { return b.ident - a.ident; });
    out += '<h3 class="oc-h3">The same firms across all Corporation tenders since 2019</h3>' +
      '<div class="oc-tablewrap"><table class="db-table oc-table"><thead><tr>' +
      '<th>Firm</th><th class="num">Priced bids</th>' +
      '<th class="num">Identical to another firm</th><th class="num">Share</th>' +
      "<th>Most often matched</th></tr></thead><tbody>";
    f.forEach(function (r) {
      out += "<tr><td>" + firmLink(r.firm, { org: "Corporation of Chennai" }) +
        '</td><td class="num">' + fmt(r.priced) + '</td><td class="num">' +
        fmt(r.ident) + '</td><td class="num"><b>' + pctOf(r.ident, r.priced) +
        "%</b></td><td class=\"oc-wrap\">" + r.partners.map(function (p) {
          return firmLink(p.firm, { org: "Corporation of Chennai" }) + " (" + p.n + ")";
        }).join(", ") + "</td></tr>";
    });
    out += "</tbody></table></div>";
    host.innerHTML = out;
  }

  /* ---------- render ---------- */

  var FRAMES = ["oc-units", "oc-spread", "oc-chars", "oc-pairs", "oc-wins",
                "oc-profile", "oc-bidders", "oc-savings", "oc-stages",
                "oc-compare", "oc-ident", "oc-discounts", "oc-ident-pairs",
                "oc-ident-groups", "oc-lowrej", "oc-ident-examples", "oc-turns",
                "oc-wards", "oc-slider"];

  function render(animate) {
    readTheme();
    charts = {};
    var nodes = FRAMES.map(function (id) { return document.getElementById(id); });
    if (animate) {
      nodes.forEach(function (n) { if (n) n.classList.add("oc-fading"); });
    }
    drawUnits(); drawProfile(); drawSpread(); drawChars();
    drawBidders(); drawWins(); drawPairs(); drawSavings();
    drawStages(); drawCompare();
    drawIdent(); drawDiscounts(); drawIdentPairs(); drawIdentGroups();
    drawRejected(); drawExamples(); drawTurns();
    drawSameOwner(); drawArticle(); drawWards(); drawSlider(); drawMap();
    ["oc-org-title", "oc-org-title2"].forEach(function (id) {
      var t = document.getElementById(id);
      if (t) t.textContent = orgName(state.org);
    });
    var y = document.getElementById("oc-year-title");
    if (y) y.textContent = periodLabel(state.year);
    applyHidden();
    requestAnimationFrame(function () {
      nodes.forEach(function (n) { if (n) n.classList.remove("oc-fading"); });
    });
  }


  function fillYears(ys) {
    ys.innerHTML = '<option value="all">' +
      (state.mode === "cal" ? "All years" : "All financial years") + "</option>" +
      periods().slice().reverse().map(function (y) {
        return '<option value="' + y + '">' + esc(periodLabel(y)) + "</option>";
      }).join("");
    // A year that does not exist in the other classification falls back to
    // "all" rather than silently showing an empty page.
    if (state.year !== "all" && periods().indexOf(state.year) < 0) state.year = "all";
    ys.value = state.year;
  }

  function controls() {
    var ys = document.getElementById("oc-year");
    var os = document.getElementById("oc-org");
    var ms = document.getElementById("oc-mode");
    if (ms) {
      ms.value = state.mode;
      ms.addEventListener("change", function () {
        state.mode = ms.value;
        if (ys) fillYears(ys);
        render(true);
      });
    }
    if (ys) {
      fillYears(ys);
      ys.addEventListener("change", function () {
        state.year = ys.value; render(true);
      });
    }
    if (os) {
      os.innerHTML = DATA.orgs.map(function (o) {
        return '<option value="' + esc(o) + '">' + esc(orgName(o)) + "</option>";
      }).join("");
      os.value = state.org;
      os.addEventListener("change", function () {
        state.org = os.value; render(true);
      });
    }
  }

  function compareControls() {
    var sa = document.getElementById("oc-cmp-a"), sb = document.getElementById("oc-cmp-b");
    if (!sa || !sb) return;
    function find(pred, fallback) {
      for (var i = 0; i < DATA.bodies.length; i++) if (pred(DATA.bodies[i])) return i;
      return fallback;
    }
    cmp.a = find(function (b) { return b.label === "Corporation of Chennai"; }, 0);
    cmp.b = find(function (b) { return /Tambaram City/.test(b.label); }, 1);
    bodyOptions(sa, cmp.a); bodyOptions(sb, cmp.b);
    sa.addEventListener("change", function () { cmp.a = +sa.value; drawCompare(); });
    sb.addEventListener("change", function () { cmp.b = +sb.value; drawCompare(); });
  }



  /* ---------- 16. ward map (Chennai) ---------- */

  var wm = null, wmMod = null, wmMetric = "line";
  function drawMap() {
    var host = document.getElementById("oc-map");
    if (!host || !COL || !COL.ward_stats) return;
    var card = host.closest(".oc-tile");
    var isCoc = state.org === "Corporation of Chennai";
    if (card) card.style.display = isCoc ? "" : "none";
    if (!isCoc) return;
    if (wm) { wm.refresh({ keep: inPeriod }); return; }
    if (drawMap.loading) return;
    drawMap.loading = true;
    var v = (document.querySelector('script[src*="orgcharts.js"]') || {}).src || "";
    v = v.indexOf("?") >= 0 ? v.slice(v.indexOf("?")) : "";
    import("/static/wardmap.js" + v).then(function (mod) {
      wmMod = mod;
      wm = new mod.WardMap(host, { rows: COL.ward_stats, metric: wmMetric, keep: inPeriod });
      document.getElementById("oc-map-legend").innerHTML = mod.legendHtml(wmMetric);
    }).catch(function () {
      host.innerHTML = '<p class="db-sub">The map needs WebGL.</p>';
    });
  }
  var mc = document.getElementById("oc-map-controls");
  if (mc) mc.addEventListener("click", function (e) {
    var b = e.target.closest ? e.target.closest("[data-metric]") : null;
    if (!b || !wm) return;
    wmMetric = b.getAttribute("data-metric");
    mc.querySelectorAll("[data-metric]").forEach(function (x) { x.classList.toggle("is-on", x === b); });
    wm.refresh({ metric: wmMetric, keep: inPeriod });
    document.getElementById("oc-map-legend").innerHTML = wmMod.legendHtml(wmMetric);
  });

  /* ---------- 14. same-day ward batches (Chennai) ---------- */

  var wardPick = 0;
  function wardGrid(b) {
    // Rows as tall as their wrapped street name; some titles list six streets.
    var firms = b.firms.slice(0, 10), rows = b.tenders, LH = 13;
    var lw = 220, cw = 74, top = 170, W = Math.max(560, lw + firms.length * cw + 130);
    function wrapL(str) {
      var lines = [""];
      String(str || "").split(/\s+/).forEach(function (w) {
        var cur = lines[lines.length - 1];
        if (cur && (cur + " " + w).length > 30) lines.push(w);
        else lines[lines.length - 1] = cur ? cur + " " + w : w;
      });
      return lines;
    }
    var heights = rows.map(function (r) { return Math.max(38, wrapL(r.street).length * LH + 12); });
    var ys = [], acc = top;
    heights.forEach(function (h) { ys.push(acc); acc += h; });
    var H = acc + 20;
    var s = svgOpen(W, H, "Every bid on every road cut in Ward " + b.ward);
    firms.forEach(function (f, j) {
      var x = lw + j * cw + cw / 2;
      s += '<text x="' + x + '" y="' + (top - 10) + '" fill="' + T.muted + '" font-size="11" ' +
        'font-family="system-ui,-apple-system,sans-serif" transform="rotate(-38 ' + x + " " +
        (top - 10) + ')">' + esc(firmName(f)) + "</text>";
    });
    rows.forEach(function (r, i) {
      var y = ys[i], rh = heights[i], lines = wrapL(r.street);
      var ty = y + rh / 2 - ((lines.length - 1) * LH) / 2 + 4;
      lines.forEach(function (l, k) {
        s += '<a href="/tender/' + esc(r.tender_id) + '">' +
          txt(lw - 10, ty + k * LH, l, T.text, 11.5, null, "end") + "</a>";
      });
      var best = -99;
      r.bids.forEach(function (x) { if (x.pct != null && x.pct > best) best = x.pct; });
      var cy = y + rh / 2 - 16;
      firms.forEach(function (f, j) {
        var bid = null;
        r.bids.forEach(function (x) { if (x.bidder === f) bid = x; });
        var x = lw + j * cw;
        if (!bid) {
          s += '<rect x="' + (x + 3) + '" y="' + cy + '" width="' + (cw - 6) + '" height="32" rx="5" ' +
            'fill="none" stroke="' + T.lineSoft + '" stroke-dasharray="2 3"/>';
          return;
        }
        var p = bid.pct, line5 = Math.abs(p - 4.99) <= 0.02,
            line15 = Math.abs(p - 14.99) <= 0.02 || Math.abs(p - 15) <= 0.02;
        var col = line5 ? series(5) : line15 ? series(2) : series(1);
        var win = Math.abs(p - best) < 0.005;
        s += '<rect x="' + (x + 3) + '" y="' + cy + '" width="' + (cw - 6) + '" height="32" rx="5" fill="' + col + '"' +
          (win ? ' stroke="' + T.text + '" stroke-width="2"' : "") + "><title>" + esc(firmName(f)) + ", " +
          esc(r.street) + ": " + p.toFixed(2) + "% below" + (win ? " (lowest)" : "") + "</title></rect>" +
          txt(x + cw / 2, cy + 20, p.toFixed(2) + "%", T.panel, 11, 650, "middle");
      });
    });
    s += "</svg>";
    return chartShell("wards", "Same-day road-cut batches, ward by ward",
      [{ label: "exactly 4.99% below", color: series(5) },
       { label: "14.99% or 15% below", color: series(2) },
       { label: "any other price", color: series(1) }], s, true);
  }

  function drawWards() {
    var host = document.getElementById("oc-wards");
    if (!host) return;
    var wb = COL && COL.ward_batches;
    if (!wb || state.org !== "Corporation of Chennai") {
      host.innerHTML = '<p class="db-sub">Ward batches are read from Corporation of Chennai ' +
        "road-cut titles. Select the Corporation to see them.</p>";
      return;
    }
    var shown = wb.shown.filter(inPeriod);
    if (!shown.length) { host.innerHTML = empty(); return; }
    if (wardPick >= shown.length) wardPick = 0;
    var b = shown[wardPick];
    var chips = '<div class="bl-chips" role="tablist">' + shown.map(function (x, i) {
      return '<button type="button" role="tab" class="bl-chip oc-ward-chip' + (i === wardPick ? " is-on" : "") +
        '" data-i="' + i + '">Ward ' + x.ward + " <small>" + esc(x.day) + " · " + x.n +
        " tenders · " + Math.round(100 * x.line / x.bids) + "% on the line</small></button>";
    }).join("") + "</div>";
    var all = wb.all.filter(inPeriod), zero = 0, every = 0;
    all.forEach(function (x) { if (!x.line) zero++; if (x.everywhere >= 2) every++; });
    host.innerHTML = chips + wardGrid(b) + '<p class="db-note">Ward ' + b.ward + ", " + esc(b.office) +
      ", " + esc(b.day) + ": " + b.n + " tenders, " + b.line + " of " + b.bids +
      " bids exactly on the 4.99% or 14.99% line" +
      (b.everywhere.length ? "; bid on every street: " + b.everywhere.map(function (f) {
        return firmLink(f, { org: state.org }); }).join(", ") : "") +
      ". Across all " + fmt(all.length) + " batches in this selection, " + fmt(zero) +
      " have no bid on either line and " + fmt(every) + " have two or more firms bidding on every street.</p>";
  }
  document.addEventListener("click", function (e) {
    var c = e.target.closest ? e.target.closest(".oc-ward-chip") : null;
    if (c) { wardPick = +c.getAttribute("data-i"); drawWards(); }
  });

  /* ---------- 15. the deposit-line slider ---------- */

  function sliderSvg(v) {
    var oi = colIdx();
    var all = [], same = [], H0 = COL ? COL.hist : null;
    if (!H0) return "";
    H0.rows.forEach(function (r) {
      if (r.o !== oi || !inPeriod(r)) return;
      r.all.forEach(function (c, i) { all[i] = (all[i] || 0) + c; });
      r.ident.forEach(function (c, i) { same[i] = (same[i] || 0) + c; });
    });
    var W = 720, H = 270, x0 = 40, x1 = W - 30, yb = 190, lo = 0, hi = 25, max = 1;
    function X(p) { return x0 + (x1 - x0) * (p - lo) / (hi - lo); }
    var bars = [];
    all.forEach(function (c, i) {
      var p = H0.lo + i * H0.step;
      if (p < lo - 0.01 || p > hi + 0.01) return;
      bars.push([p, c || 0, same[i] || 0]); if (c > max) max = c;
    });
    var bw = (x1 - x0) / ((hi - lo) / H0.step + 1);
    var s = svgOpen(W, H, "Where bids sit against the estimate, with a movable quote");
    bars.forEach(function (b) {
      var hA = 140 * b[1] / max, hI = 140 * b[2] / max, x = X(b[0]) - bw / 2;
      s += '<rect x="' + (x + 0.5) + '" y="' + (yb - hA) + '" width="' + Math.max(1, bw - 1) +
        '" height="' + hA + '" fill="' + T.faint + '" opacity=".5"><title>' + b[0] + "% below: " +
        fmt(b[1]) + " bids</title></rect>";
      if (hI) s += '<rect x="' + (x + 0.5) + '" y="' + (yb - hI) + '" width="' + Math.max(1, bw - 1) +
        '" height="' + hI + '" fill="' + series(4) + '"><title>' + b[0] + "% below: " + fmt(b[2]) +
        " bids identical to another firm's</title></rect>";
    });
    [0, 5, 10, 15, 20, 25].forEach(function (p) {
      s += txt(X(p), yb + 18, p + "%", T.faint, 11, null, "middle");
    });
    s += txt((x0 + x1) / 2, yb + 40, "quoted below the department's estimate", T.faint, 11, null, "middle");
    if (state.org === "Corporation of Chennai") {
      [5, 15].forEach(function (p) {
        s += '<line x1="' + X(p) + '" y1="34" x2="' + X(p) + '" y2="' + yb + '" stroke="' + series(2) +
          '" stroke-dasharray="4 3"/>';
      });
    }
    var x = X(v);
    s += '<line x1="' + x + '" y1="26" x2="' + x + '" y2="' + yb + '" stroke="' + series(0) + '" stroke-width="2.5"/>';
    var tier = state.org !== "Corporation of Chennai" ? "" :
      v <= 5 ? " · no extra deposit" : v <= 15 ? " · extra deposit owed" : " · larger extra deposit owed";
    s += txt(Math.min(Math.max(x, 100), W - 100), 18, "a quote " + v.toFixed(2) + "% below" + tier,
             series(0), 12.5, 650, "middle");
    s += "</svg>";
    return s;
  }
  function drawSlider() {
    var host = document.getElementById("oc-slider");
    if (!host) return;
    var inp = document.getElementById("oc-disc");
    var v = inp ? parseFloat(inp.value) : 4.99;
    host.innerHTML = chartShell("slider", "Where bids sit against the estimate",
      [{ label: "every priced bid", color: T.faint }, { label: "identical to another firm's", color: series(4) }],
      sliderSvg(v), true);
  }
  var discInput = document.getElementById("oc-disc");
  if (discInput) discInput.addEventListener("input", function () {
    var o = document.getElementById("oc-disc-out");
    if (o) o.textContent = parseFloat(discInput.value).toFixed(2) + "%";
    drawSlider(); applyHidden();
  });

  /* ---------- interaction: tooltips, click a year, legend toggles ---------- */

  var tip = document.createElement("div");
  tip.className = "oc-tip";
  tip.setAttribute("role", "tooltip");
  document.body.appendChild(tip);
  // A mark's <title> becomes a styled tooltip: moved into data-tip on first
  // hover so the browser's own (slow, unstyled) tooltip does not also appear.
  document.addEventListener("mouseover", function (e) {
    var el = e.target;
    if (!el.closest || !el.closest(".oc-svg")) { tip.classList.remove("is-on"); return; }
    var holder = el.closest("[data-tip]") || el;
    var ti = holder.querySelector && holder.querySelector(":scope > title");
    if (ti) { holder.setAttribute("data-tip", ti.textContent); ti.remove(); }
    var text = holder.getAttribute && holder.getAttribute("data-tip");
    if (!text) { tip.classList.remove("is-on"); return; }
    tip.textContent = text + (holder.getAttribute("data-year") ? "  ·  click to show " +
      periodLabel(holder.getAttribute("data-year")) : "");
    tip.classList.add("is-on");
  });
  document.addEventListener("mousemove", function (e) {
    if (!tip.classList.contains("is-on")) return;
    var x = Math.min(e.clientX + 14, innerWidth - tip.offsetWidth - 8);
    tip.style.transform = "translate(" + x + "px," + (e.clientY + 16) + "px)";
  });
  document.addEventListener("click", function (e) {
    var yEl = e.target.closest ? e.target.closest(".oc-svg [data-year]") : null;
    if (yEl) {
      var y = yEl.getAttribute("data-year");
      if (periods().indexOf(y) >= 0) {
        state.year = y;
        var ys = document.getElementById("oc-year");
        if (ys) ys.value = y;
        render(true);
      }
      return;
    }
    var lg = e.target.closest ? e.target.closest(".oc-leg") : null;
    if (lg) {
      var id = lg.getAttribute("data-chart"), i = lg.getAttribute("data-i");
      var h = hidden[id] || (hidden[id] = {});
      h[i] = !h[i];
      lg.classList.toggle("is-off", h[i]);
      lg.setAttribute("aria-pressed", h[i] ? "false" : "true");
      applyHidden();
    }
  });
  function applyHidden() {
    Object.keys(hidden).forEach(function (id) {
      var wrap = document.querySelector('.oc-chartwrap[data-chart="' + id + '"]');
      if (!wrap) return;
      wrap.querySelectorAll("[data-s]").forEach(function (n) {
        n.style.opacity = hidden[id][n.getAttribute("data-s")] ? "0.08" : "";
      });
    });
  }

  /* ---------- play the years ---------- */

  var playing = null;
  function playYears(btn) {
    if (playing) { clearInterval(playing); playing = null; btn.textContent = "▶ Play years"; return; }
    var ys = periods(), i = 0, ysel = document.getElementById("oc-year");
    btn.textContent = "■ Stop";
    playing = setInterval(function () {
      if (i >= ys.length) {
        clearInterval(playing); playing = null; btn.textContent = "▶ Play years";
        state.year = "all"; if (ysel) ysel.value = "all"; render(true); return;
      }
      state.year = ys[i++]; if (ysel) ysel.value = state.year; render(true);
    }, 1400);
  }
  var pb = document.getElementById("oc-play");
  if (pb) pb.addEventListener("click", function () { playYears(pb); });

  /* ---------- Snapshot / Record on every card ---------- */

  function attachBars() {
    if (!window.TNCapture) { setTimeout(attachBars, 300); return; }
    document.querySelectorAll(".oc-tile").forEach(function (tile) {
      if (tile.querySelector(".cap-bar") || tile.querySelector("#oc-article")) return;
      var title = (tile.querySelector("h2") || {}).textContent || "";
      var sub = tile.querySelector(".db-sub");
      var keep = null;
      window.TNCapture.attachBar(tile, {
        name: "tenders-" + title.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, ""),
        getSources: function () {
          var out = Array.prototype.slice.call(tile.querySelectorAll("svg.oc-svg"));
          // The ward map is a WebGL canvas, kept readable for capture.
          if (wm && tile.querySelector("#oc-map")) out.push(wm.canvas());
          return out;
        },
        meta: function () {
          var first = tile.querySelector(".oc-chartwrap");
          var ch = first ? charts[first.getAttribute("data-chart")] : null;
          return {
            kicker: "Competition & contractors · " + orgName(state.org),
            title: title.replace(/\s+/g, " ").trim(),
            subtitle: sub ? sub.textContent.replace(/\s+/g, " ").trim() : "",
            legend: ch ? ch.items : [],
            year: periodLabel(state.year),
            source: SOURCE
          };
        },
        // A recording plays the card through every year, a second each.
        frames: Math.min(30 * 30, periods().length * 30),
        onFrame: function (i) {
          if (keep == null) keep = state.year;
          var y = periods()[Math.min(periods().length - 1, Math.floor(i / 30))];
          if (y !== state.year) { state.year = y; render(false); applyHidden(); }
          return Promise.resolve();
        },
        after: function () {
          if (keep != null) { state.year = keep; keep = null; render(false); applyHidden(); }
        }
      });
    });
  }

  controls();
  compareControls();
  render(false);
  attachBars();

  var mq = matchMedia("(prefers-color-scheme: dark)");
  function rethemed() {
    render(false);
    if (wm) { wm.retheme(); document.getElementById("oc-map-legend").innerHTML = wmMod.legendHtml(wmMetric); }
  }
  if (mq.addEventListener) mq.addEventListener("change", rethemed);
  // The site toggle sets data-theme; charts are redrawn in the new colours.
  new MutationObserver(rethemed).observe(document.documentElement,
    { attributes: true, attributeFilter: ["data-theme"] });
})();
