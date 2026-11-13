"""Alarm on the failures this archive has actually had, not hypothetical ones.

Every incident in the first week of September 2026 was silent. Nothing
crashed; units sat "active" while doing nothing, and the damage was found
only because someone went looking:

* extraction wedged twice in kernel ``D`` state on a memory-cgroup limit and
  made zero progress for five hours while its service showed as running;
* a transient network failure wrote ``method='missing'`` onto 257,458
  documents in one hour — a durable claim that they hold no recoverable text
  — every sampled one of which was in R2 the whole time;
* nine temp directories left by OOM-killed archive builds held 20 GB while
  the disk reached 5.1 GB free, hours from stopping the live scraper;
* 3,414 documents sat in neither R2, Drive, nor local disk for two days
  after being released before the Drive precondition existed.

So each check here is a real incident turned into a question that answers
itself. The ordering is deliberate: CRITICAL is reserved for anything that
threatens a document the portal has already deleted, because that is the only
loss this project cannot undo.

Exits 2 on any CRITICAL, 1 on WARN only, 0 when clean, and writes
~/ALERT-archive.txt when anything is wrong so a human sees it without
reading logs.
"""

from __future__ import annotations

import logging
import sys
import subprocess
import time
from pathlib import Path

log = logging.getLogger("archive-health")

ALERT_FILE = Path.home() / "ALERT-archive.txt"

# Sections the portal destroys within days. Losing one is unrecoverable, which
# is why every check involving them is CRITICAL rather than WARN.
IRREPLACEABLE = ("NIT Document", "Work Item Documents", "PreBid Meeting Document",
                 "Extracted from zip", "Extracted from rar")

# Extraction is considered stalled if a backlog exists and nothing has been
# written for this long. The wedges lasted five hours; a healthy loop writes
# continuously, and its own slice ceiling is 900s.
STALL_MINUTES = 45

# How long a newly captured document may go without a Drive copy before that
# is worth alarming about. drive-archive runs every two hours, so anything
# inside that window is the pipeline working, not failing.
DRIVE_GRACE_HOURS = 6

# tenders-html-archive.timer runs every two hours and ships up to three tars a
# run. Well past that means the shipper has stopped, which is how data/html
# came to have no off-site copy at all for weeks without anyone noticing.
HTML_ARCHIVE_STALE_HOURS = 12

# Kills per hour that mean a loop rather than bad luck. One an hour is the
# normal background rate here: a genuinely huge drawing arrives, MemoryMax
# fires, Restart=on-failure recovers, and that is the design working. Six is
# well clear of that and well under the twelve that emptied the disk.
CRASH_LOOP_PER_HOUR = 6

# Free space below this is a warning; the backfill guard sits at 20 GB, so
# reaching this means the guard is not holding and live capture is next.
DISK_WARN_GB = 12.0
DISK_CRITICAL_GB = 4.0

# A temp directory older than this belongs to a dead run.
STALE_TEMP_HOURS = 2.0

# R2 operation pace. The Aug 29 - Sep 28 2026 bill was $67.50 in operations
# against $3.05 of storage, and no check here looked at operations at all. WARN
# when the metered pace would leave the free allowance this month; CRITICAL on
# a single day that alone burns a large share of it, which is what a job
# walking the bucket or re-reading the archive on a loop looks like.
R2_DAY_CRITICAL = {"A": 150_000, "B": 1_500_000}


# How long to leave a restarted extractor alone before considering another.
# Long enough that a genuinely broken job surfaces as a repeating warning
# rather than an invisible restart loop.
RESTART_COOLDOWN_MIN = 90

RESTART_STAMP = Path.home() / ".archive-health-last-restart"


