#!/usr/bin/env bash
# r2-sync.sh — keeps tender/data/docs mirrored to Cloudflare R2.
#
# Created 2026-09-02 after a disk-full incident: data/docs had grown to 515k+
# files / ~140GB with no off-site copy other than the daily Drive backup, which
# could not keep up with Drive's per-file rate limit and hung for 3+ days,
# starving the disk. R2 has no per-file rate limit and free egress, so it is now
# the off-site home for this directory. Local copies were removed after
# verification; going forward, THIS script is what keeps R2 current — without
# it, new documents the scraper writes exist ONLY on local disk with no backup.
#
# Idempotent (rclone copy --size-only skips anything already matching), so it
# is safe to run as often as you like. Bounded by a hard timeout so a stuck run
# can never block the next one indefinitely, mirroring the fix applied to
# backup.sh on the same day. See ~/projects/tender/INCIDENT-2026-09-02.md for
# the full story.

set -uo pipefail

SRC="${HOME}/projects/tender/data/docs"
DST="r2:tenders/docs"
LOG="${HOME}/projects/r2-sync.log"
LOCKFILE="${HOME}/.r2-sync.lock"

exec 9>"${LOCKFILE}"
flock -n 9 || { echo "$(date -u '+%F %T') another r2-sync is already running, exiting" >>"${LOG}"; exit 0; }

[[ -d "${SRC}" ]] || { echo "$(date -u '+%F %T') source ${SRC} does not exist, skipping" >>"${LOG}"; exit 0; }

echo "$(date -u '+%F %T') starting sync" >>"${LOG}"
# R2 holds ONLY the documents the portal itself destroys — the actual tender
# documents (NIT, work item, pre-bid), which vanish within days of bidding
# closing and which this archive is the only remaining copy of. Those are what
# the website serves.
#
# Award-of-contract and stage-summary documents are deliberately excluded.
# The portal serves those for 10+ years, so a second hot copy buys nothing;
# what matters from them is the *data*, which is extracted into doc_text and
# the tenders table and kept forever, plus a cold tar copy on Google Drive.
# They live under */stages/ and */aoc/ (verified 2026-09-05: 1,594,968 of
# 1,594,968 stage-summary documents are under stages/, and 104,509 of 104,587
# award documents under aoc/ with the remaining 78 also under stages/ — so
# these two patterns capture the durable set exactly).
#
# The saving is the whole point: 1,699,555 durable documents / 503.8 GB no
# longer uploaded and then deleted again, against 57,555 non-durable / 47.4 GB
# that genuinely need to be there. Uploading the durable set and having
# retention delete it later was costing two Class A operations each for no
# benefit, which is what drove an unexpectedly large R2 bill.
#
# r2_strays.py runs after this to catch the rare non-durable document that
# lands in an excluded path (exactly one exists today) — the section in the
# database is the authority on durability, not the path, and these patterns
# are only an approximation of it.
#
# --ignore-errors: tenders-reclaim runs hourly and deletes a local file the
# instant R2 already has it verified. When that happens in the few seconds
# between this rclone listing a file and reading it, the file is genuinely
# gone — not corrupted — and R2 already holds the correct bytes. Without this
# flag rclone logged "corrupted on transfer" and burned a full retry sequence
# on a file that needed no action.
timeout 2h rclone copy "${SRC}" "${DST}" --size-only --ignore-errors \
    --exclude "*/stages/**" --exclude "*/aoc/**" \
    --transfers 16 --checkers 16 --s3-chunk-size 16M --timeout 3m --contimeout 30s \
    --stats-one-line --stats 5m --log-file "${LOG}" --log-level NOTICE
rc=$?
if (( rc == 124 )); then
  echo "$(date -u '+%F %T') sync hit its 2h cap -- resumes next run (idempotent)" >>"${LOG}"
elif (( rc != 0 )); then
  echo "$(date -u '+%F %T') sync exited rc=${rc}" >>"${LOG}"
else
  echo "$(date -u '+%F %T') sync complete" >>"${LOG}"
fi

# Catch any non-durable document that landed in an excluded path. The section
# in the database is the authority on durability, not the path; the excludes
# above are only an approximation of it. Cheap — the at-risk set is a single
# document today — and it runs regardless of how the sync above exited, since
# a stray missed on a capped run is exactly the case worth catching.
"${HOME}/projects/tender/.venv/bin/python" \
    "${HOME}/projects/tender/scripts/r2_strays.py" >>"${LOG}" 2>&1 \
    || echo "$(date -u '+%F %T') r2_strays reported a document with no copy" >>"${LOG}"
