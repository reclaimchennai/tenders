/* /db/map: tenders across the Chennai Metropolitan Area (geo.py, web/mapdata.py).
 *
 * Outlines come once from static/geo/cma_units.json; counts per outline and
 * the matched streets come from /api/map/* for the current filters and are
 * applied as feature-state, so changing a year repaints without reloading
 * geometry. Colours are literal hex (no CSS tokens reach WebGL).
 */

const MAPLIBRE_JS = "https://cdn.jsdelivr.net/npm/maplibre-gl@4.7.1/dist/maplibre-gl.js";
const MAPLIBRE_CSS = "https://cdn.jsdelivr.net/npm/maplibre-gl@4.7.1/dist/maplibre-gl.css";
const STYLE_LIGHT = "https://tiles.openfreemap.org/styles/positron";
const STYLE_DARK = "https://tiles.openfreemap.org/styles/dark";
const CMA_BOUNDS = [[79.6, 12.45], [80.4, 13.45]];

const PRECISION_LABEL = {
  building: "building named in the record", street: "street named in the record",
  ward: "ward given in the record", zone: "zone only",
  local_body: "the local body as a whole", pincode: "pincode entered by the department",
};
const RAMP_LIGHT = ["#efe4d6", "#e6c7a6", "#dca47d", "#cf7f5c", "#b95a44", "#933a33"];
const RAMP_DARK = ["#3b302c", "#5c3d33", "#7f4a39", "#a45b42", "#c97352", "#ec9670"];
const STREET_LIGHT = "#2f6bff", STREET_DARK = "#7aa5ff";
const BLDG_LIGHT = "#7b2fa0", BLDG_DARK = "#d6a6f2";
const PRECISIONS = ["building", "street", "ward", "zone", "local_body", "pincode"];

const root = document.getElementById("tender-map");
const $ = (id) => document.getElementById(id);
const state = { from: 0, to: 0, org: "", cat: "", firm: "", metric: "n", sel: null, offset: 0 };
let map, units, meta, counts = { units: {}, zones: {} }, streets = { type: "FeatureCollection", features: [] };
let bldgs = { type: "FeatureCollection", features: [] };
let breaks = [1, 2, 5, 10, 20, 50];
let years = [], unitById = new Map(), places = new Map();
let playing = null, lockMax = null;   // year-by-year playback: one scale for every year
const BODY_SHORT = { gcc: "GCC", tambaram: "Tambaram", avadi: "Avadi" };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function isDark() {
  const t = document.documentElement.dataset.theme;
  if (t === "dark") return true;
  if (t === "light") return false;
  return matchMedia("(prefers-color-scheme: dark)").matches;
}
const ramp = () => (isDark() ? RAMP_DARK : RAMP_LIGHT);

function loadMapLibre() {
  if (window.maplibregl) return Promise.resolve(window.maplibregl);
  return new Promise((res, rej) => {
    const css = document.createElement("link");
    css.rel = "stylesheet"; css.href = MAPLIBRE_CSS; document.head.appendChild(css);
    const s = document.createElement("script");
    s.src = MAPLIBRE_JS; s.onload = () => res(window.maplibregl); s.onerror = rej;
    document.head.appendChild(s);
  });
}

const fmtN = (n) => (n || 0).toLocaleString("en-IN");
function fmtRs(v) {
  if (!v) return "—";
  if (v >= 1e7) return "₹" + (v / 1e7).toLocaleString("en-IN", { maximumFractionDigits: v >= 1e9 ? 0 : 1 }) + " cr";
  if (v >= 1e5) return "₹" + (v / 1e5).toLocaleString("en-IN", { maximumFractionDigits: 1 }) + " L";
  return "₹" + Math.round(v).toLocaleString("en-IN");
}
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));

function query(extra = {}, from = state.from, to = state.to) {
  const p = new URLSearchParams();
  if (from) p.set("year_from", from);
  if (to) p.set("year_to", to);
  if (state.org) p.set("org", state.org);
  if (state.cat) p.set("cat", state.cat);
  if (state.firm) p.set("firm", state.firm);
  Object.entries(extra).forEach(([k, v]) => v != null && v !== "" && p.set(k, v));
  return p.toString();
}

