"""The Tamil Nadu Transparency in Tenders Act, 1998, Rules, 2000 and PPP
Rules, 2012, as ingested from the official consolidated edition by
scripts/law_ingest.py (data in src/tenders/data/tntt_law.json)."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).parent / "data" / "tntt_law.json"
SHORT = {"act1998": "the Act", "rules2000": "the Rules, 2000", "ppp2012": "the PPP Rules, 2012"}


@lru_cache(maxsize=1)
def load() -> dict:
    if not DATA.exists():
        return {"docs": {}, "sections": [], "source": None, "edition": None}
    return json.loads(DATA.read_text())


def section(doc: str, num: str) -> dict | None:
    return next((s for s in load()["sections"] if s["doc"] == doc and s["num"] == num), None)


def url(doc: str, num: str) -> str:
    return f"/law#{doc}-{num}"


def by_doc() -> list[dict]:
    d = load()
    return [{"doc": k, "title": v, "sections": [s for s in d["sections"] if s["doc"] == k]}
            for k, v in d["docs"].items()]
