"""What a tender's documents say about where the work is (geo.py reads it).

Two kinds of passage, and nothing else:

- **Work statements**: the words after "Name of the work", "Sub:", "Tender
  for", "Estimate for", "Description of work". On a work order or a stage
  summary these are the work as the department wrote it, often with the
  streets the title left out.
- **Road lists**: a table under "List of roads", "Name of the road", "Details
  of streets"... anywhere in the document. 2026_CoC_722008_1's five bus-route
  roads are on page 135 of 138, each row with its own zone and division:

      LIST OF ROAD
      S.no Zone Dn Name of the Road Length in M
      North Usman Road
      1 9 113 (Bazullah road jn to 700
      ...

  The ward column is read as well, so each table names the wards its roads
  are looked for in.

Never read: the bidders' addresses that the same documents carry ("M/s X, No
52/22, North Mada Street, Nungambakkam"). A passage stops at "M/s", "To:",
"From:", "Sir", and a street written just after a door number is skipped.
"""

from __future__ import annotations

import re

MAX_PASSAGES = 24
WORK_LEN = 450          # characters read after a work-statement heading
LIST_LEN = 6000         # characters read after a road-list heading

_WORK = re.compile(r"(name\s+of\s+(?:the\s+)?work|\bsub(?:ject)?\s*[:\-]|tender\s+for\b|"
                   r"work\s+description|description\s+of\s+(?:the\s+)?work|estimate\s+for\b|"
                   r"tender\s+title\s*:)", re.I)
_LIST = re.compile(r"((?:list|details|schedule|statement|abstract)\s+of\s+(?:the\s+)?"
                   r"(?:roads?|streets?|bus\s+route\s+roads?|works?\s+locations?|locations?)\b|"
                   r"name\s+of\s+(?:the\s+)?(?:roads?|streets?)\b|\broad\s*names?\b|"
                   r"\bstreet\s*names?\b|\blocation\s+details\b)", re.I)
_STOP = re.compile(r"(m/s\.?|\bfrom\s*:|\bto\s*:|\bref\s*[:.]|\bsir\b|\bdate\s*[:.]|"
                   r"\bemd\b|\bdue\s+date|tender\s+id\s*:|orders\s+requested|rate\s+to\s+be|"
                   r"signature\s+of\s+(?:the\s+)?tenderer|\btotal\b)", re.I)
# A door number just before a street: "No 52/22, North Mada Street", "12-A, ...".
_DOOR = re.compile(r"(?:\bno\.?\s*[:.]?\s*\d+[A-Za-z]?(?:\s*[/-]\s*\d+[A-Za-z]?)*|"
                   r"\b\d+\s*[/-]\s*\d+[A-Za-z]?|\bdoor\b|\bplot\b|\bflat\b)\s*,?\s*$", re.I)
_LIST_END = re.compile(r"\btotal\b|signature\s+of\s+(?:the\s+)?tenderer|name\s+of\s+work\s*:", re.I)


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("|", " "))


def work_passages(text: str) -> list[str]:
    """Work statements, de-duplicated (a stage summary repeats its subject
    three times)."""
    t = _flat(text)
    out, seen = [], set()
    for m in _WORK.finditer(t):
        seg = t[m.end(): m.end() + WORK_LEN]
        s = _STOP.search(seg)
        if s:
            seg = seg[:s.start()]
        seg = seg.strip(" :-.,")
        key = re.sub(r"[^a-z0-9]", "", seg.lower())
        if len(key) >= 15 and key not in seen:
            seen.add(key)
            out.append(seg)
        if len(out) >= MAX_PASSAGES:
            break
    return out


