/* Pixel-art scenes for /db/blog/1, rendered with three.js.
 *
 * Each scene is drawn on a coarse pixel grid (a few hundred pixels wide) in
 * layers: sky, buildings, street, actors. three.js renders the layers as
 * planes at different depths through an orthographic camera into a
 * low-resolution render target, with a slow camera drift for parallax, then
 * scales that target up to the screen with nearest-neighbour sampling and a
 * soft vignette. Pixels stay square and crisp at any size.
 *
 * A scene is a pure function of time: draw(layers, t). That is what lets the
 * capture bar record a video frame-exactly, and what lets reduced-motion
 * readers get one representative still instead of an animation.
 */

import * as THREE from "https://cdnjs.cloudflare.com/ajax/libs/three.js/0.170.0/three.module.min.js";

/* ---------- a 5x7 pixel font, so text in a scene stays crisp ---------- */
const G = {
  "A": "01110 10001 10001 11111 10001 10001 10001", "B": "11110 10001 10001 11110 10001 10001 11110",
  "C": "01111 10000 10000 10000 10000 10000 01111", "D": "11110 10001 10001 10001 10001 10001 11110",
  "E": "11111 10000 10000 11110 10000 10000 11111", "F": "11111 10000 10000 11110 10000 10000 10000",
  "G": "01111 10000 10000 10011 10001 10001 01111", "H": "10001 10001 10001 11111 10001 10001 10001",
  "I": "11111 00100 00100 00100 00100 00100 11111", "J": "00111 00010 00010 00010 00010 10010 01100",
  "K": "10001 10010 10100 11000 10100 10010 10001", "L": "10000 10000 10000 10000 10000 10000 11111",
  "M": "10001 11011 10101 10101 10001 10001 10001", "N": "10001 11001 10101 10011 10001 10001 10001",
  "O": "01110 10001 10001 10001 10001 10001 01110", "P": "11110 10001 10001 11110 10000 10000 10000",
  "Q": "01110 10001 10001 10001 10101 10010 01101", "R": "11110 10001 10001 11110 10100 10010 10001",
  "S": "01111 10000 10000 01110 00001 00001 11110", "T": "11111 00100 00100 00100 00100 00100 00100",
  "U": "10001 10001 10001 10001 10001 10001 01110", "V": "10001 10001 10001 10001 10001 01010 00100",
  "W": "10001 10001 10001 10101 10101 10101 01010", "X": "10001 10001 01010 00100 01010 10001 10001",
  "Y": "10001 10001 01010 00100 00100 00100 00100", "Z": "11111 00001 00010 00100 01000 10000 11111",
  "0": "01110 10001 10011 10101 11001 10001 01110", "1": "00100 01100 00100 00100 00100 00100 01110",
  "2": "01110 10001 00001 00010 00100 01000 11111", "3": "11110 00001 00001 01110 00001 00001 11110",
  "4": "00010 00110 01010 10010 11111 00010 00010", "5": "11111 10000 11110 00001 00001 10001 01110",
  "6": "00110 01000 10000 11110 10001 10001 01110", "7": "11111 00001 00010 00100 01000 01000 01000",
  "8": "01110 10001 10001 01110 10001 10001 01110", "9": "01110 10001 10001 01111 00001 00010 01100",
  " ": "00000 00000 00000 00000 00000 00000 00000", ".": "00000 00000 00000 00000 00000 01100 01100",
  ",": "00000 00000 00000 00000 01100 00100 01000", ":": "00000 01100 01100 00000 01100 01100 00000",
  "-": "00000 00000 00000 11111 00000 00000 00000", "%": "11001 11010 00010 00100 01000 01011 10011",
  "/": "00001 00010 00010 00100 01000 01000 10000", "(": "00010 00100 01000 01000 01000 00100 00010",
  ")": "01000 00100 00010 00010 00010 00100 01000", "'": "00100 00100 01000 00000 00000 00000 00000",
  "₹": "11111 00010 11111 00010 11100 00110 00011", "!": "00100 00100 00100 00100 00100 00000 00100",
  "?": "01110 10001 00001 00010 00100 00000 00100", "+": "00000 00100 00100 11111 00100 00100 00000",
  "#": "01010 11111 01010 01010 11111 01010 00000", "&": "01100 10010 10100 01000 10101 10010 01101",
};
const GLYPHS = {};
for (const k in G) GLYPHS[k] = G[k].split(" ").map((r) => [...r].map(Number));

/* A pixel layer: an offscreen canvas at the scene's pixel size, with helpers
   that only ever touch whole pixels. */
