"""The Open Graph share card for /db/blog/1 (1200x630 PNG), rendered with PIL.

Same frame as the per-tender cards (sharecard.py): the dark ground, the
pixel-dashed rule across the top, "TN TENDERS MIRROR" in the pixel font, a big
sans title, chips of facts, the address in pixels at the foot. Two things are
its own:

  * the facts are the post's headline numbers, computed from the archive the
    same way the page computes them, so the card can never claim a figure the
    page has since revised;
  * a pixel vignette of the story, drawn from the same sprites as the page's
    road-cut scene: houses, a small gopuram, the trench and the contract worker.

Cached like the tender cards: the PNG stores a token of the numbers it was drawn
from, and a changed number or a bumped RENDER_VERSION redraws it.
"""

from __future__ import annotations

import hashlib
from pathlib import Path

from .sharecard import (ACCENT, BG, FAINT, GOLD, GOLD_LINE, LINE, MUTED, PAD, TEXT, H, W,
                        _pixel_font, _sans, _tracked, _wrap)

RENDER_VERSION = 1
TITLE = "Anatomy of a tender scam"
DEK = "One road cut in Ward 181, followed from trench to tender. Then the whole city, from the Corporation's own bid records."


def facts(blog: dict) -> list[dict]:
    m = blog.get("metrics", {})
    g = blog.get("grid") or {}
    bids = sum(len(t["bids"]) for t in g.get("tenders", []))
    line = sum(1 for t in g.get("tenders", []) for b in t["bids"]
               if b.get("pct") is not None and (abs(b["pct"] - 4.99) <= 0.02
                                                or abs(b["pct"] - 14.99) <= 0.02
                                                or abs(b["pct"] - 15) <= 0.02))
    out = [
        {"text": f"{m.get('thresholds', {}).get('value', '')} identical bids · "
                 f"{m.get('thresholds', {}).get('base', '').split(' ')[0]} elsewhere", "tone": "money"},
        {"text": f"Ward 181: {line} of {bids} bids at 4.99% or 14.99%", "tone": "money"},
        {"text": f"{m.get('lowrej', {}).get('value', '')} cheaper bids rejected", "tone": "plain"},
    ]
    so = (blog.get("same_owner") or [{}])[0]
    if so.get("together"):
        out.append({"text": f"One GST number, two bidders, {so['together']} tenders", "tone": "plain"})
    return out


def token(blog: dict) -> str:
    raw = f"{RENDER_VERSION}|" + "|".join(f["text"] for f in facts(blog))
    return hashlib.sha1(raw.encode()).hexdigest()[:12]


def _chip(d, x, y, text, tone, font):
    tw = d.textlength(text, font=font)
    w = int(tw + 36)
    line = GOLD_LINE if tone == "money" else LINE
    ink = GOLD if tone == "money" else MUTED
    d.rounded_rectangle([x, y, x + w, y + 44], radius=10, outline=line, width=2)
    d.text((x + 18, y + 10), text, font=font, fill=ink)
    return w


# The contract worker from pixel.js, row for row: vest, towel, checked lungi.
_WORKER = ["....hhhh....", "...hhhhhh...", "...hssssh...", "...sssssss..", "...sssess...",
           "....ssss....", ".....ss.....", "...tvvvvvv..", "..ttvvvvvvs.", "..tvvvvvvvs.",
           "..svvvvvvs..", "...vvvvvv...", "...LlLlLl...", "...lLlLlL...", "...LlLlLl...",
           "...lLlLlL...", "....s..s....", "....s..s....", "...ss..ss..."]
_WPAL = {"h": (28, 27, 27), "s": (138, 85, 52), "e": (116, 69, 42), "v": (243, 241, 234),
         "t": (214, 84, 76), "L": (61, 104, 168), "l": (223, 231, 243)}