/* Six round breaks (1-2-5 steps) from 1 up to the current maximum, spread
   evenly on a log scale: ward counts run from 1 to over 400, and stopping at
   50 painted every busy ward the same. */
function niceBreaks(max) {
  const series = [];
  for (let e = 0; e < 12; e++) [1, 2, 5].forEach((m) => series.push(m * 10 ** e));
  const top = Math.max(2, max);
  const fit = series.filter((x) => x <= top);
  if (fit.length <= 6) return fit.length >= 2 ? fit : [1, 2];
  const out = [1];
  for (let i = 1; i < 6; i++) {
    const want = Math.exp((Math.log(top) * i) / 6);
    const pick = fit.reduce((a, x) => (Math.abs(Math.log(x / want)) < Math.abs(Math.log(a / want)) ? x : a), fit[0]);
    if (pick > out[out.length - 1]) out.push(pick);
  }
  return out;
}

function fillColor() {
  const R = ramp();
  const v = state.metric === "v" ? ["coalesce", ["feature-state", "v"], 0] : ["coalesce", ["feature-state", "n"], 0];
  const e = ["step", v, isDark() ? "rgba(0,0,0,0)" : "rgba(0,0,0,0)"];
  breaks.forEach((b, i) => e.push(b, R[Math.min(i, R.length - 1)]));
  return e;
}

function setupLayers() {
  const m = map, dark = isDark();
  if (!dark) {
    try {
      m.getStyle().layers.forEach((l) => {
        if (l.type === "background") m.setPaintProperty(l.id, "background-color", "#f9f5ed");
        else if (l.type === "fill" && /water|ocean|sea/i.test(l.id)) m.setPaintProperty(l.id, "fill-color", "#bfe3f2");
      });
    } catch (e) { /* best effort */ }
  }
  m.addSource("units", { type: "geojson", data: units, promoteId: "id" });
  m.addSource("streets", { type: "geojson", data: streets, promoteId: "id" });
  m.addSource("bldgs", { type: "geojson", data: bldgs, promoteId: "id" });
  const line = dark ? "#8a93a6" : "#7d6f62";
  const groups = { wards: "ward", ulb: "ulb_ward", panchayat: "panchayat", pincode: "pincode" };
  Object.entries(groups).forEach(([key, g]) => {
    m.addLayer({ id: `f-${key}`, type: "fill", source: "units", filter: ["==", ["get", "g"], g],
      // Fades as you zoom in, so street names on the base map stay readable.
      paint: { "fill-color": fillColor(), "fill-opacity": ["interpolate", ["linear"], ["zoom"],
                 10, key === "pincode" ? 0.55 : 0.72, 14, 0.25] } });
    m.addLayer({ id: `l-${key}`, type: "line", source: "units", filter: ["==", ["get", "g"], g],
      paint: { "line-color": line, "line-width": key === "wards" ? 0.6 : 0.35, "line-opacity": 0.7 } });
  });
  m.addLayer({ id: "l-corp", type: "line", source: "units", filter: ["==", ["get", "g"], "corporation"],
    paint: { "line-color": dark ? "#e8eaed" : "#3a2f28", "line-width": 1.6 } });
  m.addLayer({ id: "l-cma", type: "line", source: "units", filter: ["==", ["get", "g"], "cma"],
    paint: { "line-color": dark ? "#e8eaed" : "#3a2f28", "line-width": 2, "line-dasharray": [3, 2] } });
  // Streets from neighbourhood zoom: across the whole CMA they would paint
  // GCC solid and hide the wards they sit in.
  m.addLayer({ id: "streets", type: "line", source: "streets", minzoom: 12,
    paint: { "line-color": dark ? STREET_DARK : STREET_LIGHT, "line-opacity": 0.9,
             "line-width": ["interpolate", ["linear"], ["zoom"],
                            12, ["min", ["+", 1, ["*", ["get", "n"], 0.25]], 3],
                            16, ["min", ["+", 2.5, ["*", ["get", "n"], 0.8]], 9]] } });
  // Buildings from district zoom: a dot each, sized by its tenders.
  m.addLayer({ id: "buildings", type: "circle", source: "bldgs", minzoom: 11,
    paint: { "circle-color": dark ? BLDG_DARK : BLDG_LIGHT, "circle-opacity": 0.9,
             "circle-stroke-color": dark ? "#1b1b1f" : "#ffffff", "circle-stroke-width": 1.2,
             "circle-radius": ["interpolate", ["linear"], ["zoom"],
                               11, ["min", ["+", 2.5, ["*", ["get", "n"], 0.3]], 6],
                               16, ["min", ["+", 5, ["*", ["get", "n"], 0.8]], 13]] } });
  m.addLayer({ id: "sel-b", type: "circle", source: "bldgs", filter: ["==", ["get", "id"], -1],
    paint: { "circle-color": "rgba(0,0,0,0)", "circle-radius": 14,
             "circle-stroke-color": dark ? "#ffd166" : "#111111", "circle-stroke-width": 2.5 } });
  m.addLayer({ id: "sel", type: "line", source: "units", filter: ["==", ["get", "id"], ""],
    paint: { "line-color": dark ? "#ffd166" : "#111111", "line-width": 2.5 } });
  applyVisibility();
  applyCounts();
}