class Layer {
  constructor(w, h) {
    this.w = w; this.h = h;
    this.c = document.createElement("canvas");
    this.c.width = w; this.c.height = h;
    this.x = this.c.getContext("2d");
    this.x.imageSmoothingEnabled = false;
    this.tex = new THREE.CanvasTexture(this.c);
    this.tex.magFilter = THREE.NearestFilter;
    this.tex.minFilter = THREE.NearestFilter;
    this.tex.colorSpace = THREE.SRGBColorSpace;
  }
  clear() { this.x.clearRect(0, 0, this.w, this.h); }
  /* Scene code works in screen pixels; the layer is 8 pixels wider on each
     side so the camera drift never shows an edge, and this shifts into it. */
  rect(x, y, w, h, col) {
    this.x.fillStyle = col;
    this.x.fillRect(Math.round(x) + 8, Math.round(y), Math.round(w), Math.round(h));
  }
  px(x, y, col) { this.rect(x, y, 1, 1, col); }
  /* A sprite from rows of palette characters; "." is transparent. */
  sprite(rows, x, y, pal, flip) {
    for (let j = 0; j < rows.length; j++) {
      const r = rows[j];
      for (let i = 0; i < r.length; i++) {
        const ch = r[flip ? r.length - 1 - i : i];
        if (ch !== "." && pal[ch]) this.rect(x + i, y + j, 1, 1, pal[ch]);
      }
    }
  }
  /* Pixel text; returns its width. scale 1 = 5x7 glyphs. */
  text(str, x, y, col, scale = 1, align = "left") {
    str = String(str).toUpperCase();
    const w = str.length * 6 * scale - scale;
    let cx = align === "center" ? x - Math.floor(w / 2) : align === "right" ? x - w : x;
    for (const ch of str) {
      const g = GLYPHS[ch] || GLYPHS["?"];
      for (let j = 0; j < 7; j++) for (let i = 0; i < 5; i++) {
        if (g[j][i]) this.rect(cx + i * scale, y + j * scale, scale, scale, col);
      }
      cx += 6 * scale;
    }
    return w;
  }
  /* Pixel text wrapped onto lines of at most `per` characters: labels wrap,
     they are never cut (front-end rule). Returns the number of lines. */
  wrapText(str, x, y, per, col, align = "left", lh = 9) {
    const lines = [""];
    String(str).split(/\s+/).forEach((w) => {
      const cur = lines[lines.length - 1];
      if (cur && (cur + " " + w).length > per) lines.push(w);
      else lines[lines.length - 1] = cur ? cur + " " + w : w;
    });
    lines.forEach((l, i) => this.text(l, x, y + i * lh, col, 1, align));
    return lines.length;
  }
  commit() { this.tex.needsUpdate = true; }
}

/* ---------- the renderer ---------- */

const VIGNETTE = `
  uniform sampler2D tDiffuse; varying vec2 vUv;
  void main() {
    vec4 c = texture2D(tDiffuse, vUv);
    vec2 d = vUv - 0.5;
    float v = smoothstep(0.85, 0.25, length(d * vec2(1.0, 1.3)));
    // A soft vignette and a slight warm lift: easier on the eye than raw
    // primaries, which is what made the first figures read as harsh.
    vec3 warm = c.rgb * vec3(1.02, 1.0, 0.96) + vec3(0.015, 0.012, 0.0);
    gl_FragColor = vec4(mix(warm * 0.86, warm, v), 1.0);
  }`;
const PASS_VS = `varying vec2 vUv; void main(){ vUv = uv; gl_Position = vec4(position.xy, 0.0, 1.0); }`;

export class PixelScene {
  /* w, h: the pixel grid. layers: names back to front, each with a parallax
     factor (0 = fixed sky, 1 = moves with the street). */
  constructor(host, { w, h, layers, draw, duration, still = 0, label = "" }) {
    this.w = w; this.h = h; this.drawFn = draw; this.duration = duration; this.still = still;
    this.canvas = document.createElement("canvas");
    this.canvas.className = "px-canvas";
    this.canvas.setAttribute("role", "img");
    this.canvas.setAttribute("aria-label", label);
    host.appendChild(this.canvas);
    this.renderer = new THREE.WebGLRenderer({ canvas: this.canvas, antialias: false,
                                              preserveDrawingBuffer: true });
    this.renderer.setPixelRatio(1);
    this.target = new THREE.WebGLRenderTarget(w, h, { magFilter: THREE.NearestFilter,
                                                      minFilter: THREE.NearestFilter });
    this.scene = new THREE.Scene();
    this.cam = new THREE.OrthographicCamera(0, w, h, 0, -10, 10);
    this.layers = {};
    layers.forEach(([name, parallax], i) => {
      const L = new Layer(w + 16, h);
      const mesh = new THREE.Mesh(new THREE.PlaneGeometry(w + 16, h),
        new THREE.MeshBasicMaterial({ map: L.tex, transparent: true }));
      mesh.position.set((w + 16) / 2 - 8, h / 2, i);
      mesh.userData.parallax = parallax;
      this.scene.add(mesh);
      L.mesh = mesh;
      this.layers[name] = L;
    });
    this.post = new THREE.Scene();
    this.postCam = new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1);
    this.post.add(new THREE.Mesh(new THREE.PlaneGeometry(2, 2), new THREE.ShaderMaterial({
      uniforms: { tDiffuse: { value: this.target.texture } },
      vertexShader: PASS_VS, fragmentShader: VIGNETTE })));
    this.resize();
    this._ro = new ResizeObserver(() => this.resize());
    this._ro.observe(host);
    this.render(still);
  }
  resize() {
    const cw = this.canvas.parentElement.clientWidth || this.w * 3;
    // Whole-number upscale, so every scene pixel is the same number of screen
    // pixels and nothing shimmers.
    const s = Math.max(1, Math.floor(cw / this.w));
    this.renderer.setSize(this.w * s, this.h * s, false);
    this.canvas.style.width = "100%";
    this.canvas.style.aspectRatio = `${this.w} / ${this.h}`;
  }
  render(t) {
    for (const k in this.layers) this.layers[k].clear();
    const drift = Math.round(Math.sin(t * 0.25) * 6);
    for (const k in this.layers) {
      const L = this.layers[k];
      L.mesh.position.x = (this.w + 16) / 2 - 8 + Math.round(drift * L.mesh.userData.parallax);
    }
    this.drawFn(this.layers, t, this);
    for (const k in this.layers) this.layers[k].commit();
    this.renderer.setRenderTarget(this.target);
    this.renderer.render(this.scene, this.cam);
    this.renderer.setRenderTarget(null);
    this.renderer.render(this.post, this.postCam);
  }
  play() {
    if (this._raf) return;
    const t0 = performance.now() - (this._t || 0) * 1000;
    const tick = (now) => {
      this._t = ((now - t0) / 1000) % this.duration;
      this.render(this._t);
      this._raf = requestAnimationFrame(tick);
    };
    this._raf = requestAnimationFrame(tick);
  }
  pause() { cancelAnimationFrame(this._raf); this._raf = null; }
}