def road_lists(text: str) -> list[dict]:
    """Road-list tables: {"text": the road names as one line, "wards":
    [from a Dn/Div/Ward column], "zones": [from a Zone column]}.

    A cell that wraps puts the row's numbers in the middle of the road name
    ("Mahalingapuram main / 3 9 110 700 / road"), so each line loses its
    leading number columns and its trailing length before the lines are
    joined. "(Bazullah road jn to Dr.MGR Salai jn)" is the stretch, not a
    road worked on, and is dropped."""
    out = []
    raw = (text or "").replace("|", "\n")
    end_at = -1
    for m in _LIST.finditer(raw):
        if m.start() < end_at:
            continue          # inside the table already read
        block = raw[m.start(): m.start() + LIST_LEN]
        e = _LIST_END.search(block, len(m.group(0)))
        if e:
            block = block[:e.start()]
        end_at = m.start() + len(block)
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        cols = _columns(" ".join(lines[:8])[len(m.group(0)):])
        wards, zones, names = [], [], []
        n = len(cols)
        for i, ln in enumerate(lines):
            if i == 0:
                ln = ln[len(m.group(0)):]
            nums = re.match(r"^((?:\d{1,3}[.)]?\s+){%d})" % n, ln + " ") if n else None
            if nums:
                vals = [int(re.sub(r"\D", "", x)) for x in nums.group(1).split()]
                for col, v in zip(cols, vals):
                    if col == "ward" and 1 <= v <= 200 and v not in wards:
                        wards.append(v)
                    elif col == "zone" and 1 <= v <= 15 and v not in zones:
                        zones.append(v)
                ln = ln[nums.end() - 1:] if nums.end() <= len(ln) else ""
            ln = re.sub(r"(?:\s+\d+(?:\.\d+)?)+\s*$", "", " " + ln).strip()
            names.append(ln)
        body = _flat(" ".join(names))
        body = re.sub(r"\([^)]*\)", " ", body)
        body = re.sub(r"\b(?:s\.?\s*no|sl\.?\s*no|zone|dn|div|ward|length\s+in\s+m|road\s+length"
                      r"(?:\s+in\s+m)?|name\s+of\s+the\s+road)\b\.?", " ", body, flags=re.I)
        body = _flat(body).strip()
        # What is left of a header cell split over lines ("Road / Length in M").
        body = re.sub(r"^(?:(?:road|street|name|length|in|m|mtr|km)\b\.?\s*)+", "", body, flags=re.I)
        if len(body) >= 10:
            out.append({"text": body, "wards": wards, "zones": zones})
        if len(out) >= 8:
            break
    return out


def _columns(header: str) -> list[str]:
    """The leading numeric columns a road-list header names, in order:
    "S.no Zone Dn Name of the Road" -> [sno, zone, ward]."""
    h = header.lower()
    first = re.search(r"\bs\.?\s*no\b|\bsl\.?\s*no\b|\bsi\.?\s*no\b|\bzone\b|\b(?:dn|div|ward)\b", h)
    if not first:
        return []
    name = re.search(r"name|road|street|location|description", h[first.start():])
    head = h[first.start(): first.start() + name.start()] if name else h[first.start():]
    found = []
    for m in re.finditer(r"\bs\.?\s*no\b|\bsl\.?\s*no\b|\bsi\.?\s*no\b|\bzone\b|"
                         r"\b(?:dn|div(?:ision)?|ward)\b(?:\s*no\.?)?", head):
        w = m.group(0)
        kind = "zone" if "zone" in w else "ward" if re.match(r"dn|div|ward", w) else "sno"
        if kind not in found:
            found.append(kind)
    return found if "ward" in found or "zone" in found else []


def without_addresses(passage: str, names: list[str]) -> list[str]:
    """Street names from a passage, less those written as an address."""
    keep = []
    low = passage.lower()
    for n in names:
        i = low.find(n.lower())
        if i >= 0 and _DOOR.search(passage[max(0, i - 18):i]):
            continue
        keep.append(n)
    return keep


def passages_of(text: str) -> dict:
    """Everything geo.py needs from one document, small enough to cache."""
    return {"work": work_passages(text), "lists": road_lists(text)}
