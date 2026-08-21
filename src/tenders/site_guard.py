"""Keep the public site answering while a backfill is running.

On 2026-08-21 the lifecycle backfill — 14 workers at 0.4s, plus the historical
enumeration, plus the award sweep — drove the box to a load average of 4.6 and
the site to a 30-second timeout. Readers in a Telegram group reported "server
down" while the archive was, from its own point of view, working perfectly. It
was not a crash: every service was active, every probe eventually returned. The
site was simply starved behind the writes.

That is the same shape as the 2026-08-15 outage the watchdog exists for, and
the watchdog could not have helped with either. Restarting tenders-web does
nothing when the cause is another process holding the disk, which is precisely
what happened on 15 August too.

So the backfill yields instead. Before each batch it asks the site how it is
doing, and if the answer is slow it waits. The archive has weeks to catch up
and the readers have now; a backfill that finishes a day later costs nothing,
and a site that stops answering costs the trust the whole project runs on.

Deliberately measured from *outside* the process: an in-process check would
share the same connection pool and the same interpreter, and would report
health the readers are not getting.
"""

from __future__ import annotations

import logging
import time
import urllib.error
import urllib.request

log = logging.getLogger("site_guard")

# The public site's own health endpoint. Cheap by design — the watchdog hits it
# every two minutes — so polling it between batches costs nothing.
HEALTH_URL = "http://127.0.0.1:8013/healthz"

# Above this the site is being starved. Chosen from measurement, not taste: a
# healthy response to this endpoint is a few milliseconds, and it reached 30
# seconds under the backfill. One second already means readers are waiting.
SLOW_S = 1.0

# How long to stand down once the site is slow, and how long to keep trying
# before giving up and running anyway — a permanently unhealthy site must not
# silently stop the archive from ever catching up.
BACKOFF_S = 20.0
MAX_WAIT_S = 600.0


def probe(url: str = HEALTH_URL, timeout: float = 10.0) -> float | None:
    """Seconds for the site to answer, or None if it did not."""
    started = time.monotonic()
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            resp.read(2048)
    except (urllib.error.URLError, OSError, ValueError):
        return None
    return time.monotonic() - started


def wait_until_healthy(*, slow_s: float = SLOW_S, backoff_s: float = BACKOFF_S,
                       max_wait_s: float = MAX_WAIT_S, progress=None) -> bool:
    """Block while the site is slow. True if it is healthy, False if we gave up.

    Giving up still returns and lets the caller proceed: an archive that stops
    collecting because a health endpoint is unreachable has traded a slow site
    for a missing one, and the documents it is chasing disappear on a schedule
    the portal sets.
    """
    _p = progress or (lambda m: log.info("%s", m))
    waited = 0.0
    while True:
        took = probe()
        if took is not None and took <= slow_s:
            return True
        if waited >= max_wait_s:
            _p(f"  site still slow after {waited:.0f}s; continuing anyway")
            return False
        why = "unreachable" if took is None else f"{took:.1f}s"
        _p(f"  site is {why} — pausing {backoff_s:.0f}s so readers get served")
        time.sleep(backoff_s)
        waited += backoff_s