/* ---------- shared pieces ---------- */

const C = {
  sky1: "#bfe1ee", sky2: "#d9eef3", sky3: "#eef6f2", cloud: "#ffffff",
  wallA: "#f1d3a8", wallB: "#cfe3c6", wallC: "#f3c6c0", wallD: "#c9d8ef", wallE: "#efe2b8",
  trim: "#e7e0d4", win: "#5c6f80", winLit: "#f5d98b", tank: "#2c2f33", tankHi: "#4a4f55",
  road: "#6e7277", road2: "#64686d", dash: "#ecebe6", curb: "#a9a49a", soil: "#8f6440",
  fill: "#b48857", fill2: "#a07648", conc: "#c3c6c8", conc2: "#b3b7ba", pipe: "#3f86d8",
  pipe2: "#2c69b2", water: "#7fb6dd", skin: "#8a5534", skin2: "#74452a", hair: "#1c1b1b",
  vest: "#f3f1ea", vest2: "#d9d5c9", lungiA: "#3d68a8", lungiB: "#dfe7f3", towel: "#d6544c",
  wood: "#86592f", steel: "#a3abb3", steel2: "#7d858d", auto: "#f0c02f", autoD: "#c99a18",
  black: "#262626", leaf: "#4f8a4a", leaf2: "#3d7139", trunk: "#8a6a45", ink: "#2b3340",
  red: "#c9534b", green: "#3f9a63", paper: "#fbf8f0", paper2: "#e9e3d3", stamp: "#c94b44",
};

function sky(L, t, w, h, horizon) {
  L.rect(-8, 0, w, horizon * 0.45, C.sky1);
  L.rect(-8, horizon * 0.45, w, horizon * 0.3, C.sky2);
  L.rect(-8, horizon * 0.75, w, horizon * 0.25 + 1, C.sky3);
  // two slow clouds
  [[30, 14, 0.6], [170, 24, 0.35]].forEach(([x0, y, sp]) => {
    const x = ((x0 + t * sp * 6) % (w + 60)) - 30;
    L.rect(x, y, 26, 5, C.cloud); L.rect(x + 5, y - 3, 14, 4, C.cloud); L.rect(x + 18, y - 1, 8, 3, C.cloud);
  });
}

/* A Chennai row: flat roofs with parapets, black water tanks, a coconut tree. */
function houses(L, base, w, seed = 0, templeAt = -1) {
  const walls = [C.wallA, C.wallB, C.wallC, C.wallD, C.wallE];
  let x = -12, i = seed;
  while (x < w + 10) {
    if (i === templeAt) { temple(L, x, base); x += 34; i++; continue; }
    const bw = 34 + ((i * 7) % 3) * 8, bh = 30 + ((i * 5) % 4) * 7;
    const col = walls[i % walls.length];
    L.rect(x, base - bh, bw, bh, col);
    L.rect(x - 1, base - bh - 3, bw + 2, 3, C.trim);
    for (let wy = base - bh + 6; wy < base - 10; wy += 11) {
      for (let wx = x + 5; wx < x + bw - 8; wx += 12) {
        L.rect(wx, wy, 6, 6, (i + wx + wy) % 5 === 0 ? C.winLit : C.win);
        L.rect(wx, wy + 6, 6, 1, C.trim);
      }
    }
    L.rect(x + bw / 2 - 3, base - 12, 7, 12, C.wood);
    if (i % 2 === 0) {               // a Sintex tank on the roof
      L.rect(x + bw - 14, base - bh - 10, 9, 7, C.tank);
      L.rect(x + bw - 13, base - bh - 11, 7, 1, C.tankHi);
    }
    if (i % 3 === 1) {               // a coconut tree in front
      const tx = x + bw + 2;
      for (let k = 0; k < 34; k++) L.px(tx + Math.round(Math.sin(k / 9) * 1.5), base - k, C.trunk);
      const top = base - 34;
      [[-9, -2], [-7, 2], [6, -2], [8, 2], [-3, -5], [3, -5]].forEach(([dx, dy]) => {
        for (let k = 0; k < 6; k++) L.px(tx + Math.round(dx * k / 6), top + Math.round(dy * k / 6) + (k > 3 ? 1 : 0),
                                        k % 2 ? C.leaf : C.leaf2);
      });
    }
    x += bw + 6; i++;
  }
}

