#!/bin/bash
# The archive's catch-up queue, in dependency and urgency order.
#
# Ordering is not arbitrary. Each stage feeds the next, so running them out of
# order wastes the earlier ones:
#
#   1. ENUMERATION discovers that a tender exists at all. Nothing downstream
#      can run on a tender the archive has never heard of, which is why this
#      goes first despite being the slowest surface (captcha-gated). Statuses
#      1-5 were never walked before 2026-08-19 and 6-9 have never reached back
#      past 2025-08.
#   2. DETAIL turns a discovered row into a full record with dates and
#      documents.
#   3. STAGE SUMMARY adds the lifecycle: bidders, evaluation committees, award.
#      Needs sp_token, which detail supplies.
#   4. AWARDS probe for the AOC document.
#   5. EXTRACT makes everything captured searchable.
#
# Every stage is resumable and idempotent — each stamps its own progress — so
# this script can be killed and restarted at any point without loss or repeat.
set -u
cd /home/dak/projects/tender
BIN=.venv/bin
log() { echo "=== $(date -Is) $* ==="; }

# Rates. High while catching up, per the archive owner's instruction; the
# steady-state services keep config.toml's polite 4-7s spacing, which these
# flags override only for the duration of a backfill run.
ENUM_WORKERS=${ENUM_WORKERS:-5}
ENUM_INTERVAL=${ENUM_INTERVAL:-0.8}
STAGE_WORKERS=${STAGE_WORKERS:-14}
STAGE_INTERVAL=${STAGE_INTERVAL:-0.4}

log "STAGE 1/5  historical enumeration — statuses 6-9 back to 2023-01"
$BIN/tenders-status-backfill --statuses 6,7,8,9 --start 2023-01 --end 2025-07 \
    --workers "$ENUM_WORKERS" --interval "$ENUM_INTERVAL" 2>&1 | tail -20

log "STAGE 2/5  historical enumeration — statuses 1-5 across the whole span"
$BIN/tenders-status-backfill --statuses 1,2,3,4,5 --start 2023-01 --end 2026-12 \
    --workers "$ENUM_WORKERS" --interval "$ENUM_INTERVAL" 2>&1 | tail -20

log "STAGE 3/5  detail + documents for everything newly discovered"
$BIN/tenders-forward 2>&1 | tail -8

log "STAGE 4/5  lifecycle records"
for i in $(seq 1 400); do
  out=$($BIN/tenders-stages --workers "$STAGE_WORKERS" --interval "$STAGE_INTERVAL" \
        --jitter 0.2 --limit 2000 2>&1 | grep -viE 'warn\(|openpyxl')
  echo "$out" | tail -4
  echo "$out" | grep -q '"probed": 0' && { log "lifecycle queue empty"; break; }
  echo "$out" | grep -q '"aborted": true' && { log "circuit breaker tripped"; break; }
done

log "STAGE 5/5  award probing, then text extraction and indexing"
$BIN/tenders-extract --limit 0 --workers 3 2>&1 | tail -4
log "backfill queue complete"
