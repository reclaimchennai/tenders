"""Second-pass OCR for tntenders.gov.in evaluation summaries, for a Colab A100.

WHY THIS AND NOT A GENERIC OCR
------------------------------
The documents are few in kind and known exactly:

  * finsummary_*.pdf / techsummary_*.pdf: one table, "Sl.No | Bidder Name
    (GSTN-...) BID ID | Estimated Rate | Quoted Percentage | Quoted Amount |
    in words", then "Lowest Amount Quoted BY: ...", then a digital signature
    block. Many are printed, signed, then PHOTOGRAPHED: rotated a few
    degrees, curled, shadowed (see 2022_CoC_243151_1).
  * finance_*.pdf: a single typed remark ("Five Tenders received L1 is
    Awarded") and a signature.

So the pipeline is tailored to that, in three stages:

  1. Page prep. Render at 300 dpi (GST numbers are 15 small characters; at
     150 dpi "Z" and "2" merge). PaddleOCR-VL's own orientation classifier
     and unwarping model straighten photographed pages.
  2. Read. PaddleOCR-VL (0.9B) leads the 2026 open table benchmarks
     (OmniDocBench) and returns tables as HTML, keeping each bidder on its
     own row — the failure that made the first pass unusable for pairing a
     name with its registration.
  3. Check every row against three things that cannot all be wrong together:
       a. GSTIN checksum (mod-36). An invalid number is retried with the
          usual OCR confusions (2/Z, 0/O, 1/I, 5/S, 8/B, 6/G) and accepted
          only if exactly one variant is valid.
       b. Arithmetic: estimate x (1 + pct/100) = amount, to the rupee.
       c. Anchors: the archive already knows every bid amount for the tender
          (manifest.jsonl). An amount that matches a recorded bid ties the
          row to the bidder the portal recorded, independent of how the name
          was read.
     Rows failing all three are flagged, never silently kept.

  Stage 2 (optional, separate runtime): pages with flagged rows are re-read by
  Qwen2.5-VL-7B through vLLM with a fixed JSON schema, and the same checks
  decide between the two readings.

HOW TO RUN (Colab, A100 runtime)
--------------------------------
  Cell 1:
    from google.colab import drive; drive.mount('/content/drive')
    !pip -q install pymupdf beautifulsoup4 lxml
    !pip -q install paddlepaddle-gpu==3.2.1 -i https://www.paddlepaddle.org.cn/packages/stable/cu126/
    !pip -q install -U "paddleocr[doc-parser]>=3.4.0"
  Cell 2 (copy this file to the runtime, then):
    !python tender_ocr.py smoke            # one shard, 5 documents: check output
    !python tender_ocr.py run              # everything; resumable, safe to re-run
  Stage 2, in a FRESH runtime (vLLM and paddle do not share CUDA libs well):
    !pip -q install vllm pymupdf
    !python tender_ocr.py recheck

Paths default to the layout ocr_bundle.py writes; override IN_DIR / OUT_DIR
below if your Drive mounts the backup elsewhere. Output is one JSONL per shard
in OUT_DIR, which is all the archive needs back.

Budget: a shard is written as soon as it finishes, so stopping at any point
loses at most one shard of work. Roughly 1-2 pages/s with the native backend
on an A100.
"""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import sys
import time
import zipfile
from pathlib import Path

IN_DIR = Path(os.environ.get(
    "OCR_IN", "/content/drive/MyDrive/reclaimchennai-backup/nia/ocr-v2/in"))
OUT_DIR = Path(os.environ.get(
    "OCR_OUT", "/content/drive/MyDrive/reclaimchennai-backup/nia/ocr-v2/out"))
WORK = Path("/content/work")
DPI = 300

# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------

_A = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_GSTIN = re.compile(r"\b(\d{2}[A-Z0-9]{10}[0-9A-Z][Z2][0-9A-Z])\b")
_CONFUSE = {"2": "Z", "Z": "2", "0": "O", "O": "0", "1": "I", "I": "1",
            "5": "S", "S": "5", "8": "B", "B": "8", "6": "G", "G": "6"}


