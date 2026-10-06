/* Snapshot (PNG) and recording (MP4, WebM fallback) of a chart or scene.
 *
 * Ported from ncrb.reclaimchennai.city's web/kit/capture.js, which took it
 * from the CPI map. Every saved file says what it is on its own: title,
 * subtitle, legend, notes, the source of the figures, and @reclaimchennai.
 *
 * Two kinds of source are drawn into a frame:
 *   * SVG charts, serialised with their computed styles written in as
 *     presentation attributes (a standalone SVG carries no stylesheet), then
 *     rasterised at the size they will be drawn;
 *   * canvases (the pixel-art scenes), copied with smoothing OFF so pixels
 *     stay square rather than blurring when scaled up.
 *
 * Exposed as window.TNCapture.create(...) so the classic scripts on /db can
 * use it as well as the blog's modules.
 */

import { fixWebmDuration } from "./webm.js";

const OUT_FPS = 30;
const CODECS = ["avc1.640028", "avc1.4d0028", "avc1.42003c", "avc1.42E01E"];
const MAX_SECONDS = 30;
const MIN_W = 1080;
const CHART_SCALE = 1.5;
const MAX_SNAP_PX = 4096;
const MAX_VIDEO_W = 1920;
const PAD = 48;
const SITE = "tenders.reclaimchennai.city";
const AUTHOR = "@reclaimchennai";
const FONT = 'system-ui, -apple-system, "Segoe UI", Roboto, sans-serif';

const INLINE_PROPS = [
  "fill", "fill-opacity", "stroke", "stroke-width", "stroke-opacity", "stroke-linejoin",
  "stroke-linecap", "stroke-dasharray", "stroke-dashoffset", "opacity", "font-family",
  "font-size", "font-weight", "text-anchor", "paint-order", "visibility", "letter-spacing",
  "dominant-baseline", "transform",
];
const KEEP_NONE = new Set(["fill", "stroke"]);

function cssVar(name) {
  return getComputedStyle(document.documentElement).getPropertyValue(name).trim();
}

function inlineStyles(src, clone) {
  const a = [src, ...src.querySelectorAll("*")];
  const b = [clone, ...clone.querySelectorAll("*")];
  for (let i = 0; i < a.length; i++) {
    const n = b[i];
    if (n.namespaceURI !== "http://www.w3.org/2000/svg") continue;
    const cs = getComputedStyle(a[i]);
    n.removeAttribute("style");
    n.removeAttribute("class");
    for (const p of INLINE_PROPS) {
      let v = cs.getPropertyValue(p);
      if (!v) continue;
      if (p === "transform") {
        // CSS transforms (entrance animations) are already finished by the
        // time anyone presses save; an in-flight one would freeze half-drawn.
        continue;
      }
      if (!KEEP_NONE.has(p) && (v === "none" || v === "normal" || v === "auto")) continue;
      n.setAttribute(p, v);
    }
  }
}