/* A small South Indian temple squeezed between houses: a tiered gopuram in
   ochre and cream with coloured bands, a kalasam on top, and a mandapam with
   its door at street level. 30 pixels wide. */
function temple(L, x, base) {
  const ochre = "#e2b25d", cream = "#f4e3bd", band = "#c9563f", teal = "#4f9b93", dark = "#7a4b2a";
  L.rect(x + 2, base - 16, 26, 16, cream);                  // mandapam
  L.rect(x + 2, base - 17, 26, 2, band);
  L.rect(x + 11, base - 11, 8, 11, dark);                    // door
  L.rect(x + 12, base - 12, 6, 1, ochre);
  for (let k = 0; k < 6; k++) L.px(x + 4 + k * 4, base - 15, k % 2 ? teal : band);
  // gopuram: tiers narrowing upward
  const tiers = 6;
  for (let k = 0; k < tiers; k++) {
    const tw = 24 - k * 3.4, ty = base - 17 - (k + 1) * 6, tx = x + 15 - tw / 2;
    L.rect(tx, ty, tw, 6, k % 2 ? cream : ochre);
    L.rect(tx, ty + 5, tw, 1, band);
    for (let j = 1; j < tw - 1; j += 3) L.px(tx + j, ty + 2, k % 2 ? teal : dark);   // niches
  }
  const top = base - 17 - tiers * 6;
  L.rect(x + 11, top - 3, 8, 3, ochre);                      // barrel roof
  L.rect(x + 12, top - 6, 2, 3, "#d9a63a"); L.rect(x + 14, top - 7, 2, 4, "#d9a63a"); L.rect(x + 16, top - 6, 2, 3, "#d9a63a");  // kalasams
}

/* A parked car, side on. */
function car(L, x, y, body, roof) {
  L.rect(x + 5, y, 16, 5, roof);
  L.rect(x + 7, y + 1, 5, 3, C.win); L.rect(x + 14, y + 1, 5, 3, C.win);
  L.rect(x, y + 5, 27, 6, body);
  L.rect(x, y + 7, 27, 1, "rgba(255,255,255,0.25)");
  L.rect(x + 25, y + 6, 2, 2, "#f6e7a1");                    // headlamp
  [[x + 3, y + 10], [x + 19, y + 10]].forEach(([wx, wy]) => {
    L.rect(wx, wy, 5, 4, C.black); L.px(wx + 2, wy + 1, C.steel);
  });
}

/* An empty pushcart stall (thallu vandi): a wooden bed on two cart wheels,
   poles for an awning, nothing on it for sale. */
function pushcart(L, x, y) {
  L.rect(x, y + 6, 20, 3, C.wood); L.rect(x, y + 5, 20, 1, "#a8763f");
  L.rect(x + 1, y - 6, 1, 12, C.wood); L.rect(x + 18, y - 6, 1, 12, C.wood);
  L.rect(x - 1, y - 7, 22, 2, "#4f8a8b");                    // awning slat
  L.rect(x + 20, y + 7, 6, 1, C.wood);                       // handle
  [[x + 2, y + 9], [x + 13, y + 9]].forEach(([wx, wy]) => {
    L.rect(wx, wy, 5, 5, C.black); L.rect(wx + 1, wy + 1, 3, 3, "#8a6a45"); L.px(wx + 2, wy + 2, C.black);
  });
}

/* A pothole: a dark uneven hollow with a lip, sometimes holding water. */
function pothole(L, x, y, w, wet) {
  L.rect(x + 1, y, w - 2, 1, "#55595e");
  L.rect(x, y + 1, w, 2, "#3d4044");
  L.rect(x + 2, y + 3, w - 4, 1, "#55595e");
  if (wet) L.rect(x + 2, y + 1, w - 4, 1, "#7fa8c6");
}

/* Pixel marks that draw on stroke by stroke: an X for a rejected bid, a tick
   for an accepted one. p runs 0 to 1. Drawn at `sc` pixels per cell. */
