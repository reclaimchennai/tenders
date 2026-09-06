"""Pipeline progress and an estimated finish, for /healthz.

Reads snapshots that archive_health records every 15 minutes rather than
counting anything itself. That is the whole design: /healthz was cut back to a
bare ``SELECT 1`` on 2026-08-31 because gather_stats() took over a minute
under backfill load and blocked the watchdog that exists to notice a stuck
site. Counting 1.7M documents on a liveness probe would repeat that exactly.
Two indexed row reads cannot.

Rates are measured from the snapshots, never assumed. An estimate built on a
guessed throughput would be worse than no estimate, because it would look
equally confident.
"""

from __future__ import annotations

import datetime as dt

# Snapshots are 15 minutes apart; comparing against one this old gives a rate
# averaged over a few hours rather than one dominated by a single slow slice.
LOOKBACK_HOURS = 6.0

# Below this the rate is noise — a stage that has moved a handful of rows in
# hours cannot support an estimate, and saying so is more useful than a number.
MIN_DELTA = 50


def _parse(ts: str | None):
    if not ts:
        return None
    try:
        v = dt.datetime.fromisoformat(str(ts).replace("Z", "+00:00"))
    except ValueError:
        return None
    return v if v.tzinfo else v.replace(tzinfo=dt.timezone.utc)


def _humanise(hours: float) -> str:
    if hours < 1:
        return f"{hours * 60:.0f} min"
    if hours < 48:
        return f"{hours:.1f} h"
    return f"{hours / 24:.1f} days"


def _stage(name: str, done: int, total: int, delta: int, elapsed_h: float) -> dict:
    """One stage's progress, with an estimate only when one is defensible."""
    remaining = max(0, total - done)
    out = {
        "done": done,
        "total": total,
        "remaining": remaining,
        "percent": round(100.0 * done / total, 1) if total else None,
    }
    if remaining == 0:
        out["eta"] = "complete"
        return out
    if delta < MIN_DELTA or elapsed_h <= 0:
        # Deliberately not a number. A stage that has barely moved cannot
        # support an estimate, and a fabricated one reads as confidently as a
        # real one.
        out["eta"] = "too little movement to estimate"
        out["per_hour"] = round(delta / elapsed_h) if elapsed_h > 0 else 0
        return out
    per_hour = delta / elapsed_h
    out["per_hour"] = round(per_hour)
    out["eta"] = _humanise(remaining / per_hour)
    return out


def snapshot(conn) -> dict | None:
    """Latest progress plus an estimated finish, or None if not yet recorded."""
    try:
        latest = conn.execute(
            "SELECT * FROM pipeline_progress ORDER BY at DESC LIMIT 1"
        ).fetchone()
    except Exception:  # noqa: BLE001 - reporting must never break the probe
        return None
    if latest is None:
        return None

    cutoff = (dt.datetime.now(dt.timezone.utc)
              - dt.timedelta(hours=LOOKBACK_HOURS)).isoformat()
    earlier = conn.execute(
        "SELECT * FROM pipeline_progress WHERE at <= ? ORDER BY at DESC LIMIT 1",
        (cutoff,)).fetchone()
    if earlier is None:
        # Not enough history yet: fall back to the oldest snapshot held, which
        # is still measured rather than guessed.
        earlier = conn.execute(
            "SELECT * FROM pipeline_progress ORDER BY at ASC LIMIT 1").fetchone()

    t_now, t_then = _parse(latest["at"]), _parse(earlier["at"])
    elapsed_h = ((t_now - t_then).total_seconds() / 3600.0
                 if t_now and t_then and t_now > t_then else 0.0)

    extracted_delta = (latest["docs_extracted"] or 0) - (earlier["docs_extracted"] or 0)
    detailed_delta = (latest["tenders_detailed"] or 0) - (earlier["tenders_detailed"] or 0)

    return {
        "at": latest["at"],
        "measured_over_h": round(elapsed_h, 2),
        # The two stages that gate analysis. Extraction decides when documents
        # can be released and their text searched; detail decides how many
        # years /db can group by, because the status-list surface returns no
        # dates and an undated tender cannot appear in any per-year figure.
        "extraction": _stage(
            "extraction", latest["docs_extracted"] or 0,
            latest["docs_captured"] or 0, extracted_delta, elapsed_h),
        "tender_detail": _stage(
            "tender_detail", latest["tenders_detailed"] or 0,
            latest["tenders_total"] or 0, detailed_delta, elapsed_h),
        "backlog": latest["docs_backlog"],
        "on_drive": latest["docs_on_drive"],
        "released_from_r2": latest["docs_released"],
        "disk_free_gb": (round((latest["disk_free_bytes"] or 0) / 2**30, 1)
                         if latest["disk_free_bytes"] else None),
    }
