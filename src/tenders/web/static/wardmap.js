/* A map of Chennai's wards, coloured by what the bid records show there.
 *
 * Base map: OpenFreeMap's positron, warmed toward cream exactly as
 * mtc.reclaimchennai.city does it, or OpenFreeMap's dark style in dark mode.
 * Ward and zone boundaries: static/geo/gcc_wards.json and gcc_zones.json,
 * from the maps-site layers (simplified to ~5 m, which no zoom here shows).
 *
 * Figures per ward come from procurement_collusion.ward_stats, rows of
 * [ward, year, part, contested, identical, bids, on the line, cheaper rejected].
 * The ward is read from tender titles, so only Corporation of Chennai tenders
 * that name a ward are counted (about three in four contested ones).
 *
 * A ward with fewer than MIN_TENDERS contested tenders in the selection is
 * drawn grey: a share computed from three tenders is noise, and colouring it
 * would put a dark ward on the map on no evidence.
 */

const MAPLIBRE_JS = "https://cdn.jsdelivr.net/npm/maplibre-gl@4.7.1/dist/maplibre-gl.js";
const MAPLIBRE_CSS = "https://cdn.jsdelivr.net/npm/maplibre-gl@4.7.1/dist/maplibre-gl.css";
const STYLE_LIGHT = "https://tiles.openfreemap.org/styles/positron";
const STYLE_DARK = "https://tiles.openfreemap.org/styles/dark";
const CHENNAI = [[80.16, 12.86], [80.33, 13.24]];
export const MIN_TENDERS = 10;

export const METRICS = {
  line: { label: "Bids exactly at 4.99% or 14.99% below", short: "on the line",
          value: (a) => (a.bids ? a.line / a.bids : null), fmt: (v) => Math.round(v * 100) + "%",
          stops: [0, 0.05, 0.1, 0.15, 0.2, 0.3] },
  ident: { label: "Contested tenders with identical bids", short: "identical bids",
           value: (a) => (a.contested ? a.ident / a.contested : null), fmt: (v) => Math.round(v * 100) + "%",
           stops: [0, 0.03, 0.06, 0.1, 0.15, 0.25] },
  lowrej: { label: "Tenders that rejected a cheaper bid", short: "cheaper bid rejected",
            value: (a) => a.lowrej, fmt: (v) => String(v), stops: [0, 1, 2, 4, 6, 10] },
};

function isDark() {
  const t = document.documentElement.dataset.theme;
  if (t === "dark") return true;
  if (t === "light") return false;
  return matchMedia("(prefers-color-scheme: dark)").matches;
}
// One soft hue, light to dark; readable on both base maps.
const RAMP_LIGHT = ["#f3e9df", "#eccdb7", "#e3ab8c", "#d68667", "#c35f4c", "#a33f37"];
const RAMP_DARK = ["#3a2e2c", "#5a3a33", "#7c4639", "#a0553f", "#c66a4c", "#e98a66"];
export function ramp() { return isDark() ? RAMP_DARK : RAMP_LIGHT; }

let loader = null;
function loadMapLibre() {
  if (window.maplibregl) return Promise.resolve(window.maplibregl);
  if (loader) return loader;
  loader = new Promise((res, rej) => {
    const css = document.createElement("link");
    css.rel = "stylesheet"; css.href = MAPLIBRE_CSS; document.head.appendChild(css);
    const s = document.createElement("script");
    s.src = MAPLIBRE_JS; s.onload = () => res(window.maplibregl); s.onerror = rej;
    document.head.appendChild(s);
  });
  return loader;
}

const geo = {};
async function loadGeo(base) {
  if (!geo.w) {
    // Versioned like the scripts, so a corrected boundary file is never
    // shadowed by a cached one.
    const v = new URL(import.meta.url).search;
    const [w, z] = await Promise.all([fetch(`${base}/geo/gcc_wards.json${v}`).then((r) => r.json()),
                                      fetch(`${base}/geo/gcc_zones.json${v}`).then((r) => r.json())]);
    geo.w = w; geo.z = z;
  }
  return geo;
}

function bbox(features) {
  let x0 = 180, y0 = 90, x1 = -180, y1 = -90;
  const walk = (c) => {
    if (typeof c[0] === "number") { x0 = Math.min(x0, c[0]); x1 = Math.max(x1, c[0]); y0 = Math.min(y0, c[1]); y1 = Math.max(y1, c[1]); return; }
    c.forEach(walk);
  };
  features.forEach((f) => walk(f.geometry.coordinates));
  return [[x0, y0], [x1, y1]];
}