const X_MARK = [[0,0],[1,1],[2,2],[3,3],[4,4],[5,5],[6,6],[6,0],[5,1],[4,2],[2,4],[1,5],[0,6]];
const TICK = [[0,4],[1,5],[2,6],[3,5],[4,4],[5,3],[6,2],[7,1],[8,0]];
function mark(L, kind, x, y, p, sc = 2) {
  const cells = kind === "x" ? X_MARK : TICK;
  const n = Math.round(cells.length * Math.max(0, Math.min(1, p)));
  const col = kind === "x" ? "#c94b44" : "#3f9a63";
  for (let i = 0; i < n; i++) {
    const [cx, cy] = cells[i];
    L.rect(x + cx * sc, y + cy * sc, sc + 1, sc + 1, col);
  }
}

/* The contract worker: vest, checked lungi folded at the knee, towel on the
   shoulder. Poses: 0 shovel raised, 1 shovel down, 2 tamping up, 3 tamping
   down, 4 standing, wiping his brow. 14 x 26 pixels. */
const WORKER = {
  head: ["....hhhh....", "...hhhhhh...", "...hssssh...", "...sssssss..", "...sssess...", "....ssss....", ".....ss....."],
  body: ["...tvvvvvv..", "..ttvvvvvvs.", "..tvvvvvvvs.", "..svvvvvvs..", "...vvvvvv...", "...LlLlLl...",
         "...lLlLlL...", "...LlLlLl...", "...lLlLlL...", "....s..s....", "....s..s....", "...ss..ss..."],
};
const WPAL = { h: C.hair, s: C.skin, e: C.skin2, v: C.vest, t: C.towel, L: C.lungiA, l: C.lungiB };

function worker(L, x, y, pose) {
  L.sprite(WORKER.head, x, y, WPAL);
  L.sprite(WORKER.body, x, y + 7, WPAL);
  if (pose === 0 || pose === 1) {            // shovel
    const up = pose === 0;
    for (let k = 0; k < 13; k++) L.px(x + 10 + Math.round(k * (up ? 0.25 : 0.55)), y + 8 + k - (up ? 3 : 0), C.wood);
    const bx = x + 10 + (up ? 3 : 7), by = y + (up ? 17 : 20);
    L.rect(bx, by, 4, 4, C.steel); L.rect(bx, by + 3, 4, 1, C.steel2);
    if (up) L.rect(bx, by - 2, 4, 2, C.fill);   // a load of fill on the blade
    L.rect(x + 9, y + 9 + (up ? -1 : 2), 2, 2, C.skin);
  } else if (pose === 2 || pose === 3) {     // hand tamper
    const lift = pose === 2 ? 4 : 0;
    for (let k = 0; k < 15; k++) L.px(x + 11, y + 6 + k - lift, C.wood);
    L.rect(x + 9, y + 21 - lift, 5, 3, C.steel2);
    L.rect(x + 9, y + 9 - lift, 3, 2, C.skin);
  } else {                                   // wiping his brow
    L.rect(x + 3, y + 3, 3, 2, C.towel);
    L.rect(x + 2, y + 5, 2, 4, C.skin);
  }
}

function auto(L, x, y) {
  L.rect(x + 2, y, 18, 6, C.black);           // canopy
  L.rect(x, y + 6, 24, 7, C.auto);
  L.rect(x + 17, y + 3, 6, 4, C.auto);
  L.rect(x + 4, y + 7, 7, 4, C.win);
  L.rect(x + 1, y + 12, 22, 1, C.autoD);
  [[x + 3, y + 13], [x + 18, y + 13]].forEach(([wx, wy]) => {
    L.rect(wx, wy, 4, 3, C.black); L.px(wx + 1, wy + 1, C.steel);
  });
}

function crow(L, x, y, t) {
  const f = Math.floor(t * 6) % 2;
  L.rect(x, y, 4, 2, C.black);
  L.rect(x + 4, y, 1, 1, C.black);
  if (f) { L.rect(x - 2, y - 2, 3, 2, C.black); L.rect(x + 1, y - 2, 2, 1, C.black); }
  else { L.rect(x - 2, y + 2, 3, 1, C.black); L.rect(x + 1, y + 2, 2, 1, C.black); }
}

function ease(a, b, t0, t1, t) {
  const p = Math.min(1, Math.max(0, (t - t0) / (t1 - t0)));
  return a + (b - a) * (p * p * (3 - 2 * p));
}

/* ---------- scene 1: the road cut ---------- */