function rasterise(el, px = 1) {
  if (el instanceof HTMLCanvasElement) {
    return Promise.resolve({ img: el, w: el.clientWidth || el.width, h: el.clientHeight || el.height,
                             pixel: true });
  }
  const vb = el.viewBox.baseVal;
  const clone = el.cloneNode(true);
  // Mermaid diagrams carry their own <style> keyed on classes; stripping the
  // classes to inline computed styles would leave them unstyled.
  if (!el.hasAttribute("data-capture-raw")) inlineStyles(el, clone);
  clone.querySelectorAll("[data-capture-drop]").forEach((n) => n.remove());
  clone.setAttribute("xmlns", "http://www.w3.org/2000/svg");
  clone.setAttribute("width", Math.round(vb.width * px));
  clone.setAttribute("height", Math.round(vb.height * px));
  const xml = new XMLSerializer().serializeToString(clone);
  const img = new Image();
  img.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(xml)}`;
  return img.decode().then(() => ({ img, w: vb.width, h: vb.height }));
}

function wrap(ctx, text, maxW) {
  const words = String(text || "").split(/\s+/);
  const lines = [];
  let cur = "";
  for (const wd of words) {
    const t = cur ? `${cur} ${wd}` : wd;
    if (ctx.measureText(t).width > maxW && cur) { lines.push(cur); cur = wd; } else cur = t;
  }
  if (cur) lines.push(cur);
  return lines;
}

function sizeOf(el) {
  if (el instanceof HTMLCanvasElement) {
    return { w: el.clientWidth || el.width, h: el.clientHeight || el.height };
  }
  return { w: el.viewBox.baseVal.width, h: el.viewBox.baseVal.height };
}

export function createCapture({ getSources, meta, name = "tenders-chart" }) {
  const out = document.createElement("canvas");
  let locked = null;
  let lastSize = null;
  let recording = null;

  async function drawFrame({ video = false } = {}) {
    const info = meta();
    const srcs = getSources().filter(Boolean);
    const widest = Math.max(...srcs.map((s) => sizeOf(s).w), 600);
    let W = locked?.W ?? Math.max(MIN_W, Math.round(widest * CHART_SCALE + PAD * 2));
    if (video) W = Math.min(W, MAX_VIDEO_W);
    W += W % 2;
    const inner = W - PAD * 2;
    const ctx = out.getContext("2d");
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    // The year label is measured, not assumed: "all years" or "FY 2025-26" is
    // far wider than "2025", and a fixed allowance let it run over the title.
    ctx.font = `760 64px ${FONT}`;
    const yearW = info.year != null ? ctx.measureText(String(info.year)).width + 28 : 0;
    ctx.font = `700 40px ${FONT}`;
    const titleLines = wrap(ctx, info.title, inner - yearW);
    ctx.font = `400 22px ${FONT}`;
    const subLines = wrap(ctx, info.subtitle, inner);
    const headH = 46 + titleLines.length * 48 + subLines.length * 30 + 18;
    const scales = srcs.map((s) => Math.min(2.2, inner / sizeOf(s).w));
    const chartH = srcs.reduce((a, s, i) => a + sizeOf(s).h * scales[i] + 14, 0);
    ctx.font = `500 19px ${FONT}`;
    let legendRows = 0;
    if (info.legend?.length) {
      let x = 0; legendRows = 1;
      for (const l of info.legend) {
        const lw = 26 + ctx.measureText(l.label).width + 24;
        if (x + lw > inner) { legendRows++; x = 0; }
        x += lw;
      }
    }
    const legendH = legendRows ? legendRows * 30 + 8 : 0;
    ctx.font = `400 18px ${FONT}`;
    const noteLines = (info.notes || []).flatMap((t) => wrap(ctx, t, inner));
    const notesH = noteLines.length ? noteLines.length * 26 + 16 : 0;
    ctx.font = `400 17px ${FONT}`;
    const srcLines = wrap(ctx, info.source, inner);
    const footH = 34 + 32 + srcLines.length * 24 + 26;
    let H = locked?.H ?? Math.round(headH + chartH + legendH + notesH + footH);
    H += H % 2;
    const dpr = video ? 1 : Math.max(1, Math.min(3, Math.floor(MAX_SNAP_PX / Math.max(W, H))));
    const shots = await Promise.all(srcs.map((s, i) => rasterise(s, scales[i] * dpr)));
    if (out.width !== W * dpr || out.height !== H * dpr) { out.width = W * dpr; out.height = H * dpr; }
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    lastSize = { W, H };

    const panel = cssVar("--panel") || "#fff", ink = cssVar("--text") || "#111";
    const muted = cssVar("--muted") || "#666", faint = cssVar("--faint") || "#888";
    ctx.fillStyle = panel;
    ctx.fillRect(0, 0, W, H);
    let y = 50;
    ctx.textBaseline = "alphabetic"; ctx.textAlign = "left";
    ctx.fillStyle = faint; ctx.font = `650 19px ${FONT}`;
    ctx.fillText(String(info.kicker || "").toUpperCase(), PAD, y);
    if (info.year != null) {
      ctx.textAlign = "right"; ctx.fillStyle = cssVar("--accent") || "#2f6bff";
      ctx.font = `760 64px ${FONT}`;
      ctx.fillText(String(info.year), W - PAD, y + 56);
      ctx.textAlign = "left";
    }
    ctx.fillStyle = ink; ctx.font = `700 40px ${FONT}`;
    for (const l of titleLines) { y += 48; ctx.fillText(l, PAD, y); }
    ctx.fillStyle = muted; ctx.font = `400 22px ${FONT}`;
    for (const l of subLines) { y += 30; ctx.fillText(l, PAD, y); }
    y += 22;
    shots.forEach((c, i) => {
      const w = c.w * scales[i], h = c.h * scales[i];
      ctx.imageSmoothingEnabled = !c.pixel;
      ctx.imageSmoothingQuality = "high";
      ctx.drawImage(c.img, PAD, y, w, h);
      ctx.imageSmoothingEnabled = true;
      y += h + 14;
    });
    if (legendRows) {
      ctx.font = `500 19px ${FONT}`;
      let x = PAD; y += 8;
      for (const l of info.legend) {
        const lw = 26 + ctx.measureText(l.label).width + 24;
        if (x + lw > W - PAD) { x = PAD; y += 30; }
        ctx.fillStyle = l.color;
        ctx.beginPath();
        ctx.roundRect ? ctx.roundRect(x, y - 15, 18, 18, 4) : ctx.rect(x, y - 15, 18, 18);
        ctx.fill();
        ctx.fillStyle = muted; ctx.fillText(l.label, x + 26, y);
        x += lw;
      }
      y += 22;
    }
    if (noteLines.length) {
      ctx.fillStyle = muted; ctx.font = `400 18px ${FONT}`;
      y += 10;
      for (const l of noteLines) { y += 26; ctx.fillText(l, PAD, y); }
    }
    const fy = H - footH + 12;
    ctx.strokeStyle = cssVar("--line") || "#ccc"; ctx.lineWidth = 1.5;
    ctx.beginPath(); ctx.moveTo(PAD, fy); ctx.lineTo(W - PAD, fy); ctx.stroke();
    ctx.fillStyle = muted; ctx.font = `600 19px ${FONT}`;
    ctx.fillText(AUTHOR, PAD, fy + 40);
    ctx.textAlign = "right"; ctx.font = `550 19px ${FONT}`;
    ctx.fillText(SITE, W - PAD, fy + 40);
    ctx.textAlign = "left"; ctx.font = `400 17px ${FONT}`; ctx.fillStyle = faint;
    let sy = fy + 72;
    for (const l of srcLines) { ctx.fillText(l, PAD, sy); sy += 24; }
    return out;
  }

  function stamp() {
    const d = new Date(), p = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`;
  }
  async function deliver(blob, fname) {
    const file = new File([blob], fname, { type: blob.type });
    if (navigator.canShare?.({ files: [file] }) && matchMedia("(pointer: coarse)").matches) {
      try { await navigator.share({ files: [file] }); return "shared"; } catch { /* fall through */ }
    }
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url; a.download = fname; a.rel = "noopener";
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 20000);
    return "saved";
  }

  async function snapshot() {
    const c = await drawFrame();
    const blob = await new Promise((r) => c.toBlob(r, "image/png"));
    if (!blob) throw new Error("could not encode the picture");
    return deliver(blob, `${name}-${stamp()}.png`);
  }

  async function pickCodec(width, height) {
    for (const codec of CODECS) {
      const config = { codec, width, height, bitrate: 8_000_000, framerate: OUT_FPS, avc: { format: "avc" } };
      try { if ((await VideoEncoder.isConfigSupported(config)).supported) return config; } catch { /* next */ }
    }
    return null;
  }

  async function recordMp4({ frames, onFrame, onProgress }) {
    if (typeof VideoEncoder === "undefined" || typeof VideoFrame === "undefined" ||
        typeof Mp4Muxer === "undefined") return null;
    await onFrame(0);
    const first = await drawFrame({ video: true });
    locked = lastSize;
    const config = await pickCodec(first.width, first.height);
    if (!config) return null;
    const target = new Mp4Muxer.ArrayBufferTarget();
    const muxer = new Mp4Muxer.Muxer({ target, video: { codec: "avc", width: first.width, height: first.height,
                                                        frameRate: OUT_FPS }, fastStart: "in-memory" });
    let failure = null, n = 0;
    const enc = new VideoEncoder({ output: (chunk, m) => muxer.addVideoChunk(chunk, m), error: (e) => { failure = e; } });
    enc.configure(config);
    for (let i = 0; i < frames && !recording.stop && !failure; i++) {
      if (i) await onFrame(i);
      const c = await drawFrame({ video: true });
      const f = new VideoFrame(c, { timestamp: Math.round((i * 1e6) / OUT_FPS), duration: Math.round(1e6 / OUT_FPS) });
      enc.encode(f, { keyFrame: i % (OUT_FPS * 2) === 0 });
      f.close(); n++;
      onProgress?.(i / frames);
      while (enc.encodeQueueSize > 20 && !failure) await new Promise((r) => setTimeout(r, 4));
    }
    try { await enc.flush(); muxer.finalize(); } catch (e) { failure = e; }
    try { enc.close(); } catch { /* closed */ }
    if (failure || n < 2) return null;
    return new Blob([target.buffer], { type: "video/mp4" });
  }

  async function recordMediaRecorder({ frames, onFrame, onProgress }) {
    if (typeof MediaRecorder === "undefined") throw new Error("this browser cannot record video");
    await onFrame(0);
    const first = await drawFrame({ video: true });
    locked = lastSize;
    const surface = document.createElement("canvas");
    surface.width = first.width; surface.height = first.height;
    const sctx = surface.getContext("2d");
    sctx.drawImage(out, 0, 0);
    const stream = surface.captureStream(OUT_FPS);
    const mime = ["video/mp4;codecs=avc1", "video/mp4", "video/webm;codecs=vp9", "video/webm"]
      .find((m) => MediaRecorder.isTypeSupported?.(m)) || "";
    const rec = new MediaRecorder(stream, { ...(mime ? { mimeType: mime } : {}), videoBitsPerSecond: 6_000_000 });
    const chunks = [];
    rec.ondataavailable = (e) => { if (e.data.size) chunks.push(e.data); };
    const done = new Promise((res) => { rec.onstop = res; });
    rec.start();
    const t0 = performance.now();
    for (let i = 0; i < frames && !recording.stop; i++) {
      if (i) await onFrame(i);
      await drawFrame({ video: true });
      sctx.drawImage(out, 0, 0);
      onProgress?.(i / frames);
      const wait = t0 + ((i + 1) * 1000) / OUT_FPS - performance.now();
      if (wait > 0) await new Promise((r) => setTimeout(r, wait));
    }
    const elapsed = performance.now() - t0;
    rec.stop(); await done;
    stream.getTracks().forEach((t) => t.stop());
    if (!chunks.length) throw new Error("the recorder produced no frames");
    let blob = new Blob(chunks, { type: chunks[0].type || mime || "video/webm" });
    if (blob.type.includes("webm")) blob = await fixWebmDuration(blob, elapsed);
    return blob;
  }

  async function record(opts) {
    recording = { stop: false };
    try {
      let blob = await recordMp4(opts);
      if (!blob) { locked = null; blob = await recordMediaRecorder(opts); }
      if (!blob?.size) throw new Error("the recorder produced no frames");
      return deliver(blob, `${name}-${stamp()}.${blob.type.includes("mp4") ? "mp4" : "webm"}`);
    } finally { recording = null; locked = null; }
  }

  return {
    snapshot, record, drawFrame,
    stop() { if (recording) recording.stop = true; },
    get recording() { return !!recording; },
    fps: OUT_FPS, maxSeconds: MAX_SECONDS,
  };
}