/* Sum the rows that pass `keep` into one record per ward. */
export function aggregate(rows, keep) {
  const by = {};
  rows.forEach((r) => {
    if (keep && !keep({ year: r[1], p: r[2] })) return;
    const a = by[r[0]] || (by[r[0]] = { contested: 0, ident: 0, bids: 0, line: 0, lowrej: 0 });
    a.contested += r[3]; a.ident += r[4]; a.bids += r[5]; a.line += r[6]; a.lowrej += r[7];
  });
  return by;
}

export class WardMap {
  constructor(host, { base = "/static", rows, metric = "line", keep = null, story = null, interactive = true }) {
    this.host = host; this.base = base; this.rows = rows; this.metric = metric; this.keep = keep;
    this.story = story; this.interactive = interactive; this.ready = this.init();
  }

  async init() {
    const ml = await loadMapLibre();
    await loadGeo(this.base);
    this.el = document.createElement("div");
    this.el.className = "wm-map";
    this.host.appendChild(this.el);
    this.map = new ml.Map({
      container: this.el, style: isDark() ? STYLE_DARK : STYLE_LIGHT,
      bounds: CHENNAI, fitBoundsOptions: { padding: 20 }, attributionControl: false,
      // Kept so Snapshot/Record can read the canvas between frames.
      preserveDrawingBuffer: true, cooperativeGestures: true,
    });
    this.map.addControl(new ml.AttributionControl({ compact: true,
      customAttribution: "Wards: GCC · bids: tntenders.gov.in" }), "bottom-right");
    if (this.interactive) this.map.addControl(new ml.NavigationControl({ showCompass: false }), "top-right");
    this.popup = new ml.Popup({ closeButton: false, closeOnClick: false, className: "wm-pop" });
    this.map.on("style.load", () => this.layers());
    await new Promise((r) => this.map.once("style.load", r));
    return this;
  }

  /* (Re)build our layers. setStyle on a theme change wipes them, so this runs
     on every style.load. */
  layers() {
    const m = this.map, dark = isDark();
    try {   // the MTC app's warm positron
      if (!dark) m.getStyle().layers.forEach((l) => {
        if (l.type === "background") m.setPaintProperty(l.id, "background-color", "#f9f5ed");
        else if (l.type === "fill" && /water|ocean|sea/i.test(l.id)) m.setPaintProperty(l.id, "fill-color", "#bfe3f2");
        else if (l.type === "fill" && /(wood|forest|park|grass|landcover|landuse_|cemetery|pitch)/i.test(l.id)) {
          try { m.setPaintProperty(l.id, "fill-color", "#e6ebda"); } catch (e) { /* layer refuses */ }
        }
      });
    } catch (e) { /* best effort */ }
    m.addSource("wards", { type: "geojson", data: this.data(), promoteId: "ward" });
    m.addSource("zones", { type: "geojson", data: geo.z });
    const R = ramp(), M = METRICS[this.metric];
    const stepExpr = ["step", ["get", "v"], R[0]];
    M.stops.slice(1).forEach((s, i) => stepExpr.push(s, R[i + 1]));
    m.addLayer({ id: "ward-fill", type: "fill", source: "wards",
      paint: { "fill-color": ["case", ["==", ["get", "v"], -1], dark ? "#2a2f38" : "#e9e6df", stepExpr],
               "fill-opacity": ["case", ["boolean", ["feature-state", "hover"], false], 0.92, 0.72] } });
    m.addLayer({ id: "ward-line", type: "line", source: "wards",
      paint: { "line-color": dark ? "#0f1218" : "#ffffff", "line-width": 0.7 } });
    m.addLayer({ id: "zone-line", type: "line", source: "zones",
      paint: { "line-color": dark ? "#9aa4b2" : "#5f6b7a", "line-width": 1.6, "line-opacity": 0.8 } });
    m.addLayer({ id: "ward-focus", type: "line", source: "wards",
      filter: ["==", ["get", "ward"], -1],
      paint: { "line-color": dark ? "#e9c46a" : "#2b3340", "line-width": 3 } });
    if (this.interactive) this.hover();
  }