def _extraction_cpu_advancing(sample_s: float = 8.0) -> bool | None:
    """True if the extraction unit is actually burning CPU right now.

    This is what separates the two things that look identical from the
    outside. A wedge parks workers in uninterruptible D state consuming
    nothing; a long FTS index pass consumes a full core for many minutes while
    writing no doc_text rows at all — and doc_text writes are what the idle
    check measures. Without this, a legitimate indexing pass reads as a stall,
    and the restart below then kills the indexing before it can finish, so it
    starts over and never completes. That happened on 2026-09-07.

    None means the question could not be answered, and the caller treats that
    as "do not restart": acting on a signal that failed to arrive is how a
    monitor becomes the outage.
    """
    import subprocess
    import time as _time

    def _cpu_ns():
        try:
            out = subprocess.run(
                ["systemctl", "--user", "show", "tenders-extract.service",
                 "-p", "CPUUsageNSec", "--value"],
                capture_output=True, text=True, timeout=20)
        except Exception:  # noqa: BLE001
            return None
        raw = (out.stdout or "").strip()
        return int(raw) if raw.isdigit() else None

    first = _cpu_ns()
    if first is None:
        return None
    _time.sleep(sample_s)
    second = _cpu_ns()
    if second is None:
        return None
    # A tenth of a core over the sample is plenty to distinguish "working" from
    # "parked in D state", without calling a briefly-idle loop wedged.
    return (second - first) > sample_s * 1e8


def _recently_restarted() -> bool:
    try:
        age_min = (time.time() - RESTART_STAMP.stat().st_mtime) / 60
    except OSError:
        return False
    return age_min < RESTART_COOLDOWN_MIN


def _restart_extraction(warn: list) -> None:
    """Restart the extraction unit, recording that we did."""
    import subprocess
    try:
        out = subprocess.run(
            ["systemctl", "--user", "restart", "tenders-extract.service"],
            capture_output=True, text=True, timeout=120)
    except Exception as exc:  # noqa: BLE001
        warn.append(f"extraction looked wedged but the restart failed: {exc}")
        return
    if out.returncode != 0:
        warn.append("extraction looked wedged but the restart failed: "
                    f"{(out.stderr or '').strip()[:200]}")
        return
    RESTART_STAMP.touch()
    warn.append("extraction looked wedged and was restarted automatically "
                "(it commits per document, so at most one was in flight).")
    log.warning("restarted tenders-extract.service after a detected stall")


def _record_progress(cfg, backlog: int, free_bytes: int) -> None:
    """Snapshot how far each stage has got, for /healthz to report.

    Written here rather than by its own job because this pass already computes
    most of these counts, and because two snapshots are what turn a raw number
    into a *measured* rate — the only honest basis for an estimated finish.

    Its own connection and its own try/except: a progress snapshot is
    reporting, and reporting must never be the reason a health check fails.
    """
    import sqlite3
    from tenders.db import connect
    from tenders.util import now_iso

    try:
        conn = connect(cfg.db_path, busy_timeout_ms=60_000)
    except sqlite3.Error as exc:
        log.warning("progress snapshot skipped: %s", exc)
        return
    try:
        q = lambda sql: conn.execute(sql).fetchone()[0]  # noqa: E731
        row = (
            now_iso(),
            q("SELECT COUNT(*) FROM documents WHERE status='captured'"),
            q("SELECT COUNT(*) FROM doc_text WHERE char_count > 0"),
            backlog,
            q("SELECT COUNT(*) FROM tenders"),
            q("SELECT COUNT(*) FROM tenders WHERE status='detailed'"),
            q("SELECT COUNT(*) FROM documents WHERE drive_archive IS NOT NULL"),
            q("SELECT COUNT(*) FROM documents WHERE discarded_at IS NOT NULL"),
            free_bytes,
        )
        conn.execute(
            "INSERT OR REPLACE INTO pipeline_progress (at, docs_captured,"
            " docs_extracted, docs_backlog, tenders_total, tenders_detailed,"
            " docs_on_drive, docs_released, disk_free_bytes)"
            " VALUES (?,?,?,?,?,?,?,?,?)", row)
        # Keep a fortnight. Rates are computed from adjacent snapshots, so the
        # history is only useful for seeing the shape of progress over days.
        conn.execute("DELETE FROM pipeline_progress"
                     " WHERE at < datetime('now', '-14 days')")
        conn.commit()
    except sqlite3.Error as exc:
        log.warning("progress snapshot failed: %s", exc)
    finally:
        conn.close()


# More than this share of a group past twice its re-read interval is a WARN.
COVERAGE_LATE_SHARE = 0.02
STAGE_ERRORS_WARN = 500