def gstin_ok(g: str) -> bool:
    if len(g) != 15 or any(c not in _A for c in g):
        return False
    s = 0
    for i, ch in enumerate(g[:14]):
        p = _A.index(ch) * (1 if i % 2 == 0 else 2)
        s += p // 36 + p % 36
    return _A[(36 - s % 36) % 36] == g[14] and re.fullmatch(
        r"\d{2}[A-Z]{5}\d{4}[A-Z][0-9A-Z]Z[0-9A-Z]", g) is not None


def gstin_fix(g: str) -> tuple[str, str]:
    """(gstin, how): 'valid', 'corrected', or 'invalid'."""
    g = re.sub(r"\s+", "", g.upper())
    if gstin_ok(g):
        return g, "valid"
    found = set()
    for i, ch in enumerate(g):
        alt = _CONFUSE.get(ch)
        if alt:
            cand = g[:i] + alt + g[i + 1:]
            if gstin_ok(cand):
                found.add(cand)
    if len(found) == 1:
        return found.pop(), "corrected"
    return g, "invalid"


_NUM = re.compile(r"-?\d[\d,]*\.\d{1,2}|-?\d+")


def numbers(text: str) -> list[float]:
    out = []
    for m in _NUM.finditer(text):
        try:
            out.append(float(m.group(0).replace(",", "")))
        except ValueError:
            pass
    return out


def row_from_text(text: str, anchors: dict) -> dict | None:
    """One bidder row, read and checked."""
    m = re.search(r"\(?\s*GSTN?\s*[-:]?\s*([0-9A-Z \n]{13,20}|NA)\s*\)?", text, re.I)
    name = text[:m.start()] if m else text
    name = re.sub(r"^\s*\d{1,3}(\.\d{2})?\s*", "", name)
    name = re.sub(r"^[^A-Za-z0-9]+", "", name).strip(" .,-()|")
    gst, how = (None, "absent")
    if m and m.group(1).strip().upper() != "NA":
        gst, how = gstin_fix(m.group(1))
    nums = numbers(text[m.end():] if m else text)
    est = pct = amt = None
    # The row reads estimate, percentage, amount. Find the triple that
    # satisfies the arithmetic rather than trusting column positions.
    for i in range(len(nums) - 2):
        e, p, a = nums[i], nums[i + 1], nums[i + 2]
        if e > 0 and -100 < p < 100 and abs(e * (1 + p / 100) - a) <= max(1.0, a * 1e-5):
            est, pct, amt = e, p, a
            break
    if amt is None:
        big = [x for x in nums if x > 1000]
        amt = big[-1] if big else None
    # Several recorded bids can share one amount — identical quoting is the
    # very thing being investigated — so an amount alone can tie a row to the
    # wrong firm. Among bids at that amount, the name decides; if it cannot,
    # the row is marked ambiguous rather than guessed.
    anchor, ambiguous = None, False
    same = [b["bidder"] for b in anchors.get("bids", [])
            if b.get("value") and amt and abs(b["value"] - amt) < 0.6]
    if len(same) == 1:
        anchor = same[0]
    elif same:
        import difflib
        key = re.sub(r"[^a-z0-9]", "", name.lower())
        scored = sorted(((difflib.SequenceMatcher(None, key, re.sub(
            r"[^a-z0-9]", "", b.lower())).ratio(), b) for b in same), reverse=True)
        if scored[0][0] >= 0.6 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.2):
            anchor = scored[0][1]
        else:
            ambiguous = True
    if not name and not gst and amt is None:
        return None
    return {"name": name[:160], "gstin": gst, "gstin_check": how,
            "estimate": est, "pct": pct, "amount": amt,
            "arithmetic_ok": est is not None, "anchor_bidder": anchor,
            "anchor_ambiguous": ambiguous,
            "trusted": bool(anchor) or (est is not None and how in ("valid", "corrected"))}


def rows_from_html(html: str, anchors: dict) -> list[dict]:
    from bs4 import BeautifulSoup
    out = []
    for tr in BeautifulSoup(html, "lxml").find_all("tr"):
        cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
        line = " ".join(cells)
        if re.search(r"GSTN|BID ID", line, re.I) or len(numbers(line)) >= 3:
            r = row_from_text(line, anchors)
            if r and (r["gstin"] or r["amount"]):
                out.append(r)
    return out


