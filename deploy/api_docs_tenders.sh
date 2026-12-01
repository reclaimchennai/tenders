#!/usr/bin/env bash
# The tenders section of the API docs (api.reclaim.city/docs/#tenders): api_docs_tenders.html spliced into
# ~/projects/api-docs/docs/index.html on raw before the RULES section, with its contents-list entry and limits row,
# committed there as reclaimchennai. Safe to re-run: it replaces its own section.
#   deploy/api_docs_tenders.sh
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"
RAW=parag@raw
T=/tmp/docs_tenders.$(date +%Y%m%d-%H%M%S).$$.frag
scp -q deploy/api_docs_tenders.html "$RAW:$T"
ssh $RAW "export T=$T;"'set -e; cd ~/projects/api-docs
python3 - <<"PY"
import os
p = "docs/index.html"; s = open(p).read(); frag = open(os.environ["T"]).read()
mark = "<!-- ─────────── TENDERS ─────────── -->"
if mark in s:   # replace up to the next section, whatever it is
    a = s.index(mark); b = s.index("<!-- ─────────── ", a + 10)
    s = s[:a] + frag + s[b:]
else:
    rules = "<!-- ─────────── RULES ─────────── -->"
    assert s.count(rules) == 1, "RULES section not found"
    s = s.replace(rules, frag + "\n" + rules)
toc = "<li><a href=\"#tenders\">Government tenders (API &amp; bulk data)</a></li>"
if toc not in s:
    anchor = "    <li><a href=\"#rules\">"
    assert s.count(anchor) == 1, "contents list not found"
    s = s.replace(anchor, "    " + toc + "\n" + anchor)
row = "<tr><td>Tenders API</td>"
if row not in s:
    anchor = "    <tr><td>Traffic</td>"
    assert s.count(anchor) == 1, "limits table not found"
    s = s.replace(anchor, "    <tr><td>Tenders API</td><td>Pages of up to 100, offsets up to 10,000; answers cached 5 min. "
                  "For more, use the bulk files (/api/v1/bulk): no limit, downloads resume</td></tr>\n" + anchor)
open(p, "w").write(s)
PY
rm -f "$T"
if git diff --quiet; then echo "docs: unchanged"; else git add docs/index.html && git -c user.name=reclaimchennai -c user.email=228286988+reclaimchennai@users.noreply.github.com commit -qm "docs: tenders: the Tamil Nadu tenders archive API, bulk Parquet/CSV files and document mirror list" && git log --oneline -1; fi'
printf 'docs: '; curl -s -m 20 -A Mozilla/5.0 "https://api.reclaim.city/docs/?x=$RANDOM" | grep -c 'id="tenders"' || true
