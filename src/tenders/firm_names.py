"""How a bidder's name is shown. Display only: the stored name never changes.

The portal's bidder field is free text. Most names read acceptably once
cased; a few need a person to say what they are:

  * "dnconstruction" is the firm the GST register lists as D N CONSTRUCTION
    (GSTIN 33AASPE1312P2ZN, a proprietorship, checked on the GST portal's
    public search on 6 October 2026).
  * "sathiyaenterprises" bids under that same GSTIN; shown as it reads.
  * "P.RADHA KRISHNAN(INDIVIDUAL)" is a person: the suffix is the portal's
    bidder category, not part of a name.

static/firmnames.js carries the same table for the browser, and a test keeps
the two identical. Every link and filter still uses the raw string, so a row
always traces back to what the portal published.
"""

from __future__ import annotations

import re

ALIASES = {
    "dnconstruction": "D N CONSTRUCTION",
    "sathiyaenterprises": "Sathiya Enterprises",
    "P.RADHA KRISHNAN(INDIVIDUAL)": "P. Radha Krishnan",
}

# Honorifics read as words, not initials: "SRI DURGA" is "Sri Durga".
_HONORIFICS = {"SRI", "SREE", "SHRI", "THIRU"}

_SUFFIX = re.compile(r"\s*\((?:INDIVIDUAL|PROPRIETOR|PROPRIETORSHIP)\)\s*$", re.I)


def display(raw: str | None) -> str:
    raw = (raw or "").strip()
    if raw in ALIASES:
        return ALIASES[raw]
    s = _SUFFIX.sub("", raw)
    s = re.sub(r"^M/S\.?\s*", "", s, flags=re.I)
    # "P.RADHA" -> "P. RADHA": an initial glued to the name it abbreviates.
    s = re.sub(r"\b([A-Za-z])\.(?=[A-Za-z]{2,})", r"\1. ", s)
    s = re.sub(r"\s+", " ", s).strip(" ,.")
    words = []
    for w in s.split(" "):
        bare = re.sub(r"[^A-Za-z]", "", w)
        if bare.upper() in _HONORIFICS or (bare and bare == bare.upper() and len(bare) > 3):
            w = w[0] + w[1:].lower()
        words.append(w)
    return " ".join(words)
