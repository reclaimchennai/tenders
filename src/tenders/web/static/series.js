/* Recurring purchases: one item's price, year after year.
 *
 * Renders into every .series-box on the page. A box with data-selector="1"
 * (on /db) gets a searchable list of every series; a box with
 * data-series-id (on a tender page) shows that series with its own year
 * marked (data-highlight).
 *
 * Three kinds of number, drawn so they can never be mistaken for each other:
 *   L1 bid      solid line, one colour per item: the lowest bid on the
 *               portal's comparative chart, tax included;
 *   fixed price dashed line, diamonds: what the department agreed to pay,
 *               from its purchase order (curated series only);
 *   reported    grey dotted line, hollow points: figures from outside the
 *               portal, with their source stated under the chart.
 *
 * Colours are literal hex resolved at render time, never var(--token): an
 * exported SVG carries no stylesheet. Legend data is structured for the same
 * reason (CLAUDE.md).
 */
(function () {
  "use strict";

  var boxes = document.querySelectorAll(".series-box");
  if (!boxes.length) return;

  function isDark() {
    var t = document.documentElement.dataset.theme;
    if (t === "dark") return true;
    if (t === "light") return false;
    return matchMedia("(prefers-color-scheme: dark)").matches;
  }
  var T;
  function readTheme() {
    var dark = isDark();
    T = {
      text: dark ? "#e8eaed" : "#16202e",
      muted: dark ? "#9aa3b4" : "#566174",
      faint: dark ? "#6b7382" : "#8590a1",
      line: dark ? "#2a2f3b" : "#d8dee7",
      lineSoft: dark ? "#21262f" : "#e6eaf0",
      panel: dark ? "#151821" : "#ffffff",
      band: dark ? "rgba(91,140,255,0.13)" : "rgba(29,78,216,0.08)",
      ext: dark ? "#94a3b8" : "#64748b",
      series: dark ? ["#60a5fa", "#fb7185", "#2dd4bf", "#fbbf24", "#c084fc"]
                   : ["#1d4ed8", "#be123c", "#0d9488", "#b45309", "#7e22ce"]
    };
  }
  readTheme();

  function esc(s) {
    return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;")
      .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }
  function inr(n, dec) {
    if (n == null) return "";
    return "Rs " + Number(n).toLocaleString("en-IN", {
      minimumFractionDigits: dec ? 2 : 0, maximumFractionDigits: dec ? 2 : 0 });
  }
  function inrShort(n) {
    if (n >= 1e7) return "Rs " + (n / 1e7).toLocaleString("en-IN", { maximumFractionDigits: 2 }) + " cr";
    if (n >= 1e5) return "Rs " + (n / 1e5).toLocaleString("en-IN", { maximumFractionDigits: 2 }) + " lakh";
    return "Rs " + Math.round(n).toLocaleString("en-IN");
  }
  function fyLabel(fy) { return fy + "-" + String((fy + 1) % 100).padStart(2, "0"); }
  function niceStep(raw) {
    var p = Math.pow(10, Math.floor(Math.log10(raw))), f = raw / p;
    return (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * p;
  }
  function niceMax(max, ticks) {
    if (!(max > 0)) return { max: 1, step: 1 };
    var step = niceStep(max / ticks);
    return { max: Math.ceil(max / step) * step, step: step };
  }
  function pct(a, b) {
    if (!a || !b) return null;
    return Math.round(1000 * (a - b) / b) / 10;
  }

  /* ---------- the data, as lines ---------- */

  function lines(d, showExt) {
    var out = [], defs = d.item_defs || [];
    var anyItems = d.years.some(function (y) { return Object.keys(y.items).length; });
    defs.forEach(function (def, i) {
      var col = T.series[i % T.series.length];
      var brk = d.breaks || {};
      var firstBreak = Object.keys(brk).map(Number).sort()[0];
      var bidAll = d.years.map(function (y) {
        var it = y.items[def.key];
        return it && it.l1 && it.l1.rate_with_tax != null ? {
          fy: y.fy, x: y.x, v: it.l1.rate_with_tax, tender: y.tender_id,
          tip: (def.label || def.key) + ", " + fyLabel(y.fy) + ": L1 bid " +
            inr(it.l1.rate_with_tax, true) + " (" + it.l1.bidder + ")" } : null;
      }).filter(Boolean);
      // A year where the item changed (d.breaks) starts its own line: a set
      // with a helmet is not the bicycle alone, and one line would draw a rise.
      var bid = bidAll.filter(function (p) { return !firstBreak || p.fy < firstBreak; });
      var bidNew = bidAll.filter(function (p) { return firstBreak && p.fy >= firstBreak; });
      if (bid.length) out.push({ label: (def.label || def.key) + ": lowest bid", color: col,
                                 dash: "", marker: "dot", pts: bid });
      if (bidNew.length) out.push({ label: (def.label || def.key) + ": lowest bid, new item from " +
                                      fyLabel(firstBreak), color: col, dash: "2 3", marker: "dot", pts: bidNew });
      var fin = (d.points || []).filter(function (p) { return p.item === def.key; })
        .map(function (p) {
          return { fy: p.fy, v: p.value, tender: p.tender_id, doc: p.doc_id,
                   tip: (def.label || def.key) + ", " + fyLabel(p.fy) + ": fixed price " +
                     inr(p.value) + " (" + (p.source || "purchase order") + ")" };
        });
      if (fin.length) out.push({ label: (def.label || def.key) + ": price fixed after negotiation",
                                 color: col, dash: "6 4", marker: "diamond", pts: fin });
    });
    if (!anyItems) {
      var tot = d.years.filter(function (y) { return y.l1_value; }).map(function (y) {
        return { fy: y.fy, x: y.x, v: y.l1_value, tender: y.tender_id,
                 tip: fyLabel(y.fy) + ": lowest bid " + inrShort(y.l1_value) };
      });
      if (tot.length) out.push({ label: "Lowest bid, whole tender (quantities may differ)",
                                 color: T.series[0], dash: "", marker: "dot", pts: tot });
    }
    if (showExt && d.external) {
      out.push({ label: d.external.label + " (reported, not from the portal)", color: T.ext,
                 dash: "2 4", marker: "ring", ext: true,
                 pts: d.external.rows.map(function (r) {
                   return { fy: r.fy, v: r.avg, tip: r.year + ": reported average " + inr(r.avg) +
                     " (" + inrShort(r.cost_cr * 1e7) + " / " + r.qty.toLocaleString("en-IN") + ")" };
                 }) });
    }
    return out;
  }

  /* ---------- chart ---------- */

  function chart(box, d, opts) {
    var host = box.querySelector(".series-chart");
    var W = Math.max(300, Math.min(host.clientWidth || 640, 960));
    var narrow = W < 520;
    var H = narrow ? 250 : 300;
    // R leaves room for the last year label, centred on the last point.
    var L = narrow ? 58 : 72, R = narrow ? 18 : 34, TOP = 16, B = 34;
    var ls = lines(d, opts.showExt);
    var all = [];
    ls.forEach(function (l) { l.pts.forEach(function (p) { all.push(p); }); });
    if (!all.length) {
      host.innerHTML = '<p class="empty">No prices on record for this purchase yet: the ' +
        "comparative charts for its tenders have not been read.</p>";
      return null;
    }
    var fys = all.map(function (p) { return p.fy; });
    var x0 = Math.min.apply(null, fys), x1 = Math.max.apply(null, fys);
    if (x0 === x1) { x0 -= 1; x1 += 1; }
    // Room for same-year tenders spread either side of their year.
    if (all.some(function (p) { return p.x != null && p.x !== p.fy; })) { x0 -= 0.35; x1 += 0.35; }
    var nm = niceMax(Math.max.apply(null, all.map(function (p) { return p.v; })), 5);
    var X = function (fy) { return L + (W - L - R) * (fy - x0) / (x1 - x0); };
    var Y = function (v) { return TOP + (H - TOP - B) * (1 - v / nm.max); };
    var s = '<svg class="series-svg" viewBox="0 0 ' + W + " " + H + '" width="' + W +
      '" height="' + H + '" role="img" aria-label="' + esc(d.label) + ': price by year">';
    s += '<rect width="' + W + '" height="' + H + '" fill="' + T.panel + '"/>';
    if (opts.highlight) {
      var hy = d.years.filter(function (y) { return y.tender_id === opts.highlight; })[0];
      if (hy) s += '<rect x="' + (X(hy.fy) - 14) + '" y="' + TOP + '" width="28" height="' +
        (H - TOP - B) + '" fill="' + T.band + '"/>';
    }
    for (var v = 0; v <= nm.max + 1e-9; v += nm.step) {
      var y = Y(v);
      s += '<line x1="' + L + '" x2="' + (W - R) + '" y1="' + y + '" y2="' + y +
        '" stroke="' + T.lineSoft + '"/>';
      s += '<text x="' + (L - 8) + '" y="' + (y + 4) + '" text-anchor="end" font-size="11" fill="' +
        T.faint + '">' + esc(nm.max >= 1e5 ? inrShort(v) : Math.round(v).toLocaleString("en-IN")) + "</text>";
    }
    var span = x1 - x0, every = span > 12 ? (narrow ? 4 : 2) : (narrow && span > 6 ? 2 : 1);
    for (var fy = Math.ceil(x0); fy <= x1; fy++) {
      if ((fy - Math.ceil(x0)) % every) continue;
      s += '<text x="' + X(fy) + '" y="' + (H - 12) + '" text-anchor="middle" font-size="11" fill="' +
        T.muted + '">' + (narrow ? "'" + String(fy % 100).padStart(2, "0") : fyLabel(fy)) + "</text>";
    }
    ls.forEach(function (l) {
      var px = function (p) { return X(p.x != null ? p.x : p.fy); };
      var pts = l.pts.slice().sort(function (a, b) {
        return (a.x != null ? a.x : a.fy) - (b.x != null ? b.x : b.fy); });
      s += '<polyline fill="none" stroke="' + l.color + '" stroke-width="' + (l.ext ? 1.5 : 2.2) +
        '"' + (l.dash ? ' stroke-dasharray="' + l.dash + '"' : "") + ' points="' +
        pts.map(function (p) { return px(p) + "," + Y(p.v); }).join(" ") + '"/>';
      pts.forEach(function (p) {
        var cx = px(p), cy = Y(p.v), m;
        if (l.marker === "diamond") {
          m = '<path d="M' + cx + " " + (cy - 6) + " L" + (cx + 6) + " " + cy + " L" + cx + " " +
            (cy + 6) + " L" + (cx - 6) + " " + cy + 'Z" fill="' + l.color + '" stroke="' + T.panel + '"/>';
        } else if (l.marker === "ring") {
          m = '<circle cx="' + cx + '" cy="' + cy + '" r="3.5" fill="' + T.panel + '" stroke="' +
            l.color + '" stroke-width="1.5"/>';
        } else {
          m = '<circle cx="' + cx + '" cy="' + cy + '" r="4.5" fill="' + l.color + '" stroke="' +
            T.panel + '" stroke-width="1.5"/>';
        }
        var g = "<g><title>" + esc(p.tip) + "</title>" + m + "</g>";
        s += p.tender ? '<a href="/tender/' + encodeURIComponent(p.tender) + '">' + g + "</a>" : g;
      });
    });
    s += "</svg>";
    host.innerHTML = s;
    var leg = box.querySelector(".series-legend");
    leg.innerHTML = ls.map(function (l) {
      return '<span class="sl-item"><svg width="26" height="10" aria-hidden="true"><line x1="0" x2="26" y1="5" y2="5" stroke="' +
        l.color + '" stroke-width="2"' + (l.dash ? ' stroke-dasharray="' + l.dash + '"' : "") +
        "/></svg>" + esc(l.label) + "</span>";
    }).join("");
    return { items: ls.map(function (l) { return { label: l.label, color: l.color }; }) };
  }

  /* ---------- table ---------- */

  function table(box, d, opts) {
    var defs = d.item_defs || [];
    var labelOf = {};
    defs.forEach(function (x) { labelOf[x.key] = x.label || x.key; });
    var qty = {};
    (d.quantities || []).forEach(function (q) { qty[q.fy] = q; });
    var prevL1 = {};
    // Below this width a five-column table puts the notes off-screen and
    // makes every row a screen tall; each year becomes a card instead (a
    // different layout, not a restyled table: CLAUDE.md).
    var cards = (box.clientWidth || 800) < 640;
    var rows = d.years.map(function (y) {
      var cells = [], changes = [];
      Object.keys(y.items).forEach(function (k) {
        var it = y.items[k], l1 = it.l1;
        if (!l1) return;
        var fin = (d.points || []).filter(function (p) { return p.item === k && p.fy === y.fy; })[0];
        var brk = (d.breaks || {})[String(y.fy)];
        var ch = brk ? null : pct(l1.rate_with_tax, prevL1[k]);
        prevL1[k] = l1.rate_with_tax;
        cells.push('<div class="st-item"><b>' + esc(labelOf[k] || it.item) + "</b>: L1 " +
          inr(l1.rate_with_tax, true) + ' <span class="st-sub">(' + esc(l1.bidder) +
          (it.tax_pct != null ? ", tax " + it.tax_pct + "%" : "") + ")</span>" +
          (fin ? '<br><span class="st-fin">Fixed ' + inr(fin.value) +
            (fin.doc_id ? ' <a href="/doc/' + fin.doc_id + '" title="' + esc(fin.quote) + '">' +
              esc(fin.source || "purchase order") + "</a>" : "") +
            "</span>" : "") + "</div>");
        if (ch != null) changes.push('<div class="' + (ch > 0 ? "st-up" : "st-down") + '">' +
          esc(labelOf[k] || k) + " " + (ch > 0 ? "+" : "") + ch + "%</div>");
      });
      if (!cells.length && y.l1_value) cells.push("Lowest bid " + inrShort(y.l1_value));
      if ((d.breaks || {})[String(y.fy)]) changes.push('<div class="st-sub">Not compared: ' +
        esc(d.breaks[String(y.fy)]) + "</div>");
      var q = qty[y.fy];
      var notes = (d.changes[y.tender_id] || []).slice();
      if (q) notes.push((q.partial ? "Ordered (partial count): " : "Ordered: ") +
        q.total.toLocaleString("en-IN") + " " + (q.value ? "for " + inrShort(q.value) + ". " : ". ") + q.basis);
      var notesHtml = notes.length ? "<ul>" + notes.map(function (n) {
        return "<li>" + esc(n) + "</li>"; }).join("") + "</ul>" : "";
      if (cards) {
        return '<article class="st-card' + (y.tender_id === opts.highlight ? " st-this" : "") + '">' +
          '<header><span class="st-year">' + fyLabel(y.fy) + '</span> <a href="/tender/' +
          encodeURIComponent(y.tender_id) + '">' + esc(y.tender_id) + "</a>" +
          '<div class="st-sub">' + esc((y.published || "").slice(0, 10)) +
          (y.n_bidders ? " · " + y.n_bidders + " bidder" + (y.n_bidders > 1 ? "s" : "") : "") +
          (y.cancelled ? " · cancelled" : "") + "</div></header>" +
          (cells.join("") || '<span class="st-sub">Prices not read</span>') +
          (changes.length ? '<div class="st-changes">Change in L1: ' + changes.join("") + "</div>" : "") +
          (notesHtml ? '<div class="st-notes"><b>What changed, and why</b>' + notesHtml + "</div>" : "") +
          "</article>";
      }
      return "<tr" + (y.tender_id === opts.highlight ? ' class="st-this"' : "") + ">" +
        '<td class="st-year">' + fyLabel(y.fy) + "</td>" +
        '<td><a href="/tender/' + encodeURIComponent(y.tender_id) + '">' + esc(y.tender_id) + "</a>" +
        '<div class="st-sub">' + esc((y.published || "").slice(0, 10)) +
        (y.n_bidders ? " · " + y.n_bidders + " bidder" + (y.n_bidders > 1 ? "s" : "") : "") +
        (y.cancelled ? " · cancelled" : "") + "</div></td>" +
        "<td>" + (cells.join("") || '<span class="st-sub">not read</span>') + "</td>" +
        "<td>" + (changes.join("") || '<span class="st-sub">first year</span>') + "</td>" +
        '<td class="st-notes">' + (notes.length ? "<ul>" + notes.map(function (n) {
          return "<li>" + esc(n) + "</li>"; }).join("") + "</ul>" : '<span class="st-sub">none</span>') + "</td></tr>";
    });
    var h = cards ? '<div class="st-cards">' + rows.join("") + "</div>" :
      '<div class="table-scroll"><table class="series-table"><thead><tr><th>Year</th><th>Tender</th>' +
      "<th>Price per item</th><th>Change in L1</th><th>Notes: what changed, and why</th></tr></thead><tbody>" +
      rows.join("") + "</tbody></table></div>";
    if (d.external && opts.showExt) {
      h += '<details class="series-ext"><summary>' + esc(d.external.label) +
        ": reported figures, not from the portal</summary>" +
        '<p class="st-sub">' + esc(d.external.source) + "</p>" +
        '<div class="table-scroll"><table class="series-table series-table-ext"><thead><tr><th>Year</th>' +
        "<th>Bicycles</th><th>Reported cost</th><th>Average</th><th>Check</th></tr></thead><tbody>" +
        d.external.rows.map(function (r) {
          return "<tr><td>" + esc(r.year) + "</td><td>" + r.qty.toLocaleString("en-IN") + "</td><td>" +
            inrShort(r.cost_cr * 1e7) + "</td><td>" + inr(r.avg) + "</td><td>" + esc(r.check || "") + "</td></tr>";
        }).join("") + "</tbody></table></div></details>";
    }
    box.querySelector(".series-table-host").innerHTML = h;
  }

  /* ---------- one box ---------- */

  function render(box, d) {
    var opts = { highlight: box.dataset.highlight || "",
                 showExt: !box.querySelector(".series-ext-toggle") ||
                          box.querySelector(".series-ext-toggle input").checked };
    box.querySelector(".series-title").textContent = d.label;
    box.querySelector(".series-org").textContent = d.org + (d.curated ? "" :
      " · grouped automatically by title; check the tenders before relying on the grouping");
    box.querySelector(".series-note").textContent = d.note || "";
    var tg = box.querySelector(".series-ext-toggle");
    if (tg) tg.hidden = !d.external;
    var c = chart(box, d, opts);
    table(box, d, opts);
    box._last = { d: d, c: c };
    attachCapture(box);
  }

  function attachCapture(box) {
    if (box._cap || !window.TNCapture) return;
    box._cap = true;
    window.TNCapture.attachBar(box.querySelector(".series-figure"), {
      name: "tenders-price-history",
      getSources: function () { return [box.querySelector("svg.series-svg")].filter(Boolean); },
      meta: function () {
        var l = box._last || {};
        return { kicker: "Price over the years", title: (l.d || {}).label || "",
                 subtitle: (l.d || {}).org || "", legend: (l.c || {}).items || [],
                 source: "Source: tenders.reclaimchennai.city, mirror of tntenders.gov.in" };
      }
    });
  }

  function load(box, id) {
    box.setAttribute("aria-busy", "true");
    return fetch("/api/series/" + encodeURIComponent(id))
      .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
      .then(function (d) {
        box.removeAttribute("aria-busy");
        render(box, d);
        if (box.dataset.selector === "1") {
          try { history.replaceState(null, "", "?series=" + encodeURIComponent(id) + "#price-history"); } catch (e) {}
        }
      })
      .catch(function () {
        box.removeAttribute("aria-busy");
        box.querySelector(".series-chart").innerHTML = '<p class="empty">Could not load this series.</p>';
      });
  }

  function selector(box) {
    var sel = box.querySelector(".series-select"), q = box.querySelector(".series-find");
    return fetch("/api/series").then(function (r) { return r.json(); }).then(function (list) {
      function fill(filter) {
        var words = (filter || "").toLowerCase().split(/\s+/).filter(Boolean);
        var cur = sel.value;
        var groups = { c: [], p: [], o: [] };
        list.forEach(function (s) {
          var t = (s.label + " " + s.org).toLowerCase();
          if (words.length && !words.every(function (w) { return t.indexOf(w) >= 0; })) return;
          (s.curated ? groups.c : s.n_priced ? groups.p : groups.o).push(s);
        });
        function opt(s) {
          return '<option value="' + esc(s.series_id) + '">' + esc(s.label.slice(0, 90)) + " · " +
            esc(s.org.split("||").pop().slice(0, 40)) + " · " + s.n_years + " years</option>";
        }
        sel.innerHTML =
          (groups.c.length ? '<optgroup label="Checked by hand">' + groups.c.map(opt).join("") + "</optgroup>" : "") +
          (groups.p.length ? '<optgroup label="With item prices">' + groups.p.map(opt).join("") + "</optgroup>" : "") +
          (groups.o.length ? '<optgroup label="Recurring tenders, bid totals only">' + groups.o.slice(0, 300).map(opt).join("") + "</optgroup>" : "");
        if (cur && sel.querySelector('option[value="' + cur + '"]')) sel.value = cur;
      }
      fill("");
      var want = new URLSearchParams(location.search).get("series") || box.dataset.seriesId ||
        (list[0] && list[0].series_id);
      if (want) sel.value = want;
      q.addEventListener("input", function () { fill(q.value); });
      sel.addEventListener("change", function () { load(box, sel.value); });
      box.querySelector(".series-count").textContent = list.length >= 2000 ?
        "the 2,000 with the longest records" :
        list.length.toLocaleString("en-IN") + " recurring purchases";
      return want ? load(box, sel.value || want) : null;
    });
  }

  boxes.forEach(function (box) {
    var tg = box.querySelector(".series-ext-toggle input");
    if (tg) tg.addEventListener("change", function () { if (box._last) render(box, box._last.d); });
    if (box.dataset.selector === "1") selector(box);
    else if (box.dataset.seriesId) load(box, box.dataset.seriesId);
  });

  function rerender() {
    readTheme();
    boxes.forEach(function (box) { if (box._last) render(box, box._last.d); });
  }
  new MutationObserver(rerender).observe(document.documentElement,
    { attributes: true, attributeFilter: ["data-theme"] });
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", rerender);
  var rt;
  addEventListener("resize", function () { clearTimeout(rt); rt = setTimeout(rerender, 200); });
})();
