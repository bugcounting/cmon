"""Tests for the dispatcher tick and single-monitor runner."""

import json
import sqlite3
from pathlib import Path

import pytest

from cmon import db
from cmon.notify import LogNotifier
from cmon.runner import run_one
from cmon.scheduler import tick

FIXTURES = Path(__file__).resolve().parent / "fixtures"
COUNTER = str(FIXTURES / "counter.py")
BOOM = str(FIXTURES / "boom.py")


@pytest.fixture
def conn(tmp_path: Path) -> sqlite3.Connection:
    connection = db.connect(tmp_path / "cmon.db")
    db.init_schema(connection)
    return connection


def _add(conn: sqlite3.Connection, name: str, spec: str, next_due: float) -> None:
    db.add_monitor(
        conn,
        name=name,
        spec_path=spec,
        interval_seconds=60,
        config_json="{}",
        next_due=next_due,
        created_at=0.0,
    )


def test_tick_runs_due_and_skips_not_due(conn: sqlite3.Connection) -> None:
    now = 1000.0
    _add(conn, "due", COUNTER, next_due=now - 1)
    _add(conn, "later", COUNTER, next_due=now + 100)
    notifier = LogNotifier()

    results = tick(conn, notifier, now)

    assert [r.name for r in results] == ["due"]
    due = db.get_monitor(conn, "due")
    assert due is not None
    assert json.loads(due.state_json)["count"] == 1
    assert len(notifier.notifications) == 1


def test_tick_claims_due_monitor_before_running(conn: sqlite3.Connection) -> None:
    now = 1000.0
    _add(conn, "due", COUNTER, next_due=now - 1)
    tick(conn, LogNotifier(), now)
    row = db.get_monitor(conn, "due")
    assert row is not None
    assert row.next_due == now + row.interval_seconds  # pushed a full interval ahead


def test_tick_leaves_not_due_untouched(conn: sqlite3.Connection) -> None:
    now = 1000.0
    _add(conn, "later", COUNTER, next_due=now + 100)
    tick(conn, LogNotifier(), now)
    row = db.get_monitor(conn, "later")
    assert row is not None
    assert row.next_due == now + 100
    assert row.last_run is None


def test_run_one_persists_state_and_counts_sends(conn: sqlite3.Connection) -> None:
    _add(conn, "c", COUNTER, next_due=0.0)
    row = db.get_monitor(conn, "c")
    assert row is not None
    result = run_one(conn, row, LogNotifier(), now=5.0)
    assert result.status == "ok"
    assert result.sent == 1
    saved = db.get_monitor(conn, "c")
    assert saved is not None
    assert json.loads(saved.state_json)["count"] == 1
    assert saved.last_run == 5.0


def test_failed_send_is_reported_and_not_counted(conn: sqlite3.Connection) -> None:
    _add(conn, "c", COUNTER, next_due=0.0)
    row = db.get_monitor(conn, "c")
    assert row is not None
    result = run_one(conn, row, LogNotifier(sent=False), now=1.0)
    assert result.sent == 0  # the send was attempted but not delivered


def test_raising_monitor_keeps_prior_state_and_records_error(
    conn: sqlite3.Connection,
) -> None:
    _add(conn, "boom", BOOM, next_due=0.0)
    row = db.get_monitor(conn, "boom")
    assert row is not None
    result = run_one(conn, row, LogNotifier(), now=9.0)

    assert result.status == "error"
    assert result.error is not None and "boom" in result.error
    saved = db.get_monitor(conn, "boom")
    assert saved is not None
    assert (
        json.loads(saved.state_json) == {}
    )  # the mutation before the raise is discarded
    assert saved.fail_count == 1
    assert saved.last_status == "error"


def test_tick_isolates_a_failing_monitor(conn: sqlite3.Connection) -> None:
    now = 1000.0
    _add(conn, "boom", BOOM, next_due=now - 1)
    _add(conn, "counter", COUNTER, next_due=now - 1)
    results = tick(conn, LogNotifier(), now)
    by_name = {r.name: r.status for r in results}
    assert by_name == {
        "boom": "error",
        "counter": "ok",
    }  # one failure does not stop the other