function applyVisibility() {
  document.querySelectorAll(".tm-layers input").forEach((cb) => {
    const key = cb.dataset.layer, vis = cb.checked ? "visible" : "none";
    (key === "streets" ? ["streets"] : key === "buildings" ? ["buildings"] : [`f-${key}`, `l-${key}`]).forEach((id) => map.getLayer(id) && map.setLayoutProperty(id, "visibility", vis));
  });
}

function applyCounts() {
  if (!map || !map.getSource("units")) return;
  map.removeFeatureState({ source: "units" });
  let max = 0;
  Object.entries(counts.units).forEach(([id, a]) => {
    const v = state.metric === "v" ? a[1] : a[0];
    if (!id.startsWith("pin_") && v > max) max = v;
    map.setFeatureState({ source: "units", id }, { n: a[0], v: a[1] });
  });
  if (lockMax) max = state.metric === "v" ? lockMax.v : lockMax.n;
  breaks = state.metric === "v" ? niceBreaks(max / 1e5).map((b) => b * 1e5) : niceBreaks(max);
  ["wards", "ulb", "panchayat", "pincode"].forEach((k) => map.getLayer(`f-${k}`) && map.setPaintProperty(`f-${k}`, "fill-color", fillColor()));
  map.getSource("streets").setData(streets);
  map.getSource("bldgs")?.setData(bldgs);
  legend();
}

function legend() {
  const R = ramp();
  const lab = (b) => (state.metric === "v" ? fmtRs(b) : fmtN(b));
  const parts = breaks.map((b, i) => `<span><i style="background:${R[Math.min(i, R.length - 1)]}"></i>${lab(b)}${i === breaks.length - 1 ? "+" : ""}</span>`);
  $("tm-legend").innerHTML = `<span class="tm-legend-t">${state.metric === "v" ? "Stated value" : "Tenders"}</span>${parts.join("")}`
    + `<span><i class="tm-street"></i>street a tender names</span>`
    + `<span><i class="tm-bldg"></i>building a tender names (zoom in to see both)</span>`;
}

function countLine() {
  const b = counts.by_precision || {};
  const total = counts.placed || 0;
  const pct = (n) => (total ? Math.round((100 * n) / total) : 0);
  const sc = meta.scope && !state.firm ? ` of ${fmtN(meta.scope)} tenders in scope` : "";
  const who = state.firm ? `Tenders <b>${esc(state.firm)}</b> bid on: ` : "";
  $("tm-count").innerHTML = `${who}<b>${fmtN(total)}</b> tenders placed${sc} for this selection: `
    + PRECISIONS.map((p) => `${fmtN(b[p] || 0)} by ${PRECISION_LABEL[p]} (${pct(b[p] || 0)}%)`).join(", ")
    + ".";
}

async function refresh() {
  const q = query();
  const [u, r, b] = await Promise.all([fetch(`/api/map/units?${q}`).then((x) => x.json()),
                                       fetch(`/api/map/roads?${q}`).then((x) => x.json()),
                                       fetch(`/api/map/buildings?${q}`).then((x) => x.json())]);
  counts = u; streets = r; bldgs = b;
  applyCounts();
  countLine();
  buildPlaces();
  if (state.sel) await list(state.sel, 0); else overview();
}

