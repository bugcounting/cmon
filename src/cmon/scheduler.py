"""The dispatcher tick: find due monitors, claim them, and run each.

One systemd timer per scope calls ``cmon tick``, which lands here. Claiming (pushing
``next_due`` forward) happens for all due monitors in a single committed transaction
before any of them runs, so a slow or crashing poll never causes a double-run.
"""

import logging
import sqlite3
from typing import Final

from cmon import db
from cmon.notify import Notifier
from cmon.runner import RunResult, run_one

_log: Final = logging.getLogger(__name__)


def tick(conn: sqlite3.Connection, notifier: Notifier, now: float) -> list[RunResult]:
    """Run every monitor whose next run is due, returning each result.

    ``next_due`` is absolute, so a host that was off simply runs each monitor once on
    the next tick instead of firing a burst of missed polls.
    """
    due = db.due_names(conn, now)
    if not due:
        return []

    rows = []
    for name in due:
        row = db.get_monitor(conn, name)
        if row is None:  # removed between the query and here
            continue
        db.claim(conn, name, now + row.interval_seconds)
        rows.append(row)
    conn.commit()  # commit the claim before running, so a crash cannot re-run these

    results = []
    for row in rows:
        result = run_one(conn, row, notifier, now)
        if result.status != "ok":
            _log.warning("[%s] run failed: %s", result.name, result.error)
        results.append(result)
    return results