def _coverage(conn) -> dict:
    """Overdue counts per kind of re-read, from indexed queries."""
    from tenders import open_refresh, stage_summary

    try:
        out = subprocess.run(
            ["journalctl", "--user", "-u", "tenders-scraper.service",
             "--since", "6 hours ago", "--no-pager", "-o", "cat"],
            capture_output=True, text=True, timeout=60).stdout
        fwd_fail = out.count("forward pass failed")
    except (subprocess.SubprocessError, OSError):
        fwd_fail = 0
    return {"open": open_refresh.backlog(conn),
            "open_refresh_hours": open_refresh.REFRESH_HOURS,
            "stages": stage_summary.stage_backlog(conn),
            "forward_failures_6h": fwd_fail}


def _record_coverage(cfg, cov: dict) -> None:
    """Keep the latest coverage figures for /healthz. Never raises."""
    import json
    import sqlite3
    from tenders.db import connect
    from tenders.util import now_iso

    try:
        c = connect(cfg.db_path, busy_timeout_ms=10_000)
        try:
            c.execute("INSERT OR REPLACE INTO coverage_snapshots (at, data) VALUES (?, ?)",
                      (now_iso(), json.dumps(cov)))
            c.execute("DELETE FROM coverage_snapshots WHERE at < datetime('now', '-14 days')")
            c.commit()
        finally:
            c.close()
    except sqlite3.Error as exc:
        log.warning("coverage snapshot not recorded: %s", exc)


def _progress_in_last_hour(conn, unit: str) -> bool:
    """Has this unit actually done any work in the last hour?

    Only extraction has a cheap, unambiguous progress signal — rows landing in
    doc_text. For anything else, assume it is advancing rather than raise a
    CRITICAL on a metric we do not have: a false alarm here costs more than a
    missed one, because the whole point of this check is to be believed.
    """
    if unit != "tenders-extract":
        return True
    try:
        # A range on the bare column, so idx_doc_text_extracted answers it;
        # datetime(extracted_at) read every row's text first (159 s).
        n = conn.execute(
            "SELECT COUNT(*) FROM doc_text"
            " WHERE extracted_at > strftime('%Y-%m-%dT%H:%M:%S', 'now', '-60 minutes')"
        ).fetchone()[0]
    except Exception:  # noqa: BLE001 - a monitor must not fail on its own query
        return True
    return n > 0


def _gb(n: float) -> str:
    return f"{n / 2**30:.1f} GB"