/* The page's state in its address, so a view can be shared or bookmarked and
   a tender page can link straight to its ward. */
function syncUrl() {
  if (playing) return;
  const p = new URLSearchParams();
  if (state.from && +state.from !== years[0]) p.set("from", state.from);
  if (state.to && +state.to !== years[years.length - 1]) p.set("to", state.to);
  ["org", "cat", "firm"].forEach((k) => state[k] && p.set(k, state[k]));
  if (state.metric !== "n") p.set("metric", state.metric);
  const s = state.sel;
  if (s) {
    if (s.poi != null) p.set("poi", s.poi);
    else if (s.road != null) p.set("road", s.road);
    else if (s.zone) p.set("zone", s.zone);
    else if (s.pin) p.set("pin", s.pin);
    else if (s.unit) p.set("unit", s.unit);
  }
  const qs = p.toString();
  history.replaceState(null, "", location.pathname + (qs ? "?" + qs : ""));
}

function readUrl() {
  const u = new URLSearchParams(location.search);
  const yr = (k) => (years.includes(+u.get(k)) ? +u.get(k) : null);
  if (yr("from")) state.from = yr("from");
  if (yr("to")) state.to = yr("to");
  if (state.from > state.to) [state.from, state.to] = [state.to, state.from];
  const pick = (sel, v) => {
    if (!v) return "";
    if (![...sel.options].some((o) => o.value === v)) sel.insertAdjacentHTML("beforeend", `<option value="${esc(v)}">${esc(v)}</option>`);
    sel.value = v;
    return v;
  };
  state.org = pick($("tm-org"), u.get("org"));
  state.cat = pick($("tm-cat"), u.get("cat"));
  state.firm = (u.get("firm") || "").trim();
  if (u.get("metric") === "v") state.metric = "v";
  $("tm-from").value = state.from; $("tm-to").value = state.to; $("tm-metric").value = state.metric;
  if (u.get("poi") && /^-?\d+$/.test(u.get("poi"))) return { poi: +u.get("poi") };
  if (u.get("road") && /^\d+$/.test(u.get("road"))) return { road: +u.get("road") };
  if (u.get("zone")) return { zone: u.get("zone") };
  if (u.get("pin")) return { pin: u.get("pin") };
  if (u.get("unit")) return { unit: u.get("unit") };
  return null;
}

function firmChip() {
  const el = $("tm-firm");
  el.hidden = !state.firm;
  el.innerHTML = state.firm ? `<span>Bidder: <b>${esc(state.firm)}</b></span>
    <button type="button" aria-label="Show every bidder">×</button>` : "";
}

/* The outlines a selection covers: a ward, a GCC zone's wards, a municipality
   drawn only by its wards, a pincode, or every stretch of a street. */
function selFeatures(sel) {
  if (sel.poi != null) return bldgs.features.filter((x) => x.id === sel.poi);
  if (sel.road != null) {
    const f = streets.features.find((x) => x.id === sel.road);
    if (!f) return [];
    return streets.features.filter((x) => x.properties.name === f.properties.name && x.properties.u === f.properties.u);
  }
  if (sel.zone) return units.features.filter((f) => f.properties.g === "ward" && f.properties.b === "gcc" && f.properties.z === sel.zone);
  if (sel.pin) return units.features.filter((f) => f.id === `pin_${sel.pin}`);
  if (sel.unit && sel.unit.startsWith("ulb:")) {
    const name = sel.unit.slice(4).toLowerCase() + " ward";
    return units.features.filter((f) => f.properties.g === "ulb_ward" && (f.properties.n || "").toLowerCase().startsWith(name));
  }
  return units.features.filter((f) => f.id === sel.unit);
}

function focus(sel) {
  let x0 = 180, y0 = 90, x1 = -180, y1 = -90;
  const walk = (c) => {
    if (typeof c[0] === "number") { x0 = Math.min(x0, c[0]); x1 = Math.max(x1, c[0]); y0 = Math.min(y0, c[1]); y1 = Math.max(y1, c[1]); }
    else c.forEach(walk);
  };
  selFeatures(sel).forEach((f) => walk(f.geometry.coordinates));
  if (x1 < x0) return;
  map.fitBounds([[x0, y0], [x1, y1]], { padding: 50, maxZoom: sel.poi != null ? 16 : sel.road != null ? 15.5 : 14, duration: 700 });
}

