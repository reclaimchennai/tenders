"""Reading captured documents back out of Cloudflare R2.

The archive outgrew its disk. 279,311 captured documents are 142.5 GiB, the
lifecycle backfill projects roughly 203 GB more, and the host filesystem hit
100% with 799 MB free while the scrapers were still running. Documents move to
an S3-compatible bucket; this module is how they are read back.

**Local first, object store second, always.** A document that is still on disk
is served from disk — no network, no credentials, no latency — and R2 is
consulted only when the local file is gone. That ordering is what makes the
migration safe to do in pieces: uploading changes nothing observable, and
deleting a local file changes only where the same bytes come from. At no point
is there a window where a document is unreachable.

**No new dependency.** Signing an S3 GET is about sixty lines of HMAC, and
botocore is 80 MB installed — on a filesystem with 799 MB free, at the moment
this was written, that mattered. It also matters for the reason the rest of
this project avoids dependencies: the archive is meant to still run in ten
years, and every library is a thing that can stop being maintained.

**Credentials come from rclone's config**, which the migration already uses.
One file to secure, one place to rotate, and no possibility of the uploader and
the reader disagreeing about which bucket they mean.
"""

from __future__ import annotations

import concurrent.futures as cf
import configparser
import datetime as _dt
import hashlib
import hmac
import logging
import atexit
import os
import sqlite3
import sys
import threading
import time
import urllib.parse
from pathlib import Path

log = logging.getLogger("objstore")

# Concurrent HEAD requests during a reclaim pass. Was fully sequential — one
# HEAD per existing local file — which was fine when reclaim usually found a
# nearly-empty local tree, but not when 157,116 local files piled up during a
# Drive backfill: that measured over 30 minutes and the unit's own
# TimeoutStartSec killed three runs in a row. Matches drive_archive's fetch
# pool, against the same bucket.
HEAD_WORKERS = 24

# Methods that mean extraction has not finished with a document and will try
# again. Sourced from extract_text so the two can never drift apart.
def _retryable_sql() -> str:
    from .extract_text import RETRYABLE_METHODS
    return ", ".join(f"'{m}'" for m in RETRYABLE_METHODS)

RCLONE_CONF = Path.home() / ".config" / "rclone" / "rclone.conf"
# The rclone remote and bucket the migration writes to.
REMOTE = os.environ.get("TENDERS_R2_REMOTE", "r2")
BUCKET = os.environ.get("TENDERS_R2_BUCKET", "tenders")
# Local paths are "data/docs/<tender>/<file>"; object keys drop the "data/".
# Kept as a constant because the uploader and this reader must agree exactly,
# and a mismatch is invisible until a document 404s.
LOCAL_PREFIX = "data/"
# Paths r2-sync.sh excludes. Must match its --exclude list.
R2_EXCLUDED_PATH_FRAGMENTS = ("/stages/", "/aoc/")

_conf_lock = threading.Lock()
_conf: dict | None = None


def _config() -> dict | None:
    """Endpoint and credentials for the remote, or None if not configured.

    Returning None rather than raising is deliberate: a box with no R2 set up
    is a valid state — every document is local — and the caller falls through
    to disk. Object storage being unavailable must never be an error on a path
    that can still answer from local disk.
    """
    global _conf
    with _conf_lock:
        if _conf is not None:
            return _conf or None
        parser = configparser.ConfigParser()
        try:
            parser.read(RCLONE_CONF)
        except OSError as exc:
            log.warning("cannot read %s: %s", RCLONE_CONF, exc)
            _conf = {}
            return None
        if not parser.has_section(REMOTE):
            _conf = {}
            return None
        sec = parser[REMOTE]
        endpoint = (sec.get("endpoint") or "").rstrip("/")
        key = sec.get("access_key_id") or ""
        secret = sec.get("secret_access_key") or ""
        if not (endpoint and key and secret):
            log.warning("rclone remote %r is missing endpoint or credentials", REMOTE)
            _conf = {}
            return None
        _conf = {"endpoint": endpoint, "key": key, "secret": secret,
                 "region": sec.get("region") or "auto"}
        return _conf


def configured() -> bool:
    return _config() is not None