  data() {
    const by = aggregate(this.rows, this.keep), M = METRICS[this.metric];
    return { type: "FeatureCollection", features: geo.w.features.map((f) => {
      const a = by[f.properties.ward];
      const v = a && a.contested >= MIN_TENDERS ? M.value(a) : null;
      return { ...f, properties: { ...f.properties, v: v == null ? -1 : v, ...(a || {}) } };
    }) };
  }

  hover() {
    if (this._hovered) return;
    this._hovered = true;
    let id = null;
    const m = this.map;
    m.on("mousemove", "ward-fill", (e) => {
      const f = e.features[0];
      if (id !== null) m.setFeatureState({ source: "wards", id }, { hover: false });
      id = f.id; m.setFeatureState({ source: "wards", id }, { hover: true });
      const p = f.properties, M = METRICS[this.metric];
      this.popup.setLngLat(e.lngLat).setHTML(
        `<b>Ward ${p.ward}</b>${p.zone ? ` · Zone ${p.zone}` : ""}<br>` +
        (p.contested ? `${p.contested} contested tenders · ${p.ident} with identical bids<br>` +
          `${p.line} of ${p.bids} priced bids on the 4.99%/14.99% line<br>` +
          `${p.lowrej} rejected a cheaper bid` +
          (p.v === -1 ? `<br><i>Too few tenders to colour (under ${MIN_TENDERS})</i>` : `<br><b>${M.fmt(p.v)}</b> ${M.short}`)
          : "No contested tender names this ward")).addTo(m);
    });
    m.on("mouseleave", "ward-fill", () => {
      if (id !== null) m.setFeatureState({ source: "wards", id }, { hover: false });
      id = null; this.popup.remove();
    });
  }

  refresh({ metric, keep } = {}) {
    if (metric) this.metric = metric;
    if (keep !== undefined) this.keep = keep;
    const m = this.map;
    if (!m || !m.getSource("wards")) return;
    if (metric) { m.removeLayer("ward-focus"); m.removeLayer("zone-line"); m.removeLayer("ward-line"); m.removeLayer("ward-fill");
                  m.removeSource("wards"); m.removeSource("zones"); this._hovered = false; this.layers(); return; }
    m.getSource("wards").setData(this.data());
  }

  retheme() {
    if (!this.map) return;
    this._hovered = false;
    this.map.setStyle(isDark() ? STYLE_DARK : STYLE_LIGHT);
  }

  focus(ward) {
    if (this.map && this.map.getLayer("ward-focus")) this.map.setFilter("ward-focus", ["==", ["get", "ward"], ward]);
  }

  /* The blog's opening move: the whole city, then the zone, then the ward. */
  async playStory() {
    if (!this.story) return;
    const m = this.map, s = this.story;
    this.focus(-1);
    m.fitBounds(CHENNAI, { padding: 20, duration: 0 });
    await sleep(1600);
    const zone = geo.w.features.filter((f) => f.properties.zone === s.zone);
    m.fitBounds(bbox(zone), { padding: 30, duration: 2600, essential: true });
    await sleep(3000);
    const ward = geo.w.features.filter((f) => f.properties.ward === s.ward);
    this.focus(s.ward);
    m.fitBounds(bbox(ward), { padding: 60, duration: 2600, maxZoom: 15.5, essential: true });
    await sleep(2800);
    // a soft pulse on the ward's outline
    for (let i = 0; i < 6; i++) {
      m.setPaintProperty("ward-focus", "line-width", i % 2 ? 3 : 6);
      await sleep(350);
    }
    m.setPaintProperty("ward-focus", "line-width", 3.5);
  }

  city() { this.focus(-1); this.map.fitBounds(CHENNAI, { padding: 20, duration: 1400 }); }
  canvas() { return this.map ? this.map.getCanvas() : null; }
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

/* A legend for a metric, as HTML, matching the map's ramp. */
export function legendHtml(metric) {
  const M = METRICS[metric], R = ramp();
  return `<div class="wm-legend"><span class="wm-legend-t">${M.label}</span>` +
    M.stops.map((s, i) => `<span><i style="background:${R[i]}"></i>${i === M.stops.length - 1 ? "≥ " : ""}${M.fmt(s)}</span>`).join("") +
    `<span><i class="wm-none"></i>under ${MIN_TENDERS} tenders</span></div>`;
}
