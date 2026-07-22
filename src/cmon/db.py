"""The per-scope SQLite store: the monitor registry plus each monitor's state.

One row per monitor holds its registration (spec path, interval, config), its persisted
state blob, and its scheduling bookkeeping (next due, last run, status). SQLite gives
atomic writes and locking for free; the store runs in WAL mode.

Functions take an open connection so the caller controls the transaction boundary, which
is how the scheduler claims due monitors and runs them atomically.
"""

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Final

# The on-disk compatibility generation of the whole data root: the DB table layout, the
# config.toml schema, and the monitor/state contract. Bump it by one in the same commit
# that changes any of those in a way an older binary cannot read. Leave it unchanged for
# format-neutral releases, so an ordinary upgrade produces no spurious warning. cmon
# stamps it into SQLite's ``user_version`` and compares it on every run (see the
# compatibility check in cli.py and UPGRADING.md).
DATA_VERSION: Final[int] = 1

_SCHEMA: Final[str] = """
CREATE TABLE IF NOT EXISTS monitors (
    name             TEXT    PRIMARY KEY,
    spec_path        TEXT    NOT NULL,
    interval_seconds INTEGER NOT NULL,
    config_json      TEXT    NOT NULL DEFAULT '{}',
    enabled          INTEGER NOT NULL DEFAULT 1,
    state_json       TEXT    NOT NULL DEFAULT '{}',
    next_due         REAL    NOT NULL,
    last_run         REAL,
    last_status      TEXT,
    last_error       TEXT,
    fail_count       INTEGER NOT NULL DEFAULT 0,
    created_at       REAL    NOT NULL
);
"""


@dataclass
class MonitorRow:
    """A registered monitor as stored in the database."""

    name: str
    spec_path: str
    interval_seconds: int
    config_json: str
    enabled: bool
    state_json: str
    next_due: float
    last_run: float | None
    last_status: str | None
    last_error: str | None
    fail_count: int
    created_at: float


def connect(path: Path) -> sqlite3.Connection:
    """Open the database at ``path`` in WAL mode with row access by column name."""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    """Create the schema if absent and stamp the data version on a fresh database.

    Stamp ``DATA_VERSION`` only when the database is new (stored version 0). Leave an
    existing database's stamp untouched, so a later binary can tell that the data root
    predates it and warn the user (see ``read_data_version`` and the check in cli.py).
    """
    conn.executescript(_SCHEMA)
    if read_data_version(conn) == 0:
        stamp_data_version(conn)
    conn.commit()


def read_data_version(conn: sqlite3.Connection) -> int:
    """Return the data-format version stamped in the database, or 0 if never stamped."""
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def stamp_data_version(conn: sqlite3.Connection) -> None:
    """Stamp the current ``DATA_VERSION`` into the database, marking it compatible."""
    # PRAGMA takes no bound parameters; DATA_VERSION is a trusted integer constant.
    conn.execute(f"PRAGMA user_version={DATA_VERSION}")
    conn.commit()


def _row(record: sqlite3.Row) -> MonitorRow:
    """Build a MonitorRow from a database row."""
    return MonitorRow(
        name=record["name"],
        spec_path=record["spec_path"],
        interval_seconds=record["interval_seconds"],
        config_json=record["config_json"],
        enabled=bool(record["enabled"]),
        state_json=record["state_json"],
        next_due=record["next_due"],
        last_run=record["last_run"],
        last_status=record["last_status"],
        last_error=record["last_error"],
        fail_count=record["fail_count"],
        created_at=record["created_at"],
    )


def add_monitor(
    conn: sqlite3.Connection,
    *,
    name: str,
    spec_path: str,
    interval_seconds: int,
    config_json: str,
    next_due: float,
    created_at: float,
) -> None:
    """Register a new monitor, seeded to run at ``next_due``.

    Raises sqlite3.IntegrityError if a monitor with the same name already exists.
    """
    conn.execute(
        "INSERT INTO monitors "
        "(name, spec_path, interval_seconds, config_json, next_due, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (name, spec_path, interval_seconds, config_json, next_due, created_at),
    )
    conn.commit()


def get_monitor(conn: sqlite3.Connection, name: str) -> MonitorRow | None:
    """Return one monitor by name, or None if it is not registered."""
    record = conn.execute("SELECT * FROM monitors WHERE name=?", (name,)).fetchone()
    return _row(record) if record is not None else None


def list_monitors(conn: sqlite3.Connection) -> list[MonitorRow]:
    """Return every registered monitor, ordered by name."""
    records = conn.execute("SELECT * FROM monitors ORDER BY name").fetchall()
    return [_row(record) for record in records]


def remove_monitor(conn: sqlite3.Connection, name: str) -> bool:
    """Delete a monitor. Return whether a row was removed."""
    cursor = conn.execute("DELETE FROM monitors WHERE name=?", (name,))
    conn.commit()
    return cursor.rowcount > 0


def set_enabled(conn: sqlite3.Connection, name: str, enabled: bool) -> bool:
    """Enable or disable a monitor. Return whether the monitor exists."""
    cursor = conn.execute(
        "UPDATE monitors SET enabled=? WHERE name=?", (int(enabled), name)
    )
    conn.commit()
    return cursor.rowcount > 0


def reset(conn: sqlite3.Connection, name: str, next_due: float) -> bool:
    """Clear a monitor's state machine and history, rescheduling it for ``next_due``.

    Returns whether the monitor exists. The empty ``state_json`` rebuilds the default
    ``State`` on the next poll; the run bookkeeping is cleared so the monitor reads as
    freshly registered.
    """
    cursor = conn.execute(
        "UPDATE monitors SET state_json='{}', last_run=NULL, last_status=NULL, "
        "last_error=NULL, fail_count=0, next_due=? WHERE name=?",
        (next_due, name),
    )
    conn.commit()
    return cursor.rowcount > 0


def due_names(conn: sqlite3.Connection, now: float) -> list[str]:
    """Return the names of enabled monitors whose next run is due, soonest first."""
    records = conn.execute(
        "SELECT name FROM monitors WHERE enabled=1 AND next_due<=? ORDER BY next_due",
        (now,),
    ).fetchall()
    return [record["name"] for record in records]


def claim(conn: sqlite3.Connection, name: str, next_due: float) -> None:
    """Push a monitor's next run to ``next_due`` before running it.

    The caller commits: claiming due monitors in one transaction, ahead of running them,
    is what stops an overrun or crash from running the same monitor twice.
    """
    conn.execute("UPDATE monitors SET next_due=? WHERE name=?", (next_due, name))


def record_run(
    conn: sqlite3.Connection,
    name: str,
    *,
    state_json: str,
    last_run: float,
    last_status: str,
    last_error: str | None,
    fail_count: int,
) -> None:
    """Persist a monitor's state and run outcome after a poll."""
    conn.execute(
        "UPDATE monitors SET state_json=?, last_run=?, last_status=?, "
        "last_error=?, fail_count=? WHERE name=?",
        (state_json, last_run, last_status, last_error, fail_count, name),
    )
    conn.commit()