def remarks(text: str) -> dict:
    return {
        "lowest": (re.search(r"Lowest Amount Quoted BY:\s*([^\n]+)", text) or [None, None])[1],
        "signed_by": (re.search(r"Digitally signed by\s*([^\n]+)", text) or [None, None])[1],
        "signed_at": (re.search(r"Date:\s*([0-9.:\s]+IST)", text) or [None, None])[1],
        "first_line": next((l.strip() for l in text.splitlines() if l.strip()), "")[:200],
    }


# ---------------------------------------------------------------------------
# Stage 1
# ---------------------------------------------------------------------------

def render(pdf: Path) -> list[Path]:
    import fitz
    out = []
    with fitz.open(pdf) as doc:
        for i, page in enumerate(doc):
            png = pdf.with_suffix(f".p{i + 1}.png")
            page.get_pixmap(dpi=DPI).save(png)
            out.append(png)
    return out


def make_pipeline():
    from paddleocr import PaddleOCRVL
    server = os.environ.get("OCR_VLLM_URL")
    kw = {"vl_rec_backend": "vllm-server", "vl_rec_server_url": server} if server else {}
    for extra in ({"use_doc_orientation_classify": True, "use_doc_unwarping": True}, {}):
        try:
            return PaddleOCRVL(**kw, **extra)
        except TypeError:
            continue
    return PaddleOCRVL(**kw)


def read_page(pipe, png: Path) -> tuple[str, list[str]]:
    """(markdown/plain text, [table html]) for one page image."""
    md, tables = "", []
    for res in pipe.predict(str(png)):
        j = res.json if isinstance(res.json, dict) else json.loads(res.json)
        j = j.get("res", j)
        for blk in j.get("parsing_res_list", []) or []:
            content = blk.get("block_content") or blk.get("content") or ""
            label = blk.get("block_label") or blk.get("label") or ""
            if "table" in label.lower() or "<table" in content:
                tables.append(content)
            md += content + "\n"
        try:
            md = md or res.markdown.get("markdown_texts", "")
        except Exception:
            pass
    return md, tables


def process_shard(pipe, zpath: Path, limit: int = 0) -> Path:
    out = OUT_DIR / (zpath.stem + ".jsonl")
    tmp = WORK / zpath.stem
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    with zipfile.ZipFile(zpath) as z:
        z.extractall(tmp)
    manifest = [json.loads(l) for l in (tmp / "manifest.jsonl").read_text().splitlines() if l]
    if limit:
        manifest = manifest[:limit]
    lines = []
    for m in manifest:
        t0 = time.time()
        rec = {"document_id": m["document_id"], "tender_id": m["tender_id"],
               "filename": m["filename"], "pages": [], "rows": [], "engine": "paddleocr-vl"}
        try:
            for i, png in enumerate(render(tmp / m["file"])):
                text, tables = read_page(pipe, png)
                rec["pages"].append({"page": i + 1, "text": text[:20000]})
                for h in tables:
                    rec["rows"] += rows_from_html(h, m)
                if not tables:
                    for line in text.splitlines():
                        if re.search(r"GSTN|BID ID", line, re.I):
                            r = row_from_text(line, m)
                            if r:
                                rec["rows"].append(r)
            rec["remarks"] = remarks("\n".join(p["text"] for p in rec["pages"]))
            rec["needs_recheck"] = any(not r["trusted"] for r in rec["rows"]) or (
                m["filename"].startswith("finsummary") and not rec["rows"])
        except Exception as exc:  # one bad PDF never stops a shard
            rec["error"] = f"{type(exc).__name__}: {exc}"[:400]
            rec["needs_recheck"] = True
        rec["seconds"] = round(time.time() - t0, 2)
        lines.append(json.dumps(rec, ensure_ascii=False))
    part = out.with_suffix(".part")
    part.write_text("\n".join(lines) + "\n")
    part.rename(out)          # a shard is only "done" once fully written
    shutil.rmtree(tmp, ignore_errors=True)
    return out


