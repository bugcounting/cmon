"""Tests for the SQLite registry and state store."""

import sqlite3
from pathlib import Path

import pytest

from cmon import db


@pytest.fixture
def conn(tmp_path: Path) -> sqlite3.Connection:
    connection = db.connect(tmp_path / "cmon.db")
    db.init_schema(connection)
    return connection


def _add(conn: sqlite3.Connection, name: str, *, next_due: float) -> None:
    db.add_monitor(
        conn,
        name=name,
        spec_path=f"/specs/{name}.py",
        interval_seconds=60,
        config_json="{}",
        next_due=next_due,
        created_at=0.0,
    )


def test_add_and_get_round_trip(conn: sqlite3.Connection) -> None:
    _add(conn, "one", next_due=100.0)
    row = db.get_monitor(conn, "one")
    assert row is not None
    assert row.name == "one"
    assert row.interval_seconds == 60
    assert row.enabled is True
    assert row.fail_count == 0


def test_get_unknown_returns_none(conn: sqlite3.Connection) -> None:
    assert db.get_monitor(conn, "ghost") is None


def test_duplicate_name_is_rejected(conn: sqlite3.Connection) -> None:
    _add(conn, "dup", next_due=1.0)
    with pytest.raises(sqlite3.IntegrityError):
        _add(conn, "dup", next_due=2.0)


def test_list_is_ordered_by_name(conn: sqlite3.Connection) -> None:
    _add(conn, "b", next_due=1.0)
    _add(conn, "a", next_due=1.0)
    assert [row.name for row in db.list_monitors(conn)] == ["a", "b"]


def test_remove_reports_whether_it_existed(conn: sqlite3.Connection) -> None:
    _add(conn, "gone", next_due=1.0)
    assert db.remove_monitor(conn, "gone") is True
    assert db.remove_monitor(conn, "gone") is False


def test_set_enabled_toggles_and_reports_existence(conn: sqlite3.Connection) -> None:
    _add(conn, "m", next_due=1.0)
    assert db.set_enabled(conn, "m", False) is True
    row = db.get_monitor(conn, "m")
    assert row is not None and row.enabled is False
    assert db.set_enabled(conn, "missing", True) is False


def test_due_names_selects_only_enabled_and_due(conn: sqlite3.Connection) -> None:
    now = 1000.0
    _add(conn, "past", next_due=now - 10)
    _add(conn, "future", next_due=now + 10)
    _add(conn, "disabled", next_due=now - 10)
    db.set_enabled(conn, "disabled", False)
    assert db.due_names(conn, now) == ["past"]


def test_due_names_orders_by_next_due(conn: sqlite3.Connection) -> None:
    now = 1000.0
    _add(conn, "later", next_due=now - 1)
    _add(conn, "sooner", next_due=now - 100)
    assert db.due_names(conn, now) == ["sooner", "later"]


def test_claim_pushes_next_due(conn: sqlite3.Connection) -> None:
    _add(conn, "m", next_due=100.0)
    db.claim(conn, "m", 500.0)
    conn.commit()
    row = db.get_monitor(conn, "m")
    assert row is not None and row.next_due == 500.0


def test_record_run_persists_state_and_outcome(conn: sqlite3.Connection) -> None:
    _add(conn, "m", next_due=1.0)
    db.record_run(
        conn,
        "m",
        state_json='{"count": 5}',
        last_run=1234.0,
        last_status="ok",
        last_error=None,
        fail_count=0,
    )
    row = db.get_monitor(conn, "m")
    assert row is not None
    assert row.state_json == '{"count": 5}'
    assert row.last_run == 1234.0
    assert row.last_status == "ok"


def test_fresh_database_is_stamped_with_the_data_version(tmp_path: Path) -> None:
    connection = db.connect(tmp_path / "cmon.db")
    assert db.read_data_version(connection) == 0  # nothing stamped before init
    db.init_schema(connection)
    assert db.read_data_version(connection) == db.DATA_VERSION


def test_init_schema_leaves_an_existing_stamp_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "cmon.db"
    db.init_schema(db.connect(path))  # stamps the current version
    stamped = db.read_data_version(db.connect(path))

    # A newer binary must not restamp an older data root: the drift must stay visible.
    monkeypatch.setattr(db, "DATA_VERSION", stamped + 1)
    conn = db.connect(path)
    db.init_schema(conn)
    assert db.read_data_version(conn) == stamped


def test_stamp_data_version_moves_the_stamp_to_current(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conn = db.connect(tmp_path / "cmon.db")
    db.init_schema(conn)
    bumped = db.DATA_VERSION + 3
    monkeypatch.setattr(db, "DATA_VERSION", bumped)
    db.stamp_data_version(conn)
    assert db.read_data_version(conn) == bumped