def _vignette(img, x0, y0, sc=5):
    """A 64x48-pixel street, drawn at `sc` screen pixels per scene pixel."""
    from PIL import ImageDraw
    d = ImageDraw.Draw(img)

    def px(x, y, w, h, col):
        d.rectangle([x0 + x * sc, y0 + y * sc, x0 + (x + w) * sc - 1, y0 + (y + h) * sc - 1], fill=col)

    px(0, 0, 64, 18, (191, 225, 238)); px(0, 18, 64, 10, (217, 238, 243))
    px(6, 4, 9, 2, (255, 255, 255)); px(40, 7, 7, 2, (255, 255, 255))
    # houses either side of a small temple
    px(0, 14, 22, 14, (241, 211, 168)); px(3, 17, 3, 3, (92, 111, 128)); px(12, 17, 3, 3, (245, 217, 139))
    px(14, 11, 4, 3, (44, 47, 51))
    px(56, 12, 8, 16, (243, 198, 192)); px(58, 15, 3, 3, (92, 111, 128))
    # gopuram: tiers narrowing upward, squeezed between the houses
    ochre, cream, band = (226, 178, 93), (244, 227, 189), (201, 86, 63)
    px(34, 22, 22, 6, cream); px(34, 21, 22, 1, band); px(42, 24, 6, 4, (122, 75, 42))
    for k in range(6):
        tw = 18 - k * 3
        tx = 45 - tw // 2
        px(tx, 21 - (k + 1) * 3, tw, 3, cream if k % 2 else ochre)
        px(tx, 21 - (k + 1) * 3 + 2, tw, 1, band)
    px(43, 1, 4, 2, ochre); px(44, 0, 2, 1, (217, 166, 58))
    px(22, 16, 12, 12, (207, 227, 198)); px(25, 19, 3, 3, (92, 111, 128))
    # road, kerb, the trench with its pipe, the soil pile
    px(0, 28, 64, 1, (169, 164, 154)); px(0, 29, 64, 19, (110, 114, 119))
    for x in range(2, 64, 9):
        px(x, 44, 5, 1, (236, 235, 230))
    px(24, 29, 16, 10, (143, 100, 64)); px(25, 30, 14, 8, (93, 67, 41))
    px(25, 35, 14, 3, (63, 134, 216)); px(42, 27, 3, 2, (180, 136, 87)); px(41, 28, 5, 1, (180, 136, 87))
    # the worker on the road beside the trench, with his shovel
    for j, row in enumerate(_WORKER):
        for i, ch in enumerate(row):
            if ch in _WPAL:
                px(8 + i, 23 + j, 1, 1, _WPAL[ch])
    for k in range(8):
        px(19 + k // 2, 31 + k, 1, 1, (134, 89, 47))
    px(22, 38, 3, 2, (163, 171, 179))


def render(blog: dict, out_path: Path) -> Path:
    from PIL import Image, ImageDraw
    from PIL.PngImagePlugin import PngInfo

    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    for x in range(0, W, 18):
        d.rectangle([x, 0, x + 10, 5], fill=ACCENT)
    _tracked(d, (PAD, 46), "TN TENDERS MIRROR", _pixel_font(20), ACCENT, 6)
    _tracked(d, (PAD + 470, 50), "INVESTIGATION", _pixel_font(14), FAINT, 4)

    _vignette(img, 820, 104, 5)
    d.rectangle([819, 103, 820 + 64 * 5, 104 + 48 * 5], outline=LINE, width=2)

    title_font = _sans(50, True)
    y = 110
    for line in _wrap(d, TITLE, title_font, 720, 2):
        d.text((PAD, y), line, font=title_font, fill=TEXT)
        y += 62
    dek_font = _sans(24, False)
    for line in _wrap(d, DEK, dek_font, 720, 3):
        d.text((PAD, y + 8), line, font=dek_font, fill=MUTED)
        y += 33

    _tracked(d, (PAD, 368), "WHAT THE RECORDS SHOW", _pixel_font(13), FAINT, 4)
    chip_font = _sans(21, True)
    x, cy = PAD, 394
    for f in facts(blog):
        w = d.textlength(f["text"], font=chip_font) + 36
        if x > PAD and x + w > W - PAD:
            x, cy = PAD, cy + 56
        x += _chip(d, x, cy, f["text"], f["tone"], chip_font) + 12

    _tracked(d, (PAD, H - 54), "tenders.reclaimchennai.city/db/blog/1", _pixel_font(17), ACCENT, 3)

    meta = PngInfo()
    meta.add_text("og-token", token(blog))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_path, "PNG", pnginfo=meta)
    return out_path


def is_fresh(path: Path, blog: dict) -> bool:
    if not path.exists():
        return False
    from PIL import Image
    try:
        with Image.open(path) as im:
            return im.info.get("og-token") == token(blog)
    except Exception:  # noqa: BLE001
        return False
