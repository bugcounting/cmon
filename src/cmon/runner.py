"""Run one monitor: load its spec and state, step it, and persist the outcome.

This is the seam between the store and a monitor's own code. It builds the Context,
counts deliveries, and records the run. A monitor that raises does not corrupt its
stored state: the prior blob is kept, the error is recorded, and the fail count grows.
"""

import json
import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from cmon import db, state
from cmon.db import MonitorRow
from cmon.notify import Notification, Notifier
from cmon.spec import Case, Context, Monitor, load_spec

_log: Final = logging.getLogger(__name__)


@dataclass
class RunResult:
    """The outcome of running one monitor."""

    name: str
    status: str  # "ok" or "error"
    error: str | None = None
    sent: int = 0


def load_monitor(row: MonitorRow) -> Monitor:
    """Load the Monitor for a stored row, with its registered config applied."""
    config = json.loads(row.config_json or "{}")
    return load_spec(Path(row.spec_path), row.name, config)


def load_state(monitor: Monitor, row: MonitorRow) -> Any:
    """Rebuild a monitor's state dataclass from its stored blob."""
    return state.from_dict(monitor.State, json.loads(row.state_json or "{}"))


def run_case(
    monitor: Monitor, case: Case, config: dict[str, Any]
) -> list[Notification]:
    """Run one test case against ``monitor.step`` and return the notifications it emits.

    Exercises the state machine entirely in memory: the case's ``pre`` state and ``obs``
    are fed through a Context whose ``notify`` captures rather than sends and whose
    ``testing`` flag is set, so no stored state, database, or side effect is touched.
    """
    captured: list[Notification] = []

    def notify(notification: Notification) -> bool:
        captured.append(notification)
        return True

    ctx = Context(
        now=case.now,
        obs=case.obs,
        state=case.pre if case.pre is not None else monitor.State(),
        notify=notify,
        log=lambda _message: None,
        config=config,
        testing=True,
    )
    monitor.step(ctx)
    return captured


def run_one(
    conn: sqlite3.Connection,
    row: MonitorRow,
    notifier: Notifier,
    now: float,
) -> RunResult:
    """Advance one monitor by a single poll and persist the result.

    Observes the world, steps the monitor's state machine with a Context wired to
    ``notifier``, then records the new state and run status. On an exception in either
    ``observe`` or ``step`` the prior state is preserved and the error is stored, so a
    monitor whose probe fails does not stop the rest of the tick.
    """
    monitor = load_monitor(row)
    config = json.loads(row.config_json or "{}")
    monitor_state = load_state(monitor, row)

    sent = 0

    def notify(notification: Notification) -> bool:
        nonlocal sent
        delivered = notifier.send(notification)
        if delivered:
            sent += 1
        return delivered

    def log(message: str) -> None:
        _log.info("[%s] %s", row.name, message)

    ctx = Context(
        now=now,
        obs=None,
        state=monitor_state,
        notify=notify,
        log=log,
        config=config,
    )

    status = "ok"
    error: str | None = None
    try:
        ctx.obs = monitor.observe()
        monitor.step(ctx)
    except Exception as exc:  # noqa: BLE001 - one broken monitor must not stop the rest
        status = "error"
        error = f"{type(exc).__name__}: {exc}"
        _log.exception("[%s] observe or step raised", row.name)

    if status == "ok":
        state_json = json.dumps(state.to_dict(ctx.state), sort_keys=True)
        fail_count = 0
    else:
        state_json = (
            row.state_json
        )  # keep the prior state; do not persist a partial one
        fail_count = row.fail_count + 1

    db.record_run(
        conn,
        row.name,
        state_json=state_json,
        last_run=now,
        last_status=status,
        last_error=error,
        fail_count=fail_count,
    )
    return RunResult(name=row.name, status=status, error=error, sent=sent)