export function roadScene(host, data) {
  const W = 300, H = 150, HOR = 88, ROAD = 92;
  const TX = 136, TW = 40, TD = 34;            // the trench
  return new PixelScene(host, {
    w: W, h: H, duration: 20, still: 15.5,
    label: "Pixel animation: rain fills an open road cut, then a contract worker in a lungi backfills, tamps and restores it",
    layers: [["sky", 0], ["town", 0.4], ["street", 1], ["fx", 1]],
    draw(Ls, t) {
      const s = Ls.sky, tw = Ls.town, st = Ls.street, fx = Ls.fx;
      sky(s, t, W + 16, H, HOR);
      houses(tw, HOR, W + 16, 1, 4);
      // street
      st.rect(-8, HOR, W + 16, 3, C.curb);
      st.rect(-8, ROAD - 1, W + 16, H - ROAD + 1, C.road);
      for (let x = 4; x < W + 16; x += 22) st.rect(x, ROAD + 22, 11, 2, C.dash);
      for (let x = 0; x < W + 16; x += 7) st.px(x, ROAD + 6 + (x % 3), C.road2);
      // the street as it is: old potholes, parked cars, empty pushcarts
      [[52, ROAD + 16, 9, true], [212, ROAD + 30, 7, false], [262, ROAD + 14, 8, true],
       [104, ROAD + 34, 6, false]].forEach(([x, y, w, wet]) => pothole(st, x, y, w, wet));
      car(st, 6, ROAD + 1, "#b8c1c9", "#a3adb6");
      car(st, 238, ROAD + 1, "#c4574f", "#a8443d");
      pushcart(st, 88, HOR - 7);
      pushcart(st, 196, HOR - 7);
      // the trench through the road
      const fillTop = ease(TD, 4, 6, 10.5, t);           // fill level, from the bottom
      const conc = ease(0, 1, 11, 13.5, t);
      st.rect(TX, ROAD, TW, TD, C.soil);
      st.rect(TX + 2, ROAD + 2, TW - 4, TD - 2, "#5d4329");
      // the Metrowater pipe at the bottom
      st.rect(TX + 2, ROAD + TD - 8, TW - 4, 6, C.pipe);
      st.rect(TX + 2, ROAD + TD - 8, TW - 4, 1, C.pipe2);
      // rain fills it first: a pothole of water
      const rainOn = t < 5.5;
      const pool = rainOn ? ease(0, 8, 0.5, 5, t) : ease(8, 0, 5.5, 7, t);
      if (pool > 0.5) st.rect(TX + 2, ROAD + TD - 2 - pool, TW - 4, pool, C.water);
      // backfill rising
      const fh = TD - fillTop;
      if (fh > 0) {
        st.rect(TX + 2, ROAD + TD - fh, TW - 4, fh, C.fill);
        for (let x = TX + 3; x < TX + TW - 3; x += 4) st.px(x, ROAD + TD - fh + 1, C.fill2);
      }
      // concrete restored, left to right
      if (conc > 0) {
        st.rect(TX, ROAD - 1, Math.round(TW * conc), 4, C.conc);
        st.rect(TX, ROAD + 2, Math.round(TW * conc), 1, C.conc2);
      }
      // the soil pile shrinks as it goes in
      // the soil pile beside the trench shrinks as it goes in: widest at the base
      const pile = Math.round(ease(10, 2, 6, 10.5, t));
      for (let k = 0; k < pile; k++) st.rect(TX + TW + 12 - k, ROAD - pile + k, 2 * k + 2, 1, C.fill);
      // the sign board
      st.rect(14, HOR - 30, 76, 22, C.paper); st.rect(14, HOR - 30, 76, 2, C.red);
      st.rect(50, HOR - 8, 2, 8, C.wood);
      st.text("GCC ZONE 14", 19, HOR - 25, C.ink);
      st.text("WARD 181", 19, HOR - 16, C.ink);
      // rain
      if (rainOn) {
        for (let k = 0; k < 70; k++) {
          const rx = (k * 37 + Math.floor(t * 90) * 3) % (W + 16);
          const ry = (k * 23 + Math.floor(t * 140)) % H;
          fx.rect(rx, ry, 1, 3, "#9cc4df");
        }
      }
      // the worker arrives after the rain and works through the restoration
      let wx = Math.round(ease(-20, TX - 14, 5.2, 6.4, t)), pose = 4;
      if (t >= 6.4 && t < 10.5) pose = Math.floor(t * 2.4) % 2;           // shovelling
      else if (t >= 10.5 && t < 11) pose = 4;
      else if (t >= 11 && t < 13.5) { wx = Math.round(ease(TX - 14, TX + TW - 4, 11, 13.5, t)); pose = 2 + Math.floor(t * 4) % 2; }
      else if (t >= 13.5) { wx = TX + TW - 4; pose = 4; }
      if (t >= 5.2) worker(fx, wx, ROAD - 26, pose);
      // an auto goes by on the finished road; a crow overhead
      if (t > 14.5) auto(fx, Math.round(ease(-30, W + 20, 14.5, 19.5, t)), ROAD + 26);
      crow(fx, Math.round((t * 22) % (W + 40)) - 20, 18 + Math.round(Math.sin(t) * 2), t);
      // caption strip inside the scene
      const cap = t < 5.5 ? "METROWATER CUT. THEN THE RAIN." : t < 11 ? "CONTRACT WORKER BACKFILLS"
        : t < 14 ? "TAMPED AND CONCRETED" : "RESTORED, FOR NOW";
      fx.rect(-8, H - 13, W + 16, 13, "rgba(20,24,30,0.72)");
      fx.text(cap, 8, H - 10, "#f3efe4");
    },
  });
}

