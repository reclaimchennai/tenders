"""Ingest the Tamil Nadu Transparency in Tenders Act, 1998, the Rules, 2000
and the PPP Procurement Rules, 2012 from the official consolidated edition
that tntenders.gov.in links as "TN Tenders Act" (amended up to 9 July 2024).

    python scripts/law_ingest.py            # download, OCR, parse
    python scripts/law_ingest.py --parse    # re-parse existing OCR only

Why OCR: the PDF's text layer carries the table of contents clipped off-page
underneath most body pages, so every text extractor (pdfplumber, pdftotext)
returns the two interleaved. The rendered page is clean, and Tesseract on a
300 dpi render of this typeset book is near-perfect.

Output: src/tenders/data/tntt_law.json, one record per section or rule, with
its text, the amendment footnotes printed under it, and the page it starts on.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / "data" / "law"
PDF_URL = "https://tntenders.gov.in//TNTIT_Act_Amt_upto_09.07.2024.pdf"
PDF = WORK / "TNTIT_Act_Amt_upto_09.07.2024.pdf"
OUT = ROOT / "src" / "tenders" / "data" / "tntt_law.json"

DOCS = {
    "act1998": "Tamil Nadu Transparency in Tenders Act, 1998",
    "rules2000": "Tamil Nadu Transparency in Tenders Rules, 2000",
    "ppp2012": "Tamil Nadu Transparency in Tenders (Public Private Partnership Procurement) Rules, 2012",
}

HEADING = re.compile(r"^(\d{1,2}(?:-[A-Z])?)\.\s+([A-Z][^\n]{2,140}?)\s?\.?\s?[-—–]\s?(.*)$")
FOOTNOTE = re.compile(r"^\s*[\d°%*#®©]{1,3}\s*(?:[A-Z][a-z]+ )?(Substituted|substituted|Inserted|inserted|"
                      r"Added|added|Omitted|omitted|Mmserted|mserted|Renumbered|Amended)\b")
PAGE_FOOT = re.compile(r"^\s*(?:[\[\(f{]\s*\w{0,3}\s*[\)\]}]|L\s?J|LJ|\(\s*\d+\s*\)|\d{1,3}|[ivx]+)\s*$")
TOC = re.compile(r"\.{6,}|…{3,}")


def download_and_ocr() -> None:
    WORK.mkdir(parents=True, exist_ok=True)
    if not PDF.exists():
        subprocess.run(["curl", "-sSfL", "-A", "Mozilla/5.0", "-o", str(PDF), PDF_URL], check=True)
    ocr = WORK / "ocr"
    ocr.mkdir(exist_ok=True)
    subprocess.run(["pdftoppm", "-r", "300", "-gray", "-png", str(PDF), str(ocr / "p")], check=True)
    pngs = sorted(ocr.glob("p-*.png"))
    for png in pngs:
        txt = png.with_suffix(".txt")
        if not txt.exists():
            subprocess.run(["tesseract", str(png), str(png.with_suffix("")), "-l", "eng",
                            "--psm", "4"], check=True, capture_output=True)


def _doc_of(page_text: str, current: str | None) -> str | None:
    head = " ".join(page_text.strip().splitlines()[:3]).upper()
    if "PUBLIC" in head and "PRIVATE PARTNERSHIP" in head and "RULES" in head:
        return "ppp2012"
    if "TENDERS RULES, 2000" in head or "TENDERS RULES,2000" in head:
        return "rules2000"
    if "TENDERS ACT, 1998" in head or "TENDERS ACT,1998" in head:
        return "act1998"
    return current


def _clean_inline(line: str) -> str:
    # Footnote markers OCR as stray digits or symbols glued to "[": "33[(1)", "%8[ten crore]".
    line = re.sub(r"(?:(?<=\s)|^)[\d°%*#®©]{1,3}\s?(?=\[)", "", line)
    # A section inserted by amendment opens with its footnote number and a
    # bracket the OCR sometimes reads as "(": "65(31-A. Fixed Rate Contract.-".
    line = re.sub(r"^\s*[\d°%]{1,3}\s?[\[(/](?=\d{1,2}(?:-[A-Z])?\.)", "[", line)
    # ...or glued straight on: "6230-C." is footnote 62 and Rule 30-C.
    line = re.sub(r"^\s*\d{1,3}?(\d{2}-[A-Z]\.)", r"[\1", line)
    line = re.sub(r"^(\[?\d{1,2}-[A-Z]\.)(?=[\"“A-Z])", r"\1 ", line)
    # ...or a heading whose title was substituted: "32. °° |[Pre-qualification".
    line = re.sub(r"^(\[?\d{1,2}(?:-[A-Z])?\.\s+)[°%\d\s|]{1,8}\[", r"\1[", line)
    line = re.sub(r"[“”]", '"', line)
    line = line.replace("’", "'").replace("‘", "'")
    line = re.sub(r"\[\s*\.\s*\.\s*\.\s*\]", "[...]", line)
    return line.rstrip()


# A section heading: "20. Minimum time for submission of tenders.- (1) ...",
# possibly wrapped over up to three lines, possibly opening with "[" when the
# whole section was inserted by amendment ("[20-A. Withdrawal of Tenders
# Before Opening:- ..."). The title contains no full stop; it ends at ".-",
# ". -" or ":-".
HEAD = re.compile(r"(?m)^\[?(\d{1,2}(?:-[A-Z])?)\.\s+[\[\"“]?([A-Z][^.:\x00]{2,200}?)[\]\"”]?\s*[.:]\s?[-—–]\s?")


# A line that starts a clause of its own: "(a) ...", "(2) ...", "Provided ...",
# "Explanation.-", or an inserted sub-rule "[(3) ...".
_CLAUSE = re.compile(r"^\s*(?:\[?\(\s*[0-9a-zivx]{1,5}(?:-[A-Z])?\s*\)|Provided|Explanation|Note)")


def _reflow(text: str) -> str:
    """Join the printed page's line breaks into paragraphs; keep a break
    before every clause and wherever the page had a blank line."""
    paras, cur = [], []
    for ln in text.splitlines():
        if not ln.strip():
            if cur:
                paras.append(" ".join(cur))
                cur = []
            continue
        if _CLAUSE.match(ln) and cur:
            paras.append(" ".join(cur))
            cur = []
        cur.append(ln.strip())
    if cur:
        paras.append(" ".join(cur))
    return "\n\n".join(paras)


def parse(ocr_dir: Path) -> list[dict]:
    pages = sorted(ocr_dir.glob("p-*.txt"), key=lambda p: int(re.search(r"(\d+)", p.stem).group(1)))
    stream: dict[str, list[str]] = {}
    notes: dict[tuple[str, int], str] = {}
    cur_doc = None
    for path in pages:
        num = int(re.search(r"(\d+)", path.stem).group(1))
        text = path.read_text(errors="ignore")
        cur_doc = _doc_of(text, cur_doc)
        if cur_doc is None or TOC.search(text):
            continue   # cover, preface, or a table of contents page
        lines = text.splitlines()
        while lines and (not lines[0].strip() or "TRANSPARENCY IN" in lines[0].upper()
                         or lines[0].strip().upper().startswith(("PRIVATE PARTNERSHIP", "(PUBLIC"))):
            lines.pop(0)
        body, foot, in_notes = [], [], False
        for ln in lines:
            if FOOTNOTE.match(ln):
                in_notes = True
            if PAGE_FOOT.match(ln):
                continue
            if in_notes:
                foot.append(ln.strip())
            elif not re.match(r"^\s*(CHAPTER|PART)[- ]?[IVXLC]+", ln.strip()):
                body.append(_clean_inline(ln))
        stream.setdefault(cur_doc, []).append(f"\x00{num}\x00")
        stream[cur_doc].extend(body)
        if foot:
            notes[(cur_doc, num)] = " ".join(x for x in foot if x)
    out, seen = [], set()
    for doc, lines in stream.items():
        text = "\n".join(lines)
        heads = list(HEAD.finditer(text))
        for k, m in enumerate(heads):
            end = heads[k + 1].start() if k + 1 < len(heads) else len(text)
            chunk = text[m.end():end]
            before = text[:m.start()]
            start_page = int(re.findall(r"\x00(\d+)\x00", before)[-1]) if "\x00" in before else None
            span_pages = [start_page] + [int(x) for x in re.findall(r"\x00(\d+)\x00", chunk)]
            body = re.sub(r"\x00\d+\x00\n?", "", chunk).strip()
            body = _reflow(body)
            key = (doc, m.group(1))
            if key in seen:   # a repeated number is an OCR'd cross-reference; keep the first
                continue
            seen.add(key)
            out.append({"id": f"{doc}-{m.group(1)}", "doc": doc, "num": m.group(1),
                        "title": " ".join(m.group(2).split()), "page": start_page,
                        "text": body,
                        "footnotes": [notes[(doc, pg)] for pg in span_pages if (doc, pg) in notes]})
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--parse", action="store_true", help="re-parse existing OCR only")
    a = ap.parse_args()
    if not a.parse:
        download_and_ocr()
    secs = parse(WORK / "ocr")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({
        "source": PDF_URL, "edition": "As amended up to 9 July 2024 (Finance Department, 2024)",
        "docs": DOCS, "sections": secs}, ensure_ascii=False, indent=1))
    by = {}
    for s in secs:
        by[s["doc"]] = by.get(s["doc"], 0) + 1
    print(json.dumps(by), "->", OUT.relative_to(ROOT))
    return 0


if __name__ == "__main__":
    sys.exit(main())