/* A capture bar: Snapshot and Record buttons for one figure.
 *
 *   attachBar(host, {
 *     getSources: () => [svgOrCanvas, ...],
 *     meta: () => ({kicker, title, subtitle, legend, notes, source, year}),
 *     name: "file-stem",
 *     frames: 180,                 // optional; omit for snapshot only
 *     onFrame: async (i) => {...}, // draw frame i of the recording
 *     after: () => {...},          // restore the live view afterwards
 *   })
 */
export function attachBar(host, opts) {
  const cap = createCapture(opts);
  const bar = document.createElement("div");
  bar.className = "cap-bar";
  bar.innerHTML =
    '<button type="button" class="cap-btn" data-act="snap" title="Save a picture of this, with its title and sources">' +
    '<svg viewBox="0 0 20 20" width="14" height="14" aria-hidden="true"><path fill="currentColor" d="M7 3h6l1 2h3a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1h3l1-2Zm3 4a4 4 0 1 0 0 8 4 4 0 0 0 0-8Zm0 2a2 2 0 1 1 0 4 2 2 0 0 1 0-4Z"/></svg>' +
    "<span>Snapshot</span></button>" +
    (opts.frames ? '<button type="button" class="cap-btn" data-act="rec" title="Record this as a video">' +
      '<svg viewBox="0 0 20 20" width="14" height="14" aria-hidden="true"><circle cx="10" cy="10" r="6" fill="currentColor"/></svg>' +
      "<span>Record</span></button>" : "");
  host.prepend(bar);
  bar.addEventListener("click", async (e) => {
    const b = e.target.closest(".cap-btn");
    if (!b) return;
    const label = b.querySelector("span");
    if (b.dataset.act === "rec" && cap.recording) { cap.stop(); return; }
    const was = label.textContent;
    try {
      if (b.dataset.act === "snap") {
        label.textContent = "Saving…";
        await cap.snapshot();
      } else {
        b.classList.add("is-rec");
        await cap.record({
          frames: opts.frames, onFrame: opts.onFrame,
          onProgress: (p) => { label.textContent = `Stop · ${Math.round(p * 100)}%`; },
        });
      }
    } catch (err) {
      label.textContent = "Could not save";
      setTimeout(() => { label.textContent = was; }, 2500);
      return;
    } finally {
      b.classList.remove("is-rec");
      opts.after?.();
    }
    label.textContent = was;
  });
  return cap;
}

window.TNCapture = { createCapture, attachBar };