/* ---------- scene 2: bids arrive, then open ---------- */

export function bidsScene(host, data) {
  // Wide enough that the longest firm name and the amount never meet.
  const W = 360, H = 160;
  const bids = (data.bids || []).slice().sort((a, b) => (a.submitted || "") < (b.submitted || "") ? -1 : 1);
  const toMin = (iso) => { const m = /T(\d\d):(\d\d)/.exec(iso || ""); return m ? +m[1] * 60 + +m[2] : 0; };
  const DAY0 = 6 * 60, DAY1 = 15 * 60;
  return new PixelScene(host, {
    w: W, h: H, duration: 18, still: 16,
    label: "Pixel animation: five sealed bids arrive on the last morning, then open to the same amount",
    // Indoors, nothing drifts: text sits on one layer and its paper on
    // another, and a parallax difference slid labels off their folders.
    layers: [["bg", 0], ["fg", 0]],
    draw(Ls, t) {
      const b = Ls.bg, f = Ls.fg;
      b.rect(-8, 0, W + 16, H, "#e8eef1");
      for (let y = 0; y < H; y += 8) b.rect(-8, y, W + 16, 1, "#dfe7eb");
      // the portal: a server cabinet
      const px = 300;
      b.rect(px, 30, 48, 84, "#7f8d9b"); b.rect(px + 2, 32, 44, 80, "#98a5b2");
      for (let k = 0; k < 6; k++) {
        b.rect(px + 5, 37 + k * 12, 38, 9, "#6f7d8b");
        b.px(px, 36 + k * 11, (Math.floor(t * 3) + k) % 3 ? "#7fe0a0" : "#2e6b48");
      }
      b.text("TNTENDERS", px + 24, 18, C.ink, 1, "center");
      // the clock, 06:00 to 15:00 over the first eleven seconds
      const mins = Math.min(DAY1, Math.round(ease(DAY0, DAY1, 0.5, 11, t)));
      const hh = String(Math.floor(mins / 60)).padStart(2, "0"), mm = String(mins % 60).padStart(2, "0");
      b.rect(14, 10, 56, 16, C.paper); b.rect(14, 10, 56, 2, mins >= DAY1 ? C.red : C.ink);
      b.text(`${hh}:${mm}`, 42, 15, mins >= DAY1 ? C.red : C.ink, 1, "center");
      b.text(mins >= DAY1 ? "BIDDING CLOSED" : "06 AUG 2026", 14, 30, mins >= DAY1 ? C.red : "#59626e");
      // envelopes fly in at their real times
      const open = t > 12.5;
      bids.forEach((bd, i) => {
        const at = toMin(bd.submitted);
        const tArr = 0.5 + (11 - 0.5) * (at - DAY0) / (DAY1 - DAY0);
        const ex = Math.round(ease(-24, 30 + i * 28, tArr, tArr + 1.1, t));
        const ey = 52 + (i % 2) * 6;
        if (t < tArr) return;
        if (!open) {
          b.rect(ex, ey, 22, 15, C.paper); b.rect(ex, ey, 22, 1, C.paper2);
          for (let k = 0; k < 11; k++) { b.px(ex + k, ey + Math.floor(k / 1.6), C.paper2); b.px(ex + 21 - k, ey + Math.floor(k / 1.6), C.paper2); }
          b.rect(ex + 9, ey + 7, 4, 3, C.stamp);
          f.text(String(i + 1), ex + 3, ey + 4, "#7d8794");
        }
      });
      if (open) {
        const reveal = ease(0, 1, 12.5, 14.5, t);
        bids.forEach((bd, i) => {
          const y = 40 + i * 15;
          const x = 14;
          f.rect(x, y, 262, 13, C.paper);
          f.rect(x, y, 2, 13, i === 0 ? C.red : "#c9c2b0");
          // Names are shown whole: the row is wide enough for the longest.
          const name = (window.TNFirm ? window.TNFirm.display(bd.bidder) : bd.bidder).toUpperCase();
          f.text(name, x + 5, y + 3, C.ink);
          if (reveal > i / bids.length) {
            f.text("₹" + Number(bd.value).toLocaleString("en-IN", { minimumFractionDigits: 2 }), x + 258, y + 3, C.red, 1, "right");
          }
        });
        if (t > 15) f.text("ALL TIED AT L1", 145, 126, C.red, 2, "center");
      }
    },
  });
}

/* ---------- scene 3: the evaluation desk ---------- */