function highlight(sel) {
  if (!map.getLayer("sel")) return;
  let f = ["==", ["get", "id"], ""];
  if (sel && sel.zone) f = ["all", ["==", ["get", "g"], "ward"], ["==", ["get", "b"], "gcc"], ["==", ["get", "z"], sel.zone]];
  else if (sel && sel.unit && sel.unit.startsWith("ulb:")) f = ["in", ["get", "id"], ["literal", selFeatures(sel).map((x) => x.id)]];
  else if (sel && (sel.unit || sel.pin)) f = ["==", ["get", "id"], sel.unit || `pin_${sel.pin}`];
  map.setFilter("sel", f);
  if (map.getLayer("sel-b")) map.setFilter("sel-b", ["==", ["get", "id"], sel && sel.poi != null ? sel.poi : -1]);
}

function unitLabel(id) {
  const p = unitById.get(id);
  if (!p) return id && id.startsWith("ulb:") ? id.slice(4) : id || "";
  if (p.g === "ward") return `${BODY_SHORT[p.b] || p.b} ward ${p.w}${p.z ? ` (zone ${p.z})` : ""}`;
  if (p.g === "panchayat") return `${p.n} (village panchayat${p.d ? ", " + p.d : ""})`;
  if (p.g === "pincode") return `${p.n} (pincode${p.b ? ", " + p.b : ""})`;
  return p.n || id;
}

/* "Find a place": every outline on the map, the GCC zones, the municipalities
   drawn only by their wards, and each street a tender in this selection names. */
function buildPlaces() {
  places = new Map();
  const zones = new Set();
  units.features.forEach((f) => {
    const p = f.properties;
    if (p.g === "cma") return;
    if (p.g === "pincode") places.set(unitLabel(p.id), { pin: p.n });
    else places.set(unitLabel(p.id), { unit: p.id });
    if (p.g === "ward" && p.b === "gcc" && p.z) zones.add(p.z);
  });
  [...zones].forEach((z) => places.set(`GCC zone ${z}`, { zone: z }));
  Object.keys(counts.units).filter((id) => id.startsWith("ulb:"))
    .forEach((id) => places.set(`${id.slice(4)} (whole municipality)`, { unit: id }));
  const best = new Map();
  streets.features.forEach((f) => {
    const p = f.properties, key = `${p.name} — ${unitLabel(p.u)}`;
    if (!best.has(key) || best.get(key).n < p.n) best.set(key, { road: p.id, name: p.name, n: p.n });
  });
  best.forEach((v, k) => places.set(k, { road: v.road, name: v.name }));
  bldgs.features.forEach((f) => {
    const p = f.properties;
    places.set(`${p.name} — ${unitLabel(p.u)}`, { poi: p.id, name: p.name });
  });
  $("tm-places").innerHTML = [...places.keys()].sort((a, b) => a.localeCompare(b, "en", { numeric: true }))
    .map((k) => `<option value="${esc(k)}"></option>`).join("");
}

async function play() {
  if (playing) { playing.stop = true; return; }
  const run = (playing = { stop: false });
  const btn = $("tm-play"), badge = $("tm-year");
  btn.setAttribute("aria-pressed", "true"); btn.textContent = "❚❚ Stop";
  const saved = { from: state.from, to: state.to };
  const ys = years.filter((y) => y >= +saved.from && y <= +saved.to);
  badge.hidden = false; badge.textContent = "…";
  try {
    // Every year fetched first, so all of them share one colour scale.
    const data = await Promise.all(ys.map((y) => Promise.all([
      fetch(`/api/map/units?${query({}, y, y)}`).then((x) => x.json()),
      fetch(`/api/map/roads?${query({}, y, y)}`).then((x) => x.json()),
      fetch(`/api/map/buildings?${query({}, y, y)}`).then((x) => x.json())])));
    lockMax = { n: 0, v: 0 };
    data.forEach(([u]) => Object.entries(u.units).forEach(([id, a]) => {
      if (id.startsWith("pin_")) return;
      lockMax.n = Math.max(lockMax.n, a[0]); lockMax.v = Math.max(lockMax.v, a[1]);
    }));
    for (let i = 0; i < ys.length && !run.stop; i++) {
      [counts, streets, bldgs] = data[i];
      state.from = state.to = ys[i];
      applyCounts(); countLine();
      badge.textContent = ys[i];
      await sleep(1400);
    }
  } finally {
    playing = null; lockMax = null;
    Object.assign(state, saved);
    badge.hidden = true;
    btn.setAttribute("aria-pressed", "false"); btn.textContent = "▶ Play year by year";
    await refresh();
  }
}