def run(smoke: bool = False) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    WORK.mkdir(parents=True, exist_ok=True)
    pipe = make_pipeline()
    shards = sorted(IN_DIR.glob("*.zip"))
    print(f"{len(shards)} shards in {IN_DIR}")
    t0 = time.time(); docs = 0
    for z in shards:
        if (OUT_DIR / (z.stem + ".jsonl")).exists() and not smoke:
            continue
        local = WORK / z.name
        shutil.copy(z, local)           # Drive FUSE is slow for zip seeks
        out = process_shard(pipe, local, limit=5 if smoke else 0)
        local.unlink()
        n = sum(1 for _ in open(out))
        docs += n
        rate = docs / max(time.time() - t0, 1)
        print(f"{z.name}: {n} documents  ({rate:.2f} docs/s overall)", flush=True)
        if smoke:
            print(open(out).readline()[:3000])
            out.unlink()
            return


# ---------------------------------------------------------------------------
# Stage 2: re-read flagged pages with a VLM and a fixed schema
# ---------------------------------------------------------------------------

PROMPT = """This is a page from a Tamil Nadu government e-procurement evaluation
summary. Return ONLY JSON:
{"rows":[{"sl":"1.00","bidder":"exact name as printed","gstin":"15 characters or NA",
"bid_id":"digits or null","estimate":number,"quoted_percentage":number,"amount":number}],
"lowest_quoted_by":"text or null","remark":"any typed remark, verbatim, or null",
"signed_by":"text or null","signed_date":"text or null"}
Copy characters exactly; do not correct spellings. A GSTIN is 2 digits, 10
characters of PAN, 1 character, the letter Z, 1 character. Use null when unreadable."""


def recheck() -> None:
    import fitz
    from vllm import LLM, SamplingParams
    llm = LLM(model="Qwen/Qwen2.5-VL-7B-Instruct", max_model_len=8192,
              limit_mm_per_prompt={"image": 1})
    sp = SamplingParams(temperature=0, max_tokens=2048)
    for res_file in sorted(OUT_DIR.glob("*.jsonl")):
        out2 = res_file.with_suffix(".recheck.jsonl")
        if out2.exists() or res_file.name.endswith(".recheck.jsonl"):
            continue
        flagged = [json.loads(l) for l in open(res_file) if l.strip()]
        flagged = [r for r in flagged if r.get("needs_recheck")]
        if not flagged:
            out2.write_text("")
            continue
        zsrc = IN_DIR / (res_file.stem + ".zip")
        with zipfile.ZipFile(zsrc) as z:
            man = {json.loads(l)["document_id"]: json.loads(l)
                   for l in z.read("manifest.jsonl").decode().splitlines() if l}
            lines = []
            for r in flagged:
                m = man[r["document_id"]]
                pdf = fitz.open(stream=z.read(m["file"]), filetype="pdf")
                rows, extra = [], {}
                for page in pdf:
                    png = page.get_pixmap(dpi=200).tobytes("png")
                    from PIL import Image
                    img = Image.open(io.BytesIO(png))
                    o = llm.chat([{"role": "user", "content": [
                        {"type": "image_pil", "image_pil": img},
                        {"type": "text", "text": PROMPT}]}], sp)[0].outputs[0].text
                    try:
                        j = json.loads(o[o.find("{"):o.rfind("}") + 1])
                    except Exception:
                        continue
                    for x in j.get("rows", []):
                        line = (f"{x.get('bidder','')} (GSTN-{x.get('gstin') or 'NA'}) "
                                f"{x.get('estimate','')} {x.get('quoted_percentage','')} "
                                f"{x.get('amount','')}")
                        rr = row_from_text(line, m)
                        if rr:
                            rows.append(rr)
                    extra = {k: j.get(k) for k in ("lowest_quoted_by", "remark",
                                                   "signed_by", "signed_date")}
                lines.append(json.dumps({"document_id": r["document_id"],
                                         "tender_id": r["tender_id"], "engine": "qwen2.5-vl-7b",
                                         "rows": rows, "remarks": extra}, ensure_ascii=False))
        out2.write_text("\n".join(lines) + "\n")
        print(f"{res_file.name}: rechecked {len(lines)}", flush=True)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "smoke"
    {"smoke": lambda: run(smoke=True), "run": run, "recheck": recheck}[cmd]()