export function deskScene(host, data) {
  const W = 300, H = 150;
  const bids = (data.bids || []).slice().sort((a, b) => (a.value_num || 0) - (b.value_num || 0));
  return new PixelScene(host, {
    w: W, h: H, duration: 14, still: 12,
    label: "Pixel animation: at the evaluation desk the two cheapest bids are stamped not qualified",
    // Indoors, nothing drifts: text sits on one layer and its paper on
    // another, and a parallax difference slid labels off their folders.
    layers: [["bg", 0], ["fg", 0]],
    draw(Ls, t) {
      const b = Ls.bg, f = Ls.fg;
      b.rect(-8, 0, W + 16, H, "#efe9df");
      b.rect(-8, 98, W + 16, 52, "#a37b55"); b.rect(-8, 98, W + 16, 3, "#8c6745");
      // a window and a calendar on the wall
      b.rect(236, 12, 50, 34, "#bfe1ee"); b.rect(236, 28, 50, 2, C.trim); b.rect(260, 12, 2, 34, C.trim);
      b.rect(20, 14, 20, 22, C.paper); b.rect(20, 14, 20, 5, C.red); b.text("AUG", 22, 22, C.ink);
      // the six files on the desk, cheapest first
      bids.forEach((bd, i) => {
        const x = 8 + i * 48, y = 70;
        const rej = /^Rejected/.test(bd.status || "");
        const stamped = rej && t > 4 + i * 1.6;
        b.rect(x, y, 44, 34, "#f6e7b8"); b.rect(x, y, 44, 3, "#e3cf93");
        f.text(String(bd.pct || "").replace("-", "") + "%", x + 22, y + 8, C.ink, 1, "center");
        if (stamped) {
          mark(f, "x", x + 15, y + 15, (t - (4 + i * 1.6)) / 0.5, 2);
        } else if (!rej && t > 8.5) {
          mark(f, "tick", x + 13, y + 16, (t - 8.5 - i * 0.15) / 0.5, 2);
        }
      });
      // the stamp arm comes down on each rejected file in turn
      const rejIdx = bids.map((bd, i) => /^Rejected/.test(bd.status || "") ? i : -1).filter((i) => i >= 0);
      rejIdx.forEach((i) => {
        const tt = 4 + i * 1.6;
        if (t > tt - 0.8 && t < tt + 0.5) {
          const x = 8 + i * 48 + 15, y = Math.round(ease(26, 54, tt - 0.8, tt, t));
          f.rect(x + 5, y - 20, 4, 20, C.wood); f.rect(x, y, 14, 6, "#5c3a2a"); f.rect(x, y + 6, 14, 2, C.stamp);
        }
      });
      f.rect(-8, H - 13, W + 16, 13, "rgba(20,24,30,0.72)");
      f.text(t < 8.5 ? "TECHNICAL EVALUATION" : "4 BIDS LEFT, ALL AT -14.99%", 16, H - 10, "#f3efe4");
    },
  });
}

/* ---------- scene 4: one taxpayer, two shopfronts ---------- */

export function proxyScene(host, data) {
  const W = 320, H = 150;
  const a = (data.a_display || "D N CONSTRUCTION").toUpperCase();
  const bName = (data.b_display || "SATHIYA ENTERPRISES").toUpperCase();
  const gst = data.gstin || "";
  return new PixelScene(host, {
    w: W, h: H, duration: 12, still: 10,
    label: "Pixel animation: one man walks between two shopfronts that carry the same GST number",
    layers: [["sky", 0], ["fg", 1]],
    draw(Ls, t) {
      const s = Ls.sky, f = Ls.fg;
      sky(s, t, W + 16, H, 96);
      s.rect(-8, 96, W + 16, H - 96, "#cdbfa8");
      // two shops; names wrap onto two lines rather than being cut
      [[16, a, C.wallD], [176, bName, C.wallA]].forEach(([x, name, col]) => {
        f.rect(x, 30, 128, 74, col); f.rect(x - 2, 26, 132, 6, C.trim);
        f.rect(x + 6, 35, 116, 22, C.paper);
        f.wrapText(name, x + 64, 38, 18, C.ink, "center");
        f.rect(x + 12, 64, 28, 40, "#7b8a99"); f.rect(x + 66, 66, 48, 20, C.win);
      });
      f.rect(-8, 104, W + 16, H - 104, C.road); f.rect(-8, 104, W + 16, 3, C.curb);
      // the one man, walking between the two doors
      const phase = (t % 12) / 12;
      const x = Math.round(phase < 0.5 ? ease(40, 222, 0, 0.5, phase) : ease(222, 40, 0.5, 1, phase));
      worker(f, x, 78, 4);
      // the GST number they share
      f.rect(92, 116, 136, 22, C.paper); f.rect(92, 116, 136, 2, C.red);
      f.text("ONE GST NUMBER", 160, 120, "#59626e", 1, "center");
      f.text(gst, 160, 129, C.red, 1, "center");
    },
  });
}

/* Start a scene when it scrolls into view and pause it when it leaves, so
   a long page is not animating eight canvases nobody can see. */
export function autoplay(scene, host) {
  if (matchMedia("(prefers-reduced-motion: reduce)").matches) { scene.render(scene.still); return; }
  new IntersectionObserver((es) => es.forEach((e) => (e.isIntersecting ? scene.play() : scene.pause())),
                           { threshold: 0.1 }).observe(host);
}