/* The panel before anything is picked: what is counted only at zone or body level. */
function overview() {
  const z = Object.entries(counts.zones || {}).sort((a, b) => b[1][0] - a[1][0]);
  const bodies = ["gcc", "tambaram", "avadi"].map((id) => [id, counts.units[id]]).filter((x) => x[1]);
  const name = { gcc: "Greater Chennai Corporation", tambaram: "Tambaram Corporation", avadi: "Avadi Corporation" };
  let h = `<h2 class="tm-h">Pick a ward or a street</h2><p class="muted">Tenders placed only to a zone or to a
    corporation as a whole are not drawn on any ward. They are here.</p>`;
  if (bodies.length) {
    h += `<h3 class="tm-h3">Whole corporation</h3><ul class="tm-quick">` + bodies.map(([id, a]) =>
      `<li><button type="button" data-unit="${id}">${name[id]}</button> <span class="muted">${fmtN(a[0])}</span></li>`).join("") + "</ul>";
  }
  const ulbs = Object.entries(counts.units).filter(([id]) => id.startsWith("ulb:")).sort((a, b) => b[1][0] - a[1][0]);
  if (ulbs.length) {
    h += `<h3 class="tm-h3">Whole municipality or town panchayat</h3><ul class="tm-quick">` + ulbs.map(([id, a]) =>
      `<li><button type="button" data-unit="${esc(id)}">${esc(id.slice(4))}</button> <span class="muted">${fmtN(a[0])}</span></li>`).join("") + "</ul>";
  }
  if (z.length) {
    h += `<h3 class="tm-h3">GCC zone only</h3><ul class="tm-quick">` + z.map(([k, a]) =>
      `<li><button type="button" data-zone="${esc(k)}">Zone ${esc(k)}</button> <span class="muted">${fmtN(a[0])}</span></li>`).join("") + "</ul>";
  }
  $("tm-panel").innerHTML = h;
  syncUrl();
}

function describe(sel) {
  if (sel.poi != null) return `${esc(sel.name || "Building")} <span class="muted">(building)</span>`;
  if (sel.road != null) return `${esc(sel.name)} <span class="muted">(street)</span>`;
  if (sel.zone) return `GCC zone ${esc(sel.zone)} <span class="muted">(placed to the zone only)</span>`;
  if (sel.pin) return `Pincode ${esc(sel.pin)} <span class="muted">(placed by pincode only)</span>`;
  const f = units.features.find((x) => x.id === sel.unit);
  const p = f ? f.properties : { n: sel.unit };
  if (p.g === "ward") {
    const body = { gcc: "GCC", tambaram: "Tambaram", avadi: "Avadi" }[p.b] || p.b;
    return `${body} ward ${esc(p.w)}${p.z ? ` <span class="muted">· zone ${esc(p.z)}</span>` : ""}`;
  }
  if (p.g === "panchayat") return `${esc(p.n)} <span class="muted">village panchayat${p.d ? ", " + esc(p.d) : ""}</span>`;
  return esc(p.n || sel.unit);
}

