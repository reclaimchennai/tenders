/* Organisation / bidder / tender-shape charts for /db.
 *
 * All the data is embedded in the page as JSON (see procurement_org.build) and
 * every control filters it in the browser. The queries behind it take ~46s
 * against 725k tenders and 1.24M bid rows, so a round trip per click is not an
 * option; a 400 KB payload once per cache period is.
 *
 * Series colours step in lightness as well as hue, and every series is also
 * named in a legend and — where it fits — labelled directly on the mark, so
 * identity never rests on colour alone. That is the accessibility floor for
 * colour-vision deficiency, and it matters more than usual here because the
 * palette could not be machine-checked when this was written.
 */
(function () {
  "use strict";

  var el = document.getElementById("orgdb-data");
  if (!el) return;
  var DATA;
  try { DATA = JSON.parse(el.textContent); } catch (e) { return; }

  var DARK = matchMedia("(prefers-color-scheme: dark)");
  function series(i) {
    var light = ["#1d4ed8", "#0d9488", "#b45309", "#7e22ce", "#be123c", "#475569"];
    var dark  = ["#60a5fa", "#2dd4bf", "#fbbf24", "#c084fc", "#fb7185", "#94a3b8"];
    var isDark = document.documentElement.dataset.theme === "dark" ||
      (document.documentElement.dataset.theme !== "light" && DARK.matches);
    return (isDark ? dark : light)[i % 6];
  }

  // Corporation of Chennai by default: it is the department this archive was
  // built to watch, and it lands the reader on a chart that means something
  // rather than on whichever department happens to publish the most.
  function defaultOrg() {
    var want = "Corporation of Chennai";
    for (var i = 0; i < DATA.orgs.length; i++) {
      if (DATA.orgs[i] === want) return DATA.orgs[i];
    }
    return DATA.orgs[0] || "";
  }
  var state = { year: "all", org: defaultOrg() };

  function fmt(n) { return (n || 0).toLocaleString("en-IN"); }
  function esc(s) {
    return String(s === null || s === undefined ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }
  // Kept in step with procurement.ORG_FULL_NAMES. Bare initialisms like "MAWS"
  // are the portal's own labels and mean nothing outside Tamil Nadu.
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
    "Directorate of Technical Education":
      "Directorate of Technical Education (DoTE)",
    "Tamilnadu Newsprint and Papers Limited":
      "Tamil Nadu Newsprint and Papers Limited (TNPL)",
    "Department of Sugar": "Department of Sugar",
    "Highways": "Highways Department"
  };
  function orgName(s) { return ORG_FULL[s] || s; }
  /* ---------- firm names, for display only ----------
   *
   * The portal's bidder field is free text and arrives in every shape:
   * "KSKENGINEERS", "solanki electricals", "ASIAN TRADING COMPANY,",
   * "N.shajahan engineering works", "P.RADHA KRISHNAN(INDIVIDUAL)".
   *
   * Cleaned for reading ONLY. The stored value is never touched, and every
   * rendered name carries the raw string in its title and links to a search
   * for that exact raw string, so the row a reader sees can always be traced
   * back to what the portal actually published. Two firms that differ only by
   * punctuation stay two firms here, because merging them would be a claim
   * about identity this cleanup has no business making.
   */
  var FIRM_WORDS = ["ENGINEERS", "ENGINEERING", "ENTERPRISES", "ENTERPRISE",
    "CONSTRUCTIONS", "CONSTRUCTION", "CONTRACTORS", "CONTRACTOR", "ASSOCIATES",
    "INDUSTRIES", "CORPORATION", "ELECTRICALS", "ELECTRICAL", "AGENCIES",
    "TRADERS", "TRADING", "COMPANY", "BUILDERS", "SERVICES", "SYSTEMS",
    "PRODUCTS", "SUPPLIERS", "STORES", "WORKS", "INFRA", "AGENCY"];

  function splitGlued(word) {
    // Only splits where a known business word is glued to the end, which is
    // the shape that actually occurs ("KSKENGINEERS"). No general word
    // segmentation — guessing at "srivinayaga" would invent a reading.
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
    // Keep initialisms as they are: short, or no vowel (KSK, RVS, SRM).
    if (bare.length <= 3 && bare === bare.toUpperCase()) return w.toUpperCase();
    if (bare.length <= 5 && bare === bare.toUpperCase() && !/[AEIOU]/.test(bare)) {
      return w.toUpperCase();
    }
    // Capitalise the first *letter*, not the first character: "(INDIVIDUAL)"
    // must become "(Individual)", not "(individual)".
    var lower = w.toLowerCase();
    return lower.replace(/[a-z]/, function (ch) { return ch.toUpperCase(); });
  }

  function firmName(raw) {
    var t = String(raw || "").trim();
    if (!t) return "";
    t = t.replace(/[,;.\s]+$/, "");              // trailing punctuation
    t = t.replace(/\s+/g, " ");
    t = t.replace(/\(\s*/g, " (").replace(/\s*\)/g, ")");   // space before "("
    t = t.replace(/\.(?=[A-Za-z])/g, ". ");      // "N.shajahan" -> "N. shajahan"
    var parts = [];
    t.split(" ").forEach(function (w) {
      splitGlued(w).forEach(function (piece) { if (piece) parts.push(piece); });
    });
    return parts.map(capWord).join(" ").replace(/\( /g, "(").trim();
  }

  function firmCell(raw) {
    // The link is the relational thread back to the unmodified record.
    return '<a class="oc-firm" href="/browse?q=' + encodeURIComponent(raw) +
      '" title="As published: ' + esc(raw) + '">' + esc(firmName(raw)) + "</a>";
  }

  function pretty(s) {
    // Office names carry trailing ",CoC"-style tags and stray commas.
    return String(s || "").replace(/\s*,\s*CoC\s*$/i, "").replace(/\s+/g, " ").trim();
  }

  /* ---------- generic svg helpers ---------- */

  function svgEl(w, h, label) {
    return '<svg viewBox="0 0 ' + w + ' ' + h + '" role="img" aria-label="' +
      esc(label) + '" class="oc-svg">';
  }
  function axisY(x0, x1, yTop, yBase, max, ticks) {
    var out = "", i, v, y;
    for (i = 0; i <= ticks; i++) {
      v = max * i / ticks;
      y = yBase - (yBase - yTop) * (i / ticks);
      out += '<line x1="' + x0 + '" y1="' + y + '" x2="' + x1 + '" y2="' + y +
        '" class="oc-grid"/>';
      out += '<text x="' + (x0 - 8) + '" y="' + (y + 4) +
        '" text-anchor="end" class="oc-tick">' + fmt(Math.round(v)) + "</text>";
    }
    return out;
  }

  /* ---------- 1. department volume, stacked by office ---------- */

  function drawUnits() {
    var host = document.getElementById("oc-units");
    var years = DATA.years.slice().sort();
    var rows = DATA.units.filter(function (u) { return u.org === state.org; });
    if (!rows.length) { host.innerHTML = '<p class="db-sub">No office breakdown recorded.</p>'; return; }

    // Rank offices by total across all years so colours stay put as the reader
    // moves between years — colour follows the office, never its rank in the
    // year being viewed.
    var totals = {};
    rows.forEach(function (r) { totals[r.unit] = (totals[r.unit] || 0) + r.n; });
    var units = Object.keys(totals).sort(function (a, b) { return totals[b] - totals[a]; });
    var named = units.slice(0, 5);
    var useOther = units.length > 5;
    var idx = {}; named.forEach(function (u, i) { idx[u] = i; });

    var byYear = {};
    years.forEach(function (y) { byYear[y] = {}; });
    rows.forEach(function (r) {
      if (!byYear[r.year]) return;
      var k = idx[r.unit] === undefined ? "__other" : r.unit;
      byYear[r.year][k] = (byYear[r.year][k] || 0) + r.n;
    });

    var max = 0;
    years.forEach(function (y) {
      var t = 0;
      Object.keys(byYear[y]).forEach(function (k) { t += byYear[y][k]; });
      if (t > max) max = t;
    });
    if (!max) { host.innerHTML = '<p class="db-sub">No office breakdown recorded.</p>'; return; }

    var W = 720, H = 300, x0 = 60, yTop = 20, yBase = 240;
    var band = (W - x0 - 16) / years.length, bw = Math.min(54, band * 0.6);
    var s = svgEl(W, H, "Tenders published per year by " + orgName(state.org) +
      ", stacked by office");
    s += axisY(x0, W - 8, yTop, yBase, max, 4);

    years.forEach(function (y, i) {
      var cx = x0 + band * i + band / 2, acc = 0, total = 0;
      var keys = named.concat(useOther ? ["__other"] : []);
      keys.forEach(function (k, ki) {
        var v = byYear[y][k] || 0;
        if (!v) return;
        var h = (yBase - yTop) * v / max;
        var yy = yBase - acc - h;
        acc += h; total += v;
        // 2px gap between stacked segments so adjacent fills stay separable.
        s += '<rect x="' + (cx - bw / 2) + '" y="' + yy + '" width="' + bw +
          '" height="' + Math.max(1, h - 2) + '" fill="' + series(ki) +
          '"><title>' + esc(pretty(k === "__other" ? "Other offices" : k)) +
          " — " + fmt(v) + " tenders in " + y + "</title></rect>";
      });
      s += '<text x="' + cx + '" y="' + (yBase - acc - 8) +
        '" text-anchor="middle" class="oc-val">' + fmt(total) + "</text>";
      s += '<text x="' + cx + '" y="' + (yBase + 20) +
        '" text-anchor="middle" class="oc-tick">' + y + "</text>";
    });
    s += "</svg>";

    var leg = '<div class="oc-legend">';
    named.forEach(function (u, i) {
      leg += '<span><i class="oc-sw" style="background:' + series(i) + '"></i>' +
        esc(pretty(u)) + "</span>";
    });
    if (useOther) {
      leg += '<span><i class="oc-sw" style="background:' + series(5) +
        '"></i>Other offices</span>';
    }
    leg += "</div>";
    host.innerHTML = leg + '<div class="oc-scroll">' + s + "</div>";
  }

  /* ---------- 2. published vs bid-covered vs awarded ---------- */

  function drawProfile() {
    var host = document.getElementById("oc-profile");
    var years = DATA.years.slice().sort();
    var rows = DATA.profile.filter(function (p) { return p.org === state.org; });
    var by = {}; rows.forEach(function (r) { by[r.year] = r; });
    var max = 0;
    rows.forEach(function (r) { if (r.published > max) max = r.published; });
    if (!max) { host.innerHTML = ""; return; }

    var W = 720, H = 300, x0 = 60, yTop = 20, yBase = 240;
    var band = (W - x0 - 16) / years.length, bw = Math.min(18, band * 0.22);
    var s = svgEl(W, H, "Tenders published, covered by bid records, and with a " +
      "recovered award document, per year, for " + orgName(state.org));
    s += axisY(x0, W - 8, yTop, yBase, max, 4);

    years.forEach(function (y, i) {
      var r = by[y] || { published: 0, with_bids: 0, awarded: 0 };
      var cx = x0 + band * i + band / 2;
      [["published", 0], ["with_bids", 1], ["awarded", 2]].forEach(function (pair, k) {
        var v = r[pair[0]] || 0;
        var h = (yBase - yTop) * v / max;
        var x = cx - bw * 1.6 + k * (bw + 3);
        s += '<rect x="' + x + '" y="' + (yBase - h) + '" width="' + bw +
          '" height="' + Math.max(1, h) + '" rx="2" fill="' + series(pair[1]) +
          '"><title>' + pair[0].replace("_", " ") + ": " + fmt(v) +
          " in " + y + "</title></rect>";
      });
      s += '<text x="' + cx + '" y="' + (yBase + 20) +
        '" text-anchor="middle" class="oc-tick">' + y + "</text>";
    });
    s += "</svg>";
    host.innerHTML =
      '<div class="oc-legend">' +
      '<span><i class="oc-sw" style="background:' + series(0) + '"></i>Published</span>' +
      '<span><i class="oc-sw" style="background:' + series(1) + '"></i>Has bid records</span>' +
      '<span><i class="oc-sw" style="background:' + series(2) + '"></i>Award document recovered</span>' +
      "</div><div class=\"oc-scroll\">" + s + "</div>";
  }

  /* ---------- 3. who bids into this department ---------- */

  function drawBidders() {
    var host = document.getElementById("oc-bidders");
    var rows = DATA.bidders.filter(function (b) {
      return b.org === state.org && (state.year === "all" || b.year === state.year);
    });
    if (state.year === "all") {
      var agg = {};
      rows.forEach(function (r) {
        var a = agg[r.bidder] || (agg[r.bidder] = { bidder: r.bidder, bids: 0, wins: 0, fs: 0, fn: 0 });
        a.bids += r.bids; a.wins += r.wins; a.fs += r.avg_field * r.bids; a.fn += r.bids;
      });
      rows = Object.keys(agg).map(function (k) {
        var a = agg[k];
        return { bidder: a.bidder, bids: a.bids, wins: a.wins,
                 win_pct: Math.round(1000 * a.wins / a.bids) / 10,
                 avg_field: Math.round(10 * a.fs / a.fn) / 10 };
      });
    }
    rows.sort(function (a, b) { return b.bids - a.bids; });
    rows = rows.slice(0, 15);
    if (!rows.length) { host.innerHTML = '<p class="db-sub">No contested bids recorded for this selection.</p>'; return; }

    var max = rows[0].bids;
    var s = '<table class="kv db-table oc-table"><thead><tr>' +
      "<th>Bidder</th><th>Contested bids</th><th class=\"num\">Bids</th>" +
      "<th class=\"num\">Wins</th><th class=\"num\">Win rate</th>" +
      "<th class=\"num\">Avg field</th></tr></thead><tbody>";
    rows.forEach(function (r) {
      var w = Math.round(100 * r.bids / max);
      s += "<tr><td>" + firmCell(r.bidder) + "</td>" +
        '<td class="oc-bar"><i style="width:' + w + "%;background:" + series(0) +
        '"></i></td>' +
        '<td class="num">' + fmt(r.bids) + "</td>" +
        '<td class="num">' + fmt(r.wins) + "</td>" +
        '<td class="num"><b>' + r.win_pct + "%</b></td>" +
        '<td class="num">' + r.avg_field + "</td></tr>";
    });
    s += "</tbody></table>";
    host.innerHTML = s;
  }

  /* ---------- 4. what kinds of tender ---------- */

  function drawChars() {
    var host = document.getElementById("oc-chars");
    var blocks = [["category", "Category"], ["type", "Tender type"],
                  ["product", "Work / product category"]];
    var out = "";
    blocks.forEach(function (blk) {
      var rows = DATA.characteristics[blk[0]].filter(function (r) {
        return state.year === "all" || r.year === state.year;
      });
      var agg = {};
      rows.forEach(function (r) { agg[r.value] = (agg[r.value] || 0) + r.n; });
      var keys = Object.keys(agg).sort(function (a, b) { return agg[b] - agg[a]; }).slice(0, 8);
      if (!keys.length) return;
      var max = agg[keys[0]], total = 0;
      Object.keys(agg).forEach(function (k) { total += agg[k]; });
      out += '<div class="oc-chars-block"><h3>' + blk[1] + "</h3><table class=\"kv db-table oc-table\"><tbody>";
      keys.forEach(function (k, i) {
        out += "<tr><td>" + esc(k) + "</td>" +
          '<td class="oc-bar"><i style="width:' + Math.round(100 * agg[k] / max) +
          "%;background:" + series(i % 6) + '"></i></td>' +
          '<td class="num">' + fmt(agg[k]) + "</td>" +
          '<td class="num oc-pct">' + (Math.round(1000 * agg[k] / total) / 10) + "%</td></tr>";
      });
      out += "</tbody></table></div>";
    });
    host.innerHTML = out;
  }

  /* ---------- 5. win rates & repeat pairs, year-aware ---------- */

  function drawWins() {
    var host = document.getElementById("oc-wins");
    var rows = DATA.win_rates.filter(function (r) {
      return state.year === "all" || r.year === state.year;
    });
    if (state.year === "all") {
      var agg = {};
      rows.forEach(function (r) {
        var a = agg[r.bidder] || (agg[r.bidder] = { bidder: r.bidder, bids: 0, wins: 0, fs: 0 });
        a.bids += r.bids; a.wins += r.wins; a.fs += r.avg_field * r.bids;
      });
      rows = Object.keys(agg).map(function (k) {
        var a = agg[k];
        return { bidder: a.bidder, bids: a.bids, wins: a.wins,
                 win_pct: Math.round(1000 * a.wins / a.bids) / 10,
                 avg_field: Math.round(10 * a.fs / a.bids) / 10 };
      });
    }
    rows.sort(function (a, b) { return b.win_pct - a.win_pct; });
    rows = rows.slice(0, 15);
    var s = '<table class="kv db-table oc-table"><thead><tr><th>Bidder</th>' +
      '<th class="num">Contested bids</th><th class="num">Firsts</th>' +
      '<th class="num">Win rate</th><th class="num">Avg field</th></tr></thead><tbody>';
    rows.forEach(function (r) {
      s += "<tr><td>" + firmCell(r.bidder) + "</td>" +
        '<td class="num">' + fmt(r.bids) + "</td>" +
        '<td class="num">' + fmt(r.wins) + "</td>" +
        '<td class="num"><b>' + r.win_pct + "%</b></td>" +
        '<td class="num">' + r.avg_field + "</td></tr>";
    });
    s += "</tbody></table>";
    host.innerHTML = rows.length ? s :
      '<p class="db-sub">No firm entered 25 contested tenders in this year.</p>';
  }

  function drawPairs() {
    var host = document.getElementById("oc-pairs");
    var rows = DATA.pairs.filter(function (r) {
      return state.year === "all" || r.year === state.year;
    });
    if (state.year === "all") {
      var agg = {};
      rows.forEach(function (r) {
        var k = r.a + " " + r.b;
        agg[k] = (agg[k] || 0) + r.shared;
      });
      rows = Object.keys(agg).map(function (k) {
        var p = k.split(" ");
        return { a: p[0], b: p[1], shared: agg[k] };
      });
    }
    rows.sort(function (x, y) { return y.shared - x.shared; });
    rows = rows.slice(0, 15);
    var s = '<table class="kv db-table oc-table"><thead><tr><th>Firm</th>' +
      "<th>Firm</th><th class=\"num\">Tenders shared</th></tr></thead><tbody>";
    rows.forEach(function (r) {
      s += "<tr><td>" + firmCell(r.a) + "</td><td>" + firmCell(r.b) + "</td>" +
        '<td class="num"><b>' + fmt(r.shared) + "</b></td></tr>";
    });
    s += "</tbody></table>";
    host.innerHTML = rows.length ? s :
      '<p class="db-sub">No pair shared 10 or more tenders in this year.</p>';
  }

  /* ---------- controls ---------- */

  function render() {
    drawUnits(); drawProfile(); drawBidders(); drawChars(); drawWins(); drawPairs();
    ["oc-org-title", "oc-org-title2"].forEach(function (id) {
      var t = document.getElementById(id);
      if (t) t.textContent = orgName(state.org);
    });
    var y = document.getElementById("oc-year-title");
    if (y) y.textContent = state.year === "all" ? "all years" : state.year;
  }

  function buildControls() {
    var ys = document.getElementById("oc-year");
    var os = document.getElementById("oc-org");
    if (ys) {
      var opts = '<option value="all">All years</option>';
      DATA.years.forEach(function (y) { opts += '<option value="' + y + '">' + y + "</option>"; });
      ys.innerHTML = opts;
      ys.value = state.year;
      ys.addEventListener("change", function () { state.year = ys.value; render(); });
    }
    if (os) {
      os.innerHTML = DATA.orgs.map(function (o) {
        return '<option value="' + esc(o) + '">' + esc(orgName(o)) + "</option>";
      }).join("");
      os.value = state.org;
      os.addEventListener("change", function () { state.org = os.value; render(); });
    }
  }

  buildControls();
  render();
  if (DARK.addEventListener) DARK.addEventListener("change", render);
})();