def object_key(stored_path: str) -> str:
    """The bucket key for a document's stored_path.

    stored_path is relative to the project root ("data/docs/<tender>/<file>");
    the bucket is rooted one level in, at "docs/".
    """
    p = (stored_path or "").lstrip("/")
    if p.startswith(LOCAL_PREFIX):
        p = p[len(LOCAL_PREFIX):]
    return p


# ---------------------------------------------------------------------------
# Metering: every billable request is counted
# ---------------------------------------------------------------------------
#
# The Aug 29 - Sep 28 2026 bill was $70.55, of which storage was $3.05. The
# rest was operations: 12.55M Class A ($58.50) and 24.7M Class B ($9.00),
# against free allowances of 1M and 10M. Nothing here could have said so,
# because nothing counted them. Two jobs did nearly all of it, both quietly:
#
#   * r2-sync walked 355k local tender directories, 99% of them empty, and
#     rclone issues one ListObjects (Class A) per directory it walks. Six
#     times a day.
#   * reclaim HEADed every local file each hour, including ~4,900 award and
#     stage-summary documents R2 deliberately never holds. Every one was a
#     guaranteed 404, and a 404 HEAD is still a billed Class B request.
#
# So every request this module signs is counted here, r2-sync adds its own
# rclone traffic, and archive_health alarms when the pace would leave the free
# allowance. Buffered in memory and flushed in batches: a meter that cost a
# database write per HEAD would be its own problem.
#
# Classes per Cloudflare's R2 pricing: writes and listings are Class A, reads
# and HEADs are Class B, DELETE is free.
OP_CLASS = {"PUT": "A", "POST": "A", "LIST": "A", "GET": "B", "HEAD": "B"}
# R2's free allowance per month. Anything past this is billed.
FREE_PER_MONTH = {"A": 1_000_000, "B": 10_000_000}
PRICE_PER_MILLION = {"A": 4.50, "B": 0.36}
METER_PATH = Path(os.environ.get(
    "TENDERS_R2_METER",
    Path(__file__).resolve().parents[2] / "data" / "r2_meter.db"))
_METER_FLUSH_OPS = 200
_METER_FLUSH_S = 60.0

_meter_lock = threading.Lock()
_meter_buf: dict[tuple[str, str], int] = {}
_meter_last_flush = time.monotonic()


def _meter_source() -> str:
    return os.environ.get("TENDERS_R2_SOURCE") or Path(sys.argv[0] or "python").name


def _meter_connect() -> sqlite3.Connection:
    conn = sqlite3.connect(METER_PATH, timeout=10)
    conn.execute("CREATE TABLE IF NOT EXISTS r2_ops (day TEXT, source TEXT,"
                 " class TEXT, n INTEGER, PRIMARY KEY (day, source, class))")
    return conn


def record_ops(source: str | None = None, *, a: int = 0, b: int = 0) -> None:
    """Count requests made outside this module (rclone, mostly)."""
    with _meter_lock:
        src = source or _meter_source()
        if a:
            _meter_buf[(src, "A")] = _meter_buf.get((src, "A"), 0) + a
        if b:
            _meter_buf[(src, "B")] = _meter_buf.get((src, "B"), 0) + b
    flush_meter()


def _count(method: str) -> None:
    cls = OP_CLASS.get(method)
    if cls is None:
        return
    with _meter_lock:
        k = (_meter_source(), cls)
        _meter_buf[k] = _meter_buf.get(k, 0) + 1
        due = (sum(_meter_buf.values()) >= _METER_FLUSH_OPS
               or time.monotonic() - _meter_last_flush >= _METER_FLUSH_S)
    if due:
        flush_meter()


def flush_meter() -> None:
    """Write buffered counts. Never raises: a meter must not break a read."""
    global _meter_last_flush
    with _meter_lock:
        if not _meter_buf:
            return
        pending = dict(_meter_buf)
        _meter_buf.clear()
        _meter_last_flush = time.monotonic()
    day = _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%d")
    try:
        conn = _meter_connect()
        with conn:
            conn.executemany(
                "INSERT INTO r2_ops (day, source, class, n) VALUES (?, ?, ?, ?)"
                " ON CONFLICT (day, source, class) DO UPDATE SET n = n + excluded.n",
                [(day, src, cls, n) for (src, cls), n in pending.items()])
        conn.close()
    except Exception as exc:  # noqa: BLE001
        log.warning("could not record R2 operation counts: %s", exc)