async function list(sel, offset) {
  state.sel = sel; state.offset = offset;
  const extra = { offset };
  if (sel.poi != null) extra.poi = sel.poi;
  else if (sel.road != null) extra.road = sel.road;
  else if (sel.zone) extra.zone = sel.zone;
  else if (sel.pin) extra.pin = sel.pin;
  else extra.unit = sel.unit;
  highlight(sel);
  if (sel.road != null && !sel.name) sel.name = streets.features.find((x) => x.id === sel.road)?.properties.name || "Street";
  if (sel.poi != null && !sel.name) sel.name = bldgs.features.find((x) => x.id === sel.poi)?.properties.name || "Building";
  syncUrl();
  const d = await fetch(`/api/map/list?${query(extra)}`).then((x) => x.json());
  const rows = d.rows.map((r) => `<li class="tm-row">
      <a href="/tender/${encodeURIComponent(r.id)}">${esc(r.title || r.id)}</a>
      <div class="tm-meta">${esc(r.date)} · ${esc(r.org || "")} · ${fmtRs(r.value)}${r.awarded_to ? ` · awarded to ${esc(r.awarded_to)}` : ""}</div>
      <div class="tm-why">Placed by ${PRECISION_LABEL[r.precision] || r.precision}${r.from_doc ? " (in the tender's documents)" : r.from_list ? " (its ward from the council's street list)" : ""}${r.evidence ? `: “${esc(r.evidence)}”` : ""}</div></li>`).join("");
  const more = d.total > offset + d.rows.length
    ? `<button type="button" class="tm-more" data-more="${offset + d.rows.length}">Show more (${fmtN(d.total - offset - d.rows.length)} left)</button>` : "";
  const head = `<div class="tm-panel-head"><h2 class="tm-h">${describe(sel)}</h2>
      <button type="button" class="tm-close" aria-label="Back to the overview">×</button></div>
      <p class="muted">${fmtN(d.total)} tender${d.total === 1 ? "" : "s"} in this selection, newest first.</p>`;
  if (offset === 0) $("tm-panel").innerHTML = head + `<ol class="tm-list">${rows}</ol>${more}`;
  else {
    $("tm-panel").querySelector(".tm-more")?.remove();
    $("tm-panel").querySelector(".tm-list").insertAdjacentHTML("beforeend", rows);
    $("tm-panel").insertAdjacentHTML("beforeend", more);
  }
}

function wire() {
  ["from", "to", "org", "cat", "metric"].forEach((k) => $(`tm-${k}`).addEventListener("change", (e) => {
    if (playing) playing.stop = true;
    state[k] = e.target.value;
    if (k === "metric") { applyCounts(); syncUrl(); return; }
    refresh();
  }));
  $("tm-play").addEventListener("click", play);
  $("tm-firm").addEventListener("click", (e) => {
    if (!e.target.closest("button")) return;
    if (playing) playing.stop = true;
    state.firm = ""; firmChip(); refresh();
  });
  $("tm-find").addEventListener("change", (e) => {
    const s = places.get(e.target.value);
    if (!s) return;
    list({ ...s }, 0); focus(s);
    e.target.value = ""; e.target.blur();
  });
  document.querySelectorAll(".tm-layers input").forEach((cb) => cb.addEventListener("change", applyVisibility));
  $("tm-panel").addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.classList.contains("tm-close")) { state.sel = null; highlight(null); overview(); return; }
    if (b.dataset.more) { list(state.sel, Number(b.dataset.more)); return; }
    const s = b.dataset.unit ? { unit: b.dataset.unit } : b.dataset.zone ? { zone: b.dataset.zone } : null;
    if (s) { list(s, 0); focus(s); }
  });
  map.on("click", (e) => {
    const box = [[e.point.x - 5, e.point.y - 5], [e.point.x + 5, e.point.y + 5]];
    const bq = map.getLayer("buildings") && map.getLayoutProperty("buildings", "visibility") !== "none"
      ? map.queryRenderedFeatures(box, { layers: ["buildings"] }) : [];
    if (bq.length) { list({ poi: bq[0].properties.id, name: bq[0].properties.name }, 0); return; }
    const s = map.queryRenderedFeatures([[e.point.x - 4, e.point.y - 4], [e.point.x + 4, e.point.y + 4]], { layers: ["streets"] });
    if (s.length) { list({ road: s[0].properties.id, name: s[0].properties.name }, 0); return; }
    const order = ["f-wards", "f-ulb", "f-panchayat", "f-pincode"].filter((id) => map.getLayoutProperty(id, "visibility") !== "none");
    const f = map.queryRenderedFeatures(e.point, { layers: order })[0];
    if (!f) return;
    if (f.properties.g === "pincode") list({ pin: f.properties.n }, 0);
    else list({ unit: f.properties.id }, 0);
  });
  ["f-wards", "f-ulb", "f-panchayat", "f-pincode", "streets", "buildings"].forEach((id) => {
    map.on("mouseenter", id, () => (map.getCanvas().style.cursor = "pointer"));
    map.on("mouseleave", id, () => (map.getCanvas().style.cursor = ""));
  });
  const popup = new maplibregl.Popup({ closeButton: false, closeOnClick: false, className: "wm-pop" });
  map.on("mousemove", (e) => {
    const layers = ["buildings", "streets", "f-wards", "f-ulb", "f-panchayat", "f-pincode"].filter((id) => map.getLayer(id) && map.getLayoutProperty(id, "visibility") !== "none");
    const f = map.queryRenderedFeatures(e.point, { layers })[0];
    if (!f) { popup.remove(); return; }
    const p = f.properties;
    const pointy = f.layer.id === "streets" || f.layer.id === "buildings";
    const a = pointy ? [p.n, p.v] : (counts.units[p.id] || [0, 0]);
    const title = pointy ? esc(p.name) : describe({ unit: p.id, pin: p.g === "pincode" ? p.n : null });
    popup.setLngLat(e.lngLat).setHTML(`<b>${title}</b><br>${fmtN(a[0])} tender${a[0] === 1 ? "" : "s"}${a[1] ? " · " + fmtRs(a[1]) + " stated" : ""}`).addTo(map);
  });
  // Theme switch: the base style is swapped and our layers rebuilt on it.
  new MutationObserver(() => map.setStyle(isDark() ? STYLE_DARK : STYLE_LIGHT))
    .observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => map.setStyle(isDark() ? STYLE_DARK : STYLE_LIGHT));
}