def main() -> int:
    from tenders.config import load_config, setup_logging
    from tenders.db import connect

    setup_logging(logging.INFO)
    cfg = load_config()
    root = cfg.db_path.parent.parent
    conn = connect(cfg.db_path, read_only=True)

    critical: list[str] = []
    warn: list[str] = []

    try:
        # --- 1. Irreplaceable documents must never be held in one place only.
        ph = ",".join("?" * len(IRREPLACEABLE))
        # A freshly captured document legitimately has no Drive copy yet —
        # drive-archive runs every two hours. What matters is not "is it on
        # Drive" but "how many independent copies exist": local plus R2 is two,
        # and two is not an emergency. Flagging every new document CRITICAL for
        # its first couple of hours is how a monitor trains its reader to
        # ignore it, and then the real one goes unread.
        orphan = conn.execute(
            f"SELECT COUNT(*) FROM documents WHERE status='captured'"
            f"  AND section IN ({ph}) AND drive_archive IS NULL"
            f"  AND discarded_at IS NULL"
            f"  AND downloaded_at < datetime('now', ?)",
            (*IRREPLACEABLE, f"-{DRIVE_GRACE_HOURS} hours")
        ).fetchone()[0]
        if orphan:
            critical.append(
                f"{orphan:,} irreplaceable document(s) captured more than "
                f"{DRIVE_GRACE_HOURS}h ago still have no Google Drive copy. "
                f"These vanish from the portal within days of bidding closing; "
                f"a single-copy failure loses them permanently.")

        released_nd = conn.execute(
            f"SELECT COUNT(*) FROM documents WHERE status='captured'"
            f"  AND section IN ({ph}) AND discarded_at IS NOT NULL", IRREPLACEABLE
        ).fetchone()[0]
        if released_nd:
            critical.append(
                f"{released_nd:,} irreplaceable document(s) are marked released. "
                f"retention must never touch these — only portal-durable sections.")

        # --- 2. Nothing released without the cold copy that justified it.
        no_cold = conn.execute(
            "SELECT COUNT(*) FROM documents"
            "  WHERE discarded_at IS NOT NULL AND drive_archive IS NULL"
        ).fetchone()[0]
        if no_cold:
            critical.append(
                f"{no_cold:,} document(s) released with no Drive copy — their "
                f"bytes are in neither R2, Drive, nor local disk.")

        # --- 3. Nothing released before its text was extracted.
        no_text = conn.execute(
            "SELECT COUNT(*) FROM documents d LEFT JOIN doc_text x INDEXED BY idx_doc_text_cover"
            "   ON x.document_id = d.id"
            " WHERE d.discarded_at IS NOT NULL"
            "   AND (x.document_id IS NULL OR x.char_count = 0)"
        ).fetchone()[0]
        if no_text:
            critical.append(
                f"{no_text:,} document(s) released without extracted text. The "
                f"data was the reason for releasing the bytes; releasing first "
                f"loses both.")

        # --- 3b. The raw detail pages are reaching Drive too.
        #
        # These are the pages every parsed tender field was read from, and
        # until 2026-09-07 they had no off-site copy at all. The failure mode
        # worth alarming on is not "some page is unarchived" — new captures
        # legitimately wait for the next timer — but "the shipper has stopped
        # and nobody noticed", which is exactly how the original gap persisted
        # for weeks. So: alarm when a backlog exists and nothing has been
        # shipped for far longer than the timer's period.
        html_pending = conn.execute(
            "SELECT COUNT(*) FROM html_archived").fetchone()[0]
        html_last = conn.execute(
            "SELECT MAX(created_at) FROM html_archives").fetchone()[0]
        if html_last:
            import datetime as _dt
            try:
                seen = _dt.datetime.fromisoformat(html_last.replace("Z", "+00:00"))
                if seen.tzinfo is None:
                    seen = seen.replace(tzinfo=_dt.timezone.utc)
                age_h = (_dt.datetime.now(_dt.timezone.utc) - seen).total_seconds() / 3600
            except ValueError:
                age_h = None
            if age_h is not None and age_h > HTML_ARCHIVE_STALE_HOURS:
                warn.append(
                    f"no detail-page archive has shipped to Drive in "
                    f"{age_h:.0f}h ({html_pending:,} page(s) archived so far). "
                    f"tenders-html-archive.timer runs every two hours.")
        # A recorded archive that Drive no longer confirms is not a backup.
        html_unverified = conn.execute(
            "SELECT COUNT(*) FROM html_archives WHERE verified_at IS NULL"
        ).fetchone()[0]
        if html_unverified:
            critical.append(
                f"{html_unverified:,} detail-page archive(s) are recorded but "
                f"Drive does not confirm them at the recorded size.")

        # --- 4. Extraction actually progressing, not merely "active".
        backlog = conn.execute(
            "SELECT COUNT(*) FROM documents d LEFT JOIN doc_text x INDEXED BY idx_doc_text_cover"
            "   ON x.document_id = d.id"
            " WHERE d.status='captured'"
            "   AND (x.document_id IS NULL OR x.method IN ('missing','deferred'))"
        ).fetchone()[0]
        last = conn.execute("SELECT MAX(extracted_at) FROM doc_text").fetchone()[0]
        if backlog and last:
            import datetime as dt
            try:
                seen = dt.datetime.fromisoformat(last.replace("Z", "+00:00"))
                if seen.tzinfo is None:
                    seen = seen.replace(tzinfo=dt.timezone.utc)
                idle_min = (dt.datetime.now(dt.timezone.utc) - seen).total_seconds() / 60
                if idle_min > STALL_MINUTES:
                    warn.append(
                        f"extraction has written nothing for {idle_min:.0f} min "
                        f"with {backlog:,} document(s) waiting.")
                    # Detection alone was not enough. This wedged three times
                    # between 4 and 6 September — 5h, 5h, 4h50m — always the
                    # same way: workers parked in uninterruptible D state on a
                    # memory-cgroup limit, with systemd reporting the unit
                    # healthy because nothing had crashed. Each time a human
                    # had to notice and restart it, and each time the whole
                    # extraction backlog stood still until they did.
                    #
                    # Restarting is safe to automate specifically because
                    # extraction commits per document: a restart costs at most
                    # the one in flight, and run_extract re-selects whatever is
                    # still unresolved. Narrow on purpose — only this unit, only
                    # when genuinely idle with work waiting, and at most once
                    # per RESTART_COOLDOWN_MIN so a job that is broken rather
                    # than wedged is not restarted in a loop forever.
                    busy = _extraction_cpu_advancing()
                    if busy is None:
                        warn.append("could not read the extraction unit's CPU"
                                    " time, so not restarting it — a monitor"
                                    " acting on a signal that failed to arrive"
                                    " is how it becomes the outage.")
                    elif busy:
                        warn.append("extraction is consuming CPU, so this is a"
                                    " long indexing pass rather than a wedge —"
                                    " it writes no doc_text rows while it runs."
                                    " Not restarting.")
                    elif _recently_restarted():
                        warn.append("extraction was already restarted within "
                                    f"{RESTART_COOLDOWN_MIN} min and is still "
                                    "idle — this is not a wedge, investigate it.")
                    else:
                        _restart_extraction(warn)
            except ValueError:
                pass

        # --- 5. Disk, which is what ultimately silences live capture.
        import shutil
        free = shutil.disk_usage(root).free
        if free < DISK_CRITICAL_GB * 2**30:
            critical.append(
                f"only {_gb(free)} free — the live scraper is close to being "
                f"unable to write documents that cannot be re-fetched.")
        elif free < DISK_WARN_GB * 2**30:
            warn.append(f"only {_gb(free)} free; the backfill guard should have "
                        f"paused durable capture at 20 GB.")

        _record_progress(cfg, backlog, free)

        # --- 5b. A service crash-looping, which nothing here watched for.
        #
        # On 2026-09-08 tenders-extract was OOM-killed twelve times in an hour
        # on a single 92 MP page, each restart orphaning ~530 MB of renders,
        # and took the disk from 19 GB free to 1.7 GB. Every guard involved was
        # correct and sized for a *rare* event: MemoryMax with
        # Restart=on-failure absorbs the occasional kill, the temp sweep had an
        # hour's grace, this check ran every fifteen minutes. A poison input
        # turns a rare-event guard into a metronome, and nothing was watching
        # the restart rate itself — the one signal that distinguishes "a big
        # document went by" from "the same document is killing us on a loop".
        for unit in ("tenders-extract", "tenders-scraper", "tenders-web"):
            try:
                out = subprocess.run(
                    ["journalctl", "--user", "-u", f"{unit}.service",
                     "--since", "1 hour ago", "--no-pager"],
                    capture_output=True, text=True, timeout=60)
                kills = out.stdout.count("oom-kill")
            except (subprocess.SubprocessError, OSError):
                continue
            if kills < 3:
                continue
            # A kill rate alone does not mean a loop. What made 2026-09-08 an
            # outage was the same document being picked after every restart,
            # so nothing advanced between kills and each restart leaked its
            # renders. By 2026-09-10 the extraction queue had worked down to
            # its tail, where the documents left are the ones that repeatedly
            # deferred — huge scanned drawings — and eight kills an hour came
            # with 4,158 documents successfully extracted in that same hour.
            # That is a rough patch, not a loop, and paging on it teaches the
            # reader to ignore the alarm that matters.
            #
            # So: the kill rate is the symptom, progress is the discriminator.
            advancing = _progress_in_last_hour(conn, unit)
            if kills >= CRASH_LOOP_PER_HOUR and not advancing:
                critical.append(
                    f"{unit} was killed {kills} time(s) in the last hour and "
                    f"has advanced nothing in that time — a crash loop. Each "
                    f"restart leaks its working files; this is what filled the "
                    f"disk on 2026-09-08.")
            elif kills >= CRASH_LOOP_PER_HOUR:
                warn.append(
                    f"{unit} was killed {kills} time(s) in the last hour but is "
                    f"still advancing; the queue tail is heavy, not stuck.")

        # --- 5d. Coverage: is every live record being re-read on schedule?
        #
        # The failure this watches for is silent. On 2026-11-13 the forward
        # pass had aborted on a lock error every cycle for six days and
        # 5,149 of 7,348 open tenders had not been re-read in over three; the
        # bid-status sweep was 30-90 days behind on 181,781 tenders. Every
        # service was "active" throughout. So the check is on the result —
        # how many records are past twice their re-read interval — not on
        # the services. Denominators are stated in every message.
        try:
            cov = _coverage(conn)
        except Exception as exc:  # noqa: BLE001 - reporting never breaks the check
            warn.append(f"could not measure coverage: {exc}")
        else:
            o = cov["open"]
            if o["open"] and o["late"] / o["open"] > COVERAGE_LATE_SHARE:
                warn.append(
                    f"{o['late']:,} of {o['open']:,} open tenders have not been "
                    f"re-read in over {2 * cov['open_refresh_hours']} hours "
                    f"(target: every {cov['open_refresh_hours']}). Corrigenda, new "
                    f"documents and cancellations on them are being seen late.")
            for t in cov["stages"]["tiers"]:
                if t["total"] and (t["late"] or 0) / t["total"] > COVERAGE_LATE_SHARE:
                    warn.append(
                        f"bid status: {t['late']:,} of {t['total']:,} unfinished "
                        f"tenders in the every-{t['every']:g}-day tier are past "
                        f"twice that interval since their last read.")
            if cov["stages"]["erroring"] > STAGE_ERRORS_WARN:
                warn.append(
                    f"bid status: {cov['stages']['erroring']:,} tenders' last "
                    f"read failed; they are retried every few hours.")
            if cov["forward_failures_6h"]:
                warn.append(
                    f"the scraper's forward pass failed "
                    f"{cov['forward_failures_6h']} time(s) in 6 hours.")
            _record_coverage(cfg, cov)

        # --- 5c. R2 operations, which cost twenty times the storage last month.
        try:
            from tenders import objstore
            use = objstore.meter_usage(days=7)
        except Exception as exc:  # noqa: BLE001 - a broken meter is a WARN, not a crash
            warn.append(f"could not read the R2 operation meter: {exc}")
        else:
            def _top(cls: str) -> str:
                rows = sorted(((n, s) for (s, c), n in use["by_source"].items() if c == cls),
                              reverse=True)[:3]
                return ", ".join(f"{s} {n:,}" for n, s in rows) or "nothing metered"
            for cls in ("A", "B"):
                if use["max_day"].get(cls, 0) >= R2_DAY_CRITICAL[cls]:
                    critical.append(
                        f"R2 Class {cls}: {use['max_day'][cls]:,} operations in one day "
                        f"(free allowance is {objstore.FREE_PER_MONTH[cls]:,} a month). "
                        f"Last 7 days by source: {_top(cls)}. Something is walking "
                        f"the bucket or re-reading the archive on a loop.")
                elif use["projected_month"][cls] > objstore.FREE_PER_MONTH[cls]:
                    warn.append(
                        f"R2 Class {cls} pace projects {use['projected_month'][cls]:,} "
                        f"operations this month, past the free "
                        f"{objstore.FREE_PER_MONTH[cls]:,} (est. ${use['projected_cost']:.2f}). "
                        f"Last 7 days by source: {_top(cls)}.")

        # --- 6. Temp directories from killed runs, which caused the disk event.
        import tempfile
        now = time.time()
        stale_bytes = 0
        stale_n = 0
        for pattern in ("drivearch-*", "extract-r2-*", "tender-ocr-*"):
            for p in Path(tempfile.gettempdir()).glob(pattern):
                try:
                    if not p.is_dir() or now - p.stat().st_mtime < STALE_TEMP_HOURS * 3600:
                        continue
                    stale_bytes += sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
                    stale_n += 1
                except OSError:
                    continue
        if stale_bytes > 1 * 2**30:
            warn.append(f"{stale_n} stale temp director(ies) holding "
                        f"{_gb(stale_bytes)} from killed runs.")
    finally:
        conn.close()

    lines = ([f"CRITICAL: {m}" for m in critical] + [f"WARN: {m}" for m in warn])
    if lines:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime())
        ALERT_FILE.write_text(f"archive health, {stamp}\n\n" + "\n\n".join(lines) + "\n")
        for line in lines:
            (log.error if line.startswith("CRITICAL") else log.warning)("%s", line)
    else:
        ALERT_FILE.unlink(missing_ok=True)
        log.info("archive health: all checks passed")
    return 2 if critical else (1 if warn else 0)


if __name__ == "__main__":
    sys.exit(main())