atexit.register(flush_meter)


def meter_usage(days: int = 7) -> dict:
    """Counted operations over the last ``days`` complete-or-current days.

    Returns {"days": n, "by_class": {"A": n, "B": n}, "by_source": {(src, cls):
    n}, "max_day": {"A": n, "B": n}, "projected_month": {...}, "projected_cost"}.
    """
    flush_meter()
    out = {"days": days, "by_class": {"A": 0, "B": 0}, "by_source": {},
           "max_day": {"A": 0, "B": 0}}
    if not METER_PATH.exists():
        out["projected_month"] = {"A": 0, "B": 0}
        out["projected_cost"] = 0.0
        return out
    since = (_dt.datetime.now(_dt.timezone.utc)
             - _dt.timedelta(days=days - 1)).strftime("%Y-%m-%d")
    conn = _meter_connect()
    try:
        rows = conn.execute("SELECT day, source, class, n FROM r2_ops WHERE day >= ?",
                            (since,)).fetchall()
        first = conn.execute("SELECT min(day) FROM r2_ops").fetchone()[0]
    finally:
        conn.close()
    per_day: dict[tuple[str, str], int] = {}
    for day, src, cls, n in rows:
        out["by_class"][cls] = out["by_class"].get(cls, 0) + n
        out["by_source"][(src, cls)] = out["by_source"].get((src, cls), 0) + n
        per_day[(day, cls)] = per_day.get((day, cls), 0) + n
    for (day, cls), n in per_day.items():
        out["max_day"][cls] = max(out["max_day"].get(cls, 0), n)
    # Pace over the days actually metered, so a meter installed this morning
    # does not read as a seventh of the real rate.
    if first:
        covered = (_dt.datetime.now(_dt.timezone.utc).date()
                   - max(_dt.date.fromisoformat(first), _dt.date.fromisoformat(since))).days
        covered = max(covered, 0) + 1
    else:
        covered = days
    hours = max((covered - 1) * 24 + _dt.datetime.now(_dt.timezone.utc).hour + 1, 1)
    out["projected_month"] = {c: int(out["by_class"].get(c, 0) * 720 / hours)
                              for c in ("A", "B")}
    out["projected_cost"] = round(sum(
        max(out["projected_month"][c] - FREE_PER_MONTH[c], 0) / 1e6 * PRICE_PER_MILLION[c]
        for c in ("A", "B")), 2)
    return out


