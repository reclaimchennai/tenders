"""A WAL ceiling that does not depend on which process is writing.

Every backfill script in this project (``stage_summary.py``,
``enumerate_status.py``) calls ``site_guard.checkpoint_if_large`` itself
between batches, and ``tenders-dbmaint.timer`` runs a full integrity check plus
checkpoint once a day. Both proved insufficient on 2026-08-31: the scraper
(``tenders-run``), the extract loop and the award sweep write heavily too, and
none of the three carries any checkpoint guard of its own — they were written
before backfill-scale write volume existed. With all three running unguarded
for days, the WAL reached 9.9 GB and stayed there: repeated manual
``wal_checkpoint(TRUNCATE)`` attempts made almost no progress with everything
still writing, and every *correctly indexed* query on the site slowed to 20+
seconds because SQLite had to walk that much WAL to find current page
versions. The site was not down; every unit was healthy; it was starved, the
same shape as the 2026-08-15 and 2026-08-21 incidents this project has already
been through twice.

The fix is not "teach the scraper and the extract loop to call the guard too"
— that just means a fourth and fifth place to keep the same discipline in
sync, and the next new writer would reopen this exact gap. Instead this is a
process with no relationship to any writer at all: it wakes on its own timer,
looks at the WAL file's size, and truncates it if too large, then exits. It
does not care what wrote the frames or whether that writer even has a guard.

Deliberately NOT the daily db_maint.py job: that runs ``PRAGMA quick_check``
first, which is the right call once a day but far too expensive to run every
few minutes — it means a full page scan of the whole database. This script
only stats a file and, on the rare tick where that stat is over the ceiling,
opens one connection to checkpoint. In the common case (WAL comfortably
small) a tick costs one ``stat()`` call and nothing else.
"""

from __future__ import annotations

import logging

from tenders.config import load_config, setup_logging
from tenders.site_guard import WAL_CEILING_MB, checkpoint_if_large

log = logging.getLogger("wal-watch")


def main() -> int:
    setup_logging(logging.INFO)
    cfg = load_config()
    db_path = cfg.db_path

    if not db_path.exists():
        log.critical("EMERGENCY: no database at %s", db_path)
        return 1

    ran = checkpoint_if_large(db_path, ceiling_mb=WAL_CEILING_MB,
                              progress=log.info)
    if not ran:
        log.info("wal under %.0f MB — nothing to do", WAL_CEILING_MB)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
