"""Which ward a street is in, from the councils' own street lists (geo.py).

TN Urban e-Pay's property-tax search lists, for every corporation and
municipality in Tamil Nadu (not GCC, not town panchayats), every ward and the
streets in it (scripts/tnurban_streets.py copies them to data/geo/tnurban).
The wards are today's: Tambaram's 70, Avadi's 48, each municipality's 2022
wards, the same delimitation as the ward outlines.

geo.py uses it where a tender names a street and its council but no usable
ward: a Tambaram *Municipality* tender from before 2021 (its ward numbers are
the old scheme's), or a corporation tender that gives only the street. If the
list puts every street the tender names in the same ward or two, the tender
is placed in that ward, and on the street itself if the road layer has it
there. A street name the list has in more than two wards of the council
("Gandhi Street") decides nothing.

The councils' road codes say the ward outright: "Anna Durai 1st Cross Street
009004R0265" is ward 4 (council 009, ward 004, road 0265).
"""

from __future__ import annotations

import json
import re
from pathlib import Path

ROAD_CODE = re.compile(r"\b\d{3}(\d{3})R\d{3,4}\b")
MAX_WARDS = 2


def code_wards(text: str | None) -> list[int]:
    out = []
    for m in ROAD_CODE.finditer(text or ""):
        w = int(m.group(1))
        if 1 <= w <= 200 and w not in out:
            out.append(w)
    return out


class StreetList:
    """body key -> street key -> wards; body key is geo.py's ("tambaram",
    "avadi") or a municipality's name_key."""

    def __init__(self, root: Path, road_key, loose_key, name_key, ulb_keys: set[str]):
        self.where: dict[str, dict[str, set[int]]] = {}
        self.loose: dict[str, dict[str, set[int]]] = {}
        self.councils: dict[str, dict] = {}
        d = root / "tnurban"
        if not d.exists():
            return
        for path in sorted(d.glob("[0-9]*.json")):
            data = json.loads(path.read_text())
            body = self._body(data["name"], name_key, ulb_keys)
            if not body:
                continue
            idx = self.where.setdefault(body, {})
            lidx = self.loose.setdefault(body, {})
            wards = 0
            for w in data["wards"]:
                # "WARD-01", "WD-01", "WARD 1", "WARD 01"; not "WARD-OOB", "GOVT".
                m = re.match(r"(?:WARD|WD)\s*(?:NO\.?)?\s*[-.]?\s*0*(\d+)$", w["name"].strip(), re.I)
                if not m:
                    continue          # "WARD-OOB", "WAY SIDE": no ward
                n = int(m.group(1))
                wards += 1
                for s in w["streets"]:
                    k = road_key(s["name"])
                    if k:
                        idx.setdefault(k, set()).add(n)
                        lidx.setdefault(loose_key(k), set()).add(n)
            self.councils[body] = {"name": data["name"], "wards": wards, "org": data["org"]}

    @staticmethod
    def _body(name: str, name_key, ulb_keys: set[str]) -> str | None:
        u = name.upper()
        if "TAMBARAM CITY MUNICIPAL CORPORATION" in u:
            return "tambaram"
        if "AVADI CITY MUNICIPAL CORPORATION" in u:
            return "avadi"
        base = re.sub(r"\s+(CITY\s+)?(MUNICIPALITY|MUNICIPAL CORPORATION|CORPORATION)\s*$", "", u)
        k = name_key(base)
        if k in ulb_keys:
            return k
        for key in ulb_keys:
            if key and len(key) >= 6 and (k.startswith(key) or key.startswith(k)):
                return key
        return None

    def wards_of(self, body: str, key: str, loose: str) -> set[int]:
        return self.where.get(body, {}).get(key) or self.loose.get(body, {}).get(loose) or set()
