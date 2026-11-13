"""Copy every corporation's and municipality's ward and street list from TN
Urban e-Pay (https://tnurbanepay.tn.gov.in/PT_PropertySearch.aspx, the public
property-tax search; method from github.com/anburocky3/tnurban) into
data/geo/tnurban/<org value>.json. geo.py reads them there.

The page is ASP.NET: choosing a council posts back and fills the ward list,
choosing a ward fills the street list. No login, no captcha. One request a
second; a council already on disk is skipped, so a stopped run resumes.

    python scripts/tnurban_streets.py            # all ~170 councils, ~2 hours
    python scripts/tnurban_streets.py 25 24      # Tambaram, Avadi
"""

from __future__ import annotations

import json
import random
import re
import sys
import time
from pathlib import Path

import requests

URL = "https://tnurbanepay.tn.gov.in/PT_PropertySearch.aspx"
ORG = "ctl00$PageContent$drporg"
WARD = "ctl00$PageContent$drpward"
STREET = "ctl00$PageContent$drpstreet"
OUT = Path(__file__).resolve().parent.parent / "data" / "geo" / "tnurban"


def _hidden(h: str) -> dict:
    return {m.group(1): m.group(2) for m in re.finditer(
        r'<input[^>]*type="hidden"[^>]*name="([^"]+)"[^>]*value="([^"]*)"', h)}


def _options(h: str, name: str) -> list[tuple[str, str]]:
    sel = re.search(r'name="%s".*?</select>' % re.escape(name), h, re.S)
    if not sel:
        return []
    return [(v, re.sub(r"\s+", " ", t).strip()) for v, t in
            re.findall(r'<option[^>]*value="([^"]*)"[^>]*>([^<]*)</option>', sel.group(0))
            if v and v != "--Select--"]


class Client:
    def __init__(self):
        self.s = requests.Session()
        self.s.headers["User-Agent"] = "Mozilla/5.0 (tender archive; street list)"
        self.last = 0.0

    def _wait(self):
        gap = 1.0 + random.random() * 0.4 - (time.monotonic() - self.last)
        if gap > 0:
            time.sleep(gap)
        self.last = time.monotonic()

    def get(self) -> str:
        self._wait()
        return self.s.get(URL, timeout=90).text

    def post(self, page: str, target: str, data: dict) -> str:
        f = _hidden(page)
        f.update(data)
        f["__EVENTTARGET"], f["__EVENTARGUMENT"] = target, ""
        for attempt in range(3):
            self._wait()
            try:
                r = self.s.post(URL, data=f, timeout=90)
                r.raise_for_status()
                return r.text
            except requests.RequestException:
                if attempt == 2:
                    raise
                time.sleep(10 * (attempt + 1))
        return ""


def fetch_org(c: Client, home: str, org: str, name: str) -> dict:
    page = c.post(home, ORG, {ORG: org})
    out = {"org": org, "name": name, "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
           "wards": []}
    for wv, wn in _options(page, WARD):
        wp = c.post(page, WARD, {ORG: org, WARD: wv})
        out["wards"].append({"value": wv, "name": wn,
                             "streets": [{"value": v, "name": n} for v, n in _options(wp, STREET)]})
    return out


def main(argv: list[str]) -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    c = Client()
    home = c.get()
    orgs = _options(home, ORG)
    (OUT / "_councils.json").write_text(json.dumps([{"org": v, "name": n} for v, n in orgs], indent=0))
    want = set(argv) or {v for v, _ in orgs}
    done = failed = 0
    for v, n in orgs:
        path = OUT / f"{v}.json"
        if v not in want or path.exists():
            continue
        try:
            data = fetch_org(c, home, v, n)
        except Exception as exc:  # noqa: BLE001 - one council, not the run
            print(f"{v} {n}: FAILED {exc}", flush=True)
            failed += 1
            home = c.get()
            continue
        path.write_text(json.dumps(data, ensure_ascii=False))
        done += 1
        print(f"{v} {n}: {len(data['wards'])} wards, "
              f"{sum(len(w['streets']) for w in data['wards'])} streets", flush=True)
    print(f"done {done}, failed {failed}", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