def _sign(cfg: dict, method: str, key: str, *,
          extra_headers: dict | None = None) -> tuple[str, dict]:
    """SigV4-sign one request. Returns (url, headers).

    UNSIGNED-PAYLOAD is used for the body hash: these are GETs and HEADs with
    no body, and it is what lets a Range request be signed without reading
    anything. R2 accepts it exactly as S3 does.
    """
    _count(method)
    host = urllib.parse.urlsplit(cfg["endpoint"]).netloc
    # Each path segment is encoded, but the separators are not — an S3 key with
    # a space or a "#" in it (this archive has both, e.g. "BOQ Comparative
    # Chart.xlsx") signs wrong otherwise and returns 403.
    canonical_uri = "/" + "/".join(
        urllib.parse.quote(seg, safe="~") for seg in f"{BUCKET}/{key}".split("/"))
    now = _dt.datetime.now(_dt.timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    datestamp = now.strftime("%Y%m%d")
    payload_hash = "UNSIGNED-PAYLOAD"

    headers = {"host": host, "x-amz-content-sha256": payload_hash,
               "x-amz-date": amz_date}
    headers.update({k.lower(): v for k, v in (extra_headers or {}).items()})
    signed_headers = ";".join(sorted(headers))
    canonical_headers = "".join(f"{k}:{headers[k]}\n" for k in sorted(headers))

    canonical_request = "\n".join(
        [method, canonical_uri, "", canonical_headers, signed_headers, payload_hash])
    scope = f"{datestamp}/{cfg['region']}/s3/aws4_request"
    string_to_sign = "\n".join(
        ["AWS4-HMAC-SHA256", amz_date, scope,
         hashlib.sha256(canonical_request.encode()).hexdigest()])

    def _hmac(k: bytes, msg: str) -> bytes:
        return hmac.new(k, msg.encode(), hashlib.sha256).digest()

    k_date = _hmac(f"AWS4{cfg['secret']}".encode(), datestamp)
    k_region = _hmac(k_date, cfg["region"])
    k_service = _hmac(k_region, "s3")
    k_signing = _hmac(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode(),
                         hashlib.sha256).hexdigest()

    headers["Authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={cfg['key']}/{scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}")
    return cfg["endpoint"] + canonical_uri, headers


def _session():
    """A pooled requests session. Reused so a page of documents does not pay a
    TLS handshake each."""
    global _session_obj
    try:
        return _session_obj
    except NameError:
        pass
    import requests
    from requests.adapters import HTTPAdapter

    _session_obj = requests.Session()
    # urllib3's default pool is 10 connections. drive_archive fetches with 24
    # threads against this same session, and the excess did not merely queue —
    # it logged "Connection pool is full, discarding connection" per request and
    # then timed out, because a discarded connection means a fresh TLS handshake
    # under load. Sized to the largest concurrent reader.
    adapter = HTTPAdapter(pool_connections=32, pool_maxsize=32)
    _session_obj.mount("https://", adapter)
    _session_obj.mount("http://", adapter)
    return _session_obj


def open_stream(stored_path: str, *, range_header: str | None = None,
                timeout: float = 30.0):
    """A streaming response for one object, or None if it cannot be served.

    Returns the raw ``requests`` response with ``stream=True`` so a 39 MB
    drawing set is never held in memory. The caller must close it.
    """
    cfg = _config()
    if cfg is None or not stored_path:
        return None
    extra = {"range": range_header} if range_header else None
    url, headers = _sign(cfg, "GET", object_key(stored_path), extra_headers=extra)
    try:
        resp = _session().get(url, headers=headers, stream=True, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 - a fetch failure falls back, never 500s
        log.warning("R2 fetch failed for %s: %s", stored_path, exc)
        return None
    if resp.status_code in (200, 206):
        return resp
    resp.close()
    if resp.status_code != 404:
        log.warning("R2 returned %s for %s", resp.status_code, stored_path)
    return None


def fetch_bytes(stored_path: str, timeout: float = 30.0) -> tuple[bytes | None, str]:
    """``(content, reason)`` where reason is 'ok', 'absent' or 'error'.

    open_stream collapses "the bucket does not have this" and "the network
    just failed" into a bare None, which is right for the web app — both mean
    fall through — but wrong for anything recording a durable verdict about a
    document. On 2026-09-05 a transient network failure caused 257,458
    documents to be written to doc_text as method='missing', asserting they
    have no recoverable text, when in fact every sampled one was sitting in R2
    the whole time and a direct read succeeded a few hours later.

    'absent' is a real 404 and is a fact about the archive. 'error' is a fact
    about the last thirty seconds of networking and must never be recorded as
    if it were the former.
    """
    cfg = _config()
    if cfg is None or not stored_path:
        return None, "error"
    url, headers = _sign(cfg, "GET", object_key(stored_path))
    try:
        resp = _session().get(url, headers=headers, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        log.warning("R2 fetch failed for %s: %s", stored_path, exc)
        return None, "error"
    try:
        if resp.status_code == 200:
            return resp.content, "ok"
        if resp.status_code == 404:
            return None, "absent"
        log.warning("R2 returned %s for %s", resp.status_code, stored_path)
        return None, "error"
    finally:
        resp.close()


def head(stored_path: str, timeout: float = 15.0) -> dict | None:
    """Size and etag for an object, or None if it is not there.

    This is what makes deleting a local copy safe: it answers "is the remote
    copy really present" without downloading it.
    """
    cfg = _config()
    if cfg is None or not stored_path:
        return None
    url, headers = _sign(cfg, "HEAD", object_key(stored_path))
    try:
        resp = _session().head(url, headers=headers, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        log.warning("R2 head failed for %s: %s", stored_path, exc)
        return None
    if resp.status_code != 200:
        return None
    return {"size": int(resp.headers.get("Content-Length") or 0),
            "etag": (resp.headers.get("ETag") or "").strip('"')}


def delete(stored_path: str, timeout: float = 30.0) -> bool:
    """Remove an object from the bucket. True if it is gone afterwards.

    A 404 counts as success: the caller's goal is that the object is not
    there, and an already-absent object satisfies that. Anything else is
    reported as a failure so the caller can leave its own bookkeeping alone
    and try again rather than recording a deletion that did not happen.

    Used only by retention.discard for sections the portal keeps for years —
    never for the NIT and work-item documents that vanish in days, which this
    archive is the only remaining copy of.
    """
    cfg = _config()
    if cfg is None or not stored_path:
        return False
    url, headers = _sign(cfg, "DELETE", object_key(stored_path))
    try:
        resp = _session().delete(url, headers=headers, timeout=timeout)
    except Exception as exc:  # noqa: BLE001
        log.warning("R2 delete failed for %s: %s", stored_path, exc)
        return False
    if resp.status_code in (200, 202, 204, 404):
        return True
    log.warning("R2 delete for %s returned %s", stored_path, resp.status_code)
    return False


# ---------------------------------------------------------------------------
# Reclaiming local disk
# ---------------------------------------------------------------------------

def reclaim(db_path=None, *, limit: int = 0, min_age_days: int = 0,
            dry_run: bool = True, progress=None) -> dict:
    """Delete local copies whose bytes are verified present in the bucket.

    This is the one operation in this project that destroys data, and it is
    written to be paranoid about it. For every candidate:

      * ``doc_text`` already holds this document's extracted content, and
      * the object exists in the bucket, and
      * its size equals the local file's size, and
      * the database's recorded byte_size agrees with both.

    Any disagreement and the local file stays. A document that this archive
    cannot re-fetch is a document the source portal has usually already
    deleted, so "probably uploaded" is not good enough — the whole project
    exists because a public record was not preserved somewhere else.

    The extraction requirement is not incidental. Before 2026-09-04 this ran
    the moment R2 had verified bytes, with no regard for whether extraction
    had ever read the file — and extraction only ever read local disk, with
    no fallback of its own at the time. 218,192 documents were freed from
    disk before extraction reached them and were permanently recorded as
    'missing', the largest single outcome in doc_text after the two real
    success methods combined. extract_text.py now falls back to the object
    store when the local copy is gone, so nothing already freed is actually
    unrecoverable — but the order matters going forward: extract, then upload,
    then only free the local copy, never the other way around.

    Size rather than checksum: R2 returns an MD5 ETag only for
    single-part uploads, and the migration uses multipart for larger objects,
    so an ETag comparison would silently pass on small files and fail on big
    ones. Size plus a successful HEAD is what can be checked uniformly. The
    upload itself was integrity-checked by rclone at transfer time.

    dry_run defaults to True. Freeing disk is not urgent enough to justify a
    command that deletes by accident.
    """
    from .config import load_config
    from .db import connect, init_db

    _p = progress or (lambda m: log.info("%s", m))
    cfg = load_config()
    db_path = db_path or cfg.db_path
    init_db(db_path)
    root = cfg.db_path.parent.parent
    conn = connect(db_path)
    stats = {"examined": 0, "removed": 0, "freed_bytes": 0, "missing_remote": 0,
             "size_mismatch": 0, "already_gone": 0, "dry_run": dry_run}
    if not configured():
        _p("no object store configured; nothing to do")
        return stats
    _RETRYABLE_SQL = _retryable_sql()
    from .retention import PORTAL_DURABLE
    _DURABLE_SQL = ", ".join(f"'{x}'" for x in PORTAL_DURABLE)
    _EXCLUDED_PATH_SQL = " OR ".join(f"d.stored_path LIKE '%{f}%'"
                                     for f in R2_EXCLUDED_PATH_FRAGMENTS)
    try:
        sql = ("SELECT d.id, d.stored_path, d.byte_size FROM documents d"
               " WHERE d.status='captured' AND d.stored_path IS NOT NULL"
               # Extraction must have *finished* with this document, whatever
               # the outcome — not merely "not missing". method<>'missing' let
               # through 'error', 'timeout' and 'deferred', all of which mean
               # extraction has not succeeded and will be retried; deleting the
               # local copy under them races the retry, which is the exact
               # ordering this guard exists to prevent. ('deferred' was added
               # on 2026-09-05 for transport failures and this check was not
               # updated with it.)
               #
               # Terminal-but-empty outcomes still qualify: a zip-bundle has no
               # text of its own because explode_zip indexed its members as
               # their own documents, so requiring char_count>0 would strand
               # 14,794 of them locally forever.
               f" AND EXISTS (SELECT 1 FROM doc_text x"
               f"             WHERE x.document_id = d.id"
               f"               AND x.method NOT IN ({_RETRYABLE_SQL}))"
               # Never ask the bucket about a document it deliberately does
               # not hold. r2-sync excludes */stages/ and */aoc/, and
               # r2_strays uploads only the non-durable documents found there,
               # so a durable document in those paths is never in R2: asking
               # was a guaranteed 404, and a 404 HEAD is still a billed Class B
               # request. ~4,900 of them an hour, every hour, for documents
               # that retention frees once Drive holds them.
               f" AND NOT (d.section IN ({_DURABLE_SQL})"
               f"          AND ({_EXCLUDED_PATH_SQL}))")
        if min_age_days:
            sql += (f" AND d.downloaded_at < datetime('now','-{int(min_age_days)} days')")
        # By stored_path, matching the order the uploader walks the tree.
        # The migration is alphabetical, so verified files are contiguous at
        # the front; examining by id spends a HEAD request per not-yet-
        # uploaded document and frees nothing for hours.
        sql += " ORDER BY d.stored_path"
        if limit:
            sql += f" LIMIT {int(limit)}"
        rows = conn.execute(sql).fetchall()
        stats["examined"] = len(rows)

        # path.exists() is a local stat and stays sequential; only the HEAD
        # requests are farmed out. This is the fix for a real outage: with the
        # local corpus at 157,116 files (a Drive backfill in progress was
        # holding back reclaim's usual upstream), one HEAD each sequentially
        # measured over 30 minutes and the unit's own start timeout killed it
        # three runs running. Concurrent, matching drive_archive's fetch pool.
        present = [row for row in rows if (root / row["stored_path"]).exists()]
        stats["already_gone"] = len(rows) - len(present)

        def _check(row):
            return row, head(row["stored_path"])

        with cf.ThreadPoolExecutor(max_workers=HEAD_WORKERS) as pool:
            results = pool.map(_check, present)
            for row, meta in results:
                path = root / row["stored_path"]
                if meta is None:
                    stats["missing_remote"] += 1
                    continue
                try:
                    local_size = path.stat().st_size
                except OSError:
                    # Removed by something else between the exists() check
                    # above and here (another reclaim run, a manual cleanup) —
                    # nothing left to verify or delete.
                    stats["already_gone"] += 1
                    continue
                if meta["size"] != local_size or (
                        row["byte_size"] and row["byte_size"] != local_size):
                    stats["size_mismatch"] += 1
                    _p(f"  SIZE MISMATCH, keeping {row['stored_path']}: "
                       f"local={local_size} remote={meta['size']} db={row['byte_size']}")
                    continue
                if not dry_run:
                    try:
                        path.unlink()
                    except OSError as exc:
                        _p(f"  could not remove {path}: {exc}")
                        continue
                stats["removed"] += 1
                stats["freed_bytes"] += local_size
                if stats["removed"] % 500 == 0:
                    _p(f"  {stats['removed']:,} verified"
                       f" ({stats['freed_bytes']/2**30:.1f} GiB)")
    finally:
        conn.close()
    verb = "would free" if dry_run else "freed"
    _p(f"{stats['examined']:,} examined | {stats['removed']:,} {verb}"
       f" {stats['freed_bytes']/2**30:.2f} GiB | {stats['missing_remote']:,} not in"
       f" bucket | {stats['size_mismatch']:,} mismatched")
    return stats