function fillSelects() {
  years = Object.keys(meta.years).map(Number).filter((y) => y >= 2000).sort();
  const opt = (v, t, sel) => `<option value="${v}"${sel ? " selected" : ""}>${t}</option>`;
  $("tm-from").innerHTML = years.map((y, i) => opt(y, y, i === 0)).join("");
  $("tm-to").innerHTML = years.map((y, i) => opt(y, y, i === years.length - 1)).join("");
  state.from = years[0]; state.to = years[years.length - 1];
  $("tm-org").insertAdjacentHTML("beforeend", meta.orgs.map(([o, n]) => opt(esc(o), `${esc(o)} (${fmtN(n)})`)).join(""));
  $("tm-cat").insertAdjacentHTML("beforeend", meta.categories.map(([c, n]) => opt(esc(c), `${esc(c)} (${fmtN(n)})`)).join(""));
}

async function main() {
  const v = root.dataset.geoV || "1";
  const [ml, u, m] = await Promise.all([loadMapLibre(), fetch(`/static/geo/cma_units.json?v=${v}`).then((r) => r.json()),
                                        fetch("/api/map/meta").then((r) => r.json())]);
  units = u; meta = m;
  units.features.forEach((f) => unitById.set(f.properties.id, f.properties));
  if (!meta.built) { $("tm-panel").innerHTML = `<p class="muted">The map has not been built yet.</p>`; return; }
  fillSelects();
  const first = readUrl();
  firmChip();
  map = new ml.Map({ container: "tm-map", style: isDark() ? STYLE_DARK : STYLE_LIGHT, bounds: CMA_BOUNDS,
    fitBoundsOptions: { padding: 10 }, attributionControl: false, cooperativeGestures: true });
  map.addControl(new ml.AttributionControl({ compact: true,
    customAttribution: "Outlines: the-shapefile-project, TNGIS · tenders: tntenders, eprocure" }), "bottom-right");
  map.addControl(new ml.NavigationControl({ showCompass: false }), "top-right");
  map.on("style.load", setupLayers);
  window.tenderMap = map;   // a handle for checks from the console
  await new Promise((r) => map.once("load", r));
  wire();
  state.sel = first;
  await refresh();
  if (first) focus(first);
}

main().catch((e) => { $("tm-panel").innerHTML = `<p class="muted">The map could not load (${esc(e.message)}).</p>`; });
