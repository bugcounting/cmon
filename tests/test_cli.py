"""End-to-end tests driving the CLI against a temporary user scope."""

import re
from pathlib import Path

import pytest

import cmon.cli as cli
from cmon import config as config_mod
from cmon.notify import LogNotifier

FIXTURES = Path(__file__).resolve().parent / "fixtures"
COUNTER = str(FIXTURES / "counter.py")
PKG_COUNTER = str(FIXTURES / "pkg_counter")  # a package spec (a directory of modules)


@pytest.fixture
def scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the user scope's XDG dirs at a temporary tree."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    return tmp_path


def user(*args: str) -> int:
    """Run the CLI in the user scope."""
    return cli.main(["--user", *args])


def _user_paths() -> config_mod.Paths:
    return config_mod.paths_for(config_mod.Scope.USER)


def test_setup_no_service_creates_the_layout(scope: Path) -> None:
    assert user("setup", "--no-service") == 0
    paths = _user_paths()
    assert paths.db_path.exists()
    assert paths.config_file.exists()
    assert paths.monitors_dir.is_dir()


def test_setup_installs_units(scope: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[config_mod.Scope, bool]] = []

    def fake_install(scope_arg: config_mod.Scope, *, enable: bool = True) -> list[Path]:
        calls.append((scope_arg, enable))
        return []

    monkeypatch.setattr(cli.systemd, "install", fake_install)

    # Default: provisions the data root and installs+enables the timer.
    assert user("setup") == 0
    assert _user_paths().db_path.exists()
    assert calls == [(config_mod.Scope.USER, True)]

    # --no-enable writes units without enabling.
    calls.clear()
    assert user("setup", "--no-enable") == 0
    assert calls == [(config_mod.Scope.USER, False)]

    # --no-service skips systemd entirely.
    calls.clear()
    assert user("setup", "--no-service") == 0
    assert calls == []


def test_add_copies_spec_and_lists_it(
    scope: Path, capsys: pytest.CaptureFixture
) -> None:
    user("setup", "--no-service")
    assert user("add", COUNTER, "--interval", "30s", "--name", "c") == 0
    assert (_user_paths().monitors_dir / "c.py").exists()
    capsys.readouterr()
    assert user("list") == 0
    assert "c" in capsys.readouterr().out


def _second_column_start(line: str) -> int:
    """Return the offset where the second column begins, past the first cell's padding.

    Monitor names and the ``NAME`` header carry no internal spaces, so the first run of
    non-space text is the whole first column and the following spaces are its padding.
    """
    match = re.match(r"\S+\s+", line)
    assert match is not None
    return match.end()


def test_list_aligns_columns_to_the_longest_name(
    scope: Path, capsys: pytest.CaptureFixture
) -> None:
    user("setup", "--no-service")
    long_name = "a-very-long-monitor-name-well-over-twenty-chars"
    assert len(long_name) > 20  # exceeds the former fixed NAME column width
    user("add", COUNTER, "--name", "short")
    user("add", COUNTER, "--name", long_name)
    capsys.readouterr()
    assert user("list") == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 3  # header plus one row per monitor
    starts = {_second_column_start(line) for line in lines}
    assert starts == {len(long_name) + 1}  # ENABLED aligned across header and every row


def test_add_copies_a_package_spec_as_a_directory(scope: Path) -> None:
    user("setup", "--no-service")
    assert user("add", PKG_COUNTER, "--name", "p") == 0
    installed = _user_paths().monitors_dir / "p"
    assert (installed / "monitor.py").exists()
    assert (installed / "observe.py").exists()  # helper travels with the entry module


def test_add_rejects_duplicate_name(scope: Path) -> None:
    user("setup", "--no-service")
    assert user("add", COUNTER, "--name", "c") == 0
    assert user("add", COUNTER, "--name", "c") == 2  # ConfigError exits 2
    # The first monitor's spec survives the rejected duplicate.
    assert (_user_paths().monitors_dir / "c.py").exists()


def test_add_rejects_bad_interval(scope: Path) -> None:
    user("setup", "--no-service")
    assert user("add", COUNTER, "--name", "c", "--interval", "nonsense") == 2
    assert not (_user_paths().monitors_dir / "c.py").exists()


def test_add_builtin_registers_the_bundled_heartbeat(scope: Path) -> None:
    user("setup", "--no-service")
    assert user("add", "--builtin", "heartbeat", "--config", "at=mon 13:00") == 0
    # The bundled spec is copied into the scope under its builtin name.
    assert (_user_paths().monitors_dir / "heartbeat.py").exists()


def test_add_builtin_rejects_unknown_name(
    scope: Path, capsys: pytest.CaptureFixture
) -> None:
    user("setup", "--no-service")
    assert user("add", "--builtin", "nope") == 2  # ConfigError exits 2
    assert "available" in capsys.readouterr().err  # error names the known builtins


def test_add_requires_exactly_one_of_spec_or_builtin(scope: Path) -> None:
    user("setup", "--no-service")
    assert user("add") == 2  # neither a path nor --builtin
    assert user("add", COUNTER, "--builtin", "heartbeat") == 2  # both at once


def test_observe_changes_nothing(scope: Path, capsys: pytest.CaptureFixture) -> None:
    user("setup", "--no-service")
    user("add", COUNTER, "--name", "c")
    capsys.readouterr()
    assert user("observe", "c") == 0
    row_before = _read_state("c")
    assert (
        row_before == {}
    )  # a fresh monitor has empty state, and observe must not run it


def test_run_advances_state_and_sends(
    scope: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    user("setup", "--no-service")
    user("add", COUNTER, "--name", "c", "--interval", "30s")
    notifier = LogNotifier()
    monkeypatch.setattr(cli, "build_notifier", lambda _config: notifier)

    assert user("poll", "c") == 0
    assert len(notifier.notifications) == 1
    assert _read_state("c") == {"count": 1}


def test_disabled_monitor_is_skipped_by_tick(
    scope: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    user("setup", "--no-service")
    user("add", COUNTER, "--name", "c", "--interval", "30s")
    assert user("disable", "c") == 0
    notifier = LogNotifier()
    monkeypatch.setattr(cli, "build_notifier", lambda _config: notifier)
    assert user("tick") == 0
    assert notifier.notifications == []


def test_tick_polls_and_advances_state_when_notifier_is_broken(
    scope: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A broken notifier must not freeze monitoring: the tick still polls monitors."""
    from cmon import db

    user("setup", "--no-service")
    user("add", COUNTER, "--name", "c", "--interval", "30s")

    def broken_notifier(_config: config_mod.AppConfig) -> object:
        raise config_mod.ConfigError("notify command is not an executable file")

    monkeypatch.setattr(cli, "build_notifier", broken_notifier)

    # Non-zero exit keeps the failure visible, but the monitor still ran...
    assert user("tick") == 1
    assert _read_state("c") == {"count": 1}  # state advanced despite no delivery
    conn = db.connect(_user_paths().db_path)
    try:
        row = db.get_monitor(conn, "c")
    finally:
        conn.close()
    assert row is not None
    assert row.last_run is not None  # the run was recorded, not aborted
    assert row.last_status == "ok"


def test_enable_is_idempotent(scope: Path) -> None:
    user("setup", "--no-service")
    user("add", COUNTER, "--name", "c")  # monitors start enabled
    assert user("enable", "c") == 0  # enabling an enabled monitor is not an error


def test_enable_reset_clears_state(
    scope: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cmon import db

    user("setup", "--no-service")
    user("add", COUNTER, "--name", "c", "--interval", "30s")
    monkeypatch.setattr(cli, "build_notifier", lambda _config: LogNotifier())
    user("poll", "c")
    assert _read_state("c") == {"count": 1}  # state advanced by the poll

    assert user("enable", "c", "--reset") == 0
    assert _read_state("c") == {}  # state machine cleared
    conn = db.connect(_user_paths().db_path)
    try:
        row = db.get_monitor(conn, "c")
    finally:
        conn.close()
    assert row is not None
    assert row.last_status is None  # run history cleared
    assert row.fail_count == 0


def test_enable_reset_unknown_monitor_fails(scope: Path) -> None:
    user("setup", "--no-service")
    assert user("enable", "ghost", "--reset") == 2


def test_remove_deletes_the_spec(scope: Path) -> None:
    user("setup", "--no-service")
    user("add", COUNTER, "--name", "c")
    spec = _user_paths().monitors_dir / "c.py"
    assert spec.exists()
    assert user("remove", "c") == 0
    assert not spec.exists()


def test_remove_deletes_a_package_spec_directory(scope: Path) -> None:
    user("setup", "--no-service")
    user("add", PKG_COUNTER, "--name", "p")
    installed = _user_paths().monitors_dir / "p"
    assert installed.is_dir()
    assert user("remove", "p") == 0
    assert not installed.exists()  # the whole package directory is gone


def test_test_runs_cases(scope: Path) -> None:
    user("setup", "--no-service")
    user("add", COUNTER, "--name", "c")
    assert user("test", "c") == 0  # counter's one case passes


def test_test_reports_failing_case(scope: Path) -> None:
    user("setup", "--no-service")
    user("add", str(FIXTURES / "mismatch.py"), "--name", "m")
    assert user("test", "m") == 1  # declared expectation does not match step()


def test_test_send_delivers(
    scope: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    user("setup", "--no-service")
    user("add", COUNTER, "--name", "c")
    notifier = LogNotifier()
    monkeypatch.setattr(cli, "build_notifier", lambda _config: notifier)
    capsys.readouterr()
    assert user("test", "c", "--send") == 0
    assert [note.title for note in notifier.notifications] == ["tick"]


def test_commands_on_unknown_monitor_fail(scope: Path) -> None:
    user("setup", "--no-service")
    assert user("state", "ghost") == 2
    assert user("observe", "ghost") == 2


def test_teardown_removes_data_root(scope: Path) -> None:
    user("setup", "--no-service")
    paths = _user_paths()
    assert user("teardown") == 0
    assert not paths.db_path.exists()
    assert not paths.monitors_dir.exists()
    assert paths.config_file.exists()  # config is kept without --purge


def test_teardown_refuses_with_registered_monitors(scope: Path) -> None:
    user("setup", "--no-service")
    user("add", COUNTER, "--name", "c")
    assert user("teardown") == 2  # ConfigError exits 2
    assert _user_paths().db_path.exists()  # nothing removed


def test_teardown_force_removes_monitors(scope: Path) -> None:
    user("setup", "--no-service")
    user("add", COUNTER, "--name", "c")
    assert user("teardown", "--force") == 0
    assert not _user_paths().db_path.exists()


def test_teardown_purge_removes_config(scope: Path) -> None:
    user("setup", "--no-service")
    paths = _user_paths()
    assert user("teardown", "--purge") == 0
    assert not paths.config_file.exists()
    assert not paths.config_file.parent.exists()  # empty dir pruned


def test_teardown_purge_keeps_user_authored_file(scope: Path) -> None:
    user("setup", "--no-service")
    paths = _user_paths()
    stray = paths.config_file.parent / "ntfy.env"
    stray.write_text("NTFY_TOKEN=secret\n")
    assert user("teardown", "--purge") == 0
    assert not paths.config_file.exists()
    assert stray.exists()  # cmon never deletes a user-authored file in a scope dir
    assert stray.read_text() == "NTFY_TOKEN=secret\n"


def test_upgrade_clears_the_warning_after_a_data_format_bump(
    scope: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    user("setup", "--no-service")  # stamps the current data format
    capsys.readouterr()

    # A newer binary: the data root lags, so commands warn but still run.
    monkeypatch.setattr(cli.db, "DATA_VERSION", cli.db.DATA_VERSION + 1)
    assert user("list") == 0
    assert "setup --upgrade" in capsys.readouterr().err

    # Restamping clears the warning and leaves a skeleton to diff against.
    assert user("setup", "--upgrade") == 0
    paths = _user_paths()
    assert paths.config_file.with_name(paths.config_file.name + ".dist").exists()
    capsys.readouterr()
    assert user("list") == 0
    assert capsys.readouterr().err == ""


def test_upgrade_is_a_noop_when_already_current(
    scope: Path, capsys: pytest.CaptureFixture
) -> None:
    user("setup", "--no-service")
    capsys.readouterr()
    assert user("setup", "--upgrade") == 0
    assert "already at data format" in capsys.readouterr().out


def test_a_downgrade_is_blocked_unless_forced(
    scope: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Provision at a newer data format, then run an older binary against it.
    monkeypatch.setattr(cli.db, "DATA_VERSION", cli.db.DATA_VERSION + 1)
    user("setup", "--no-service")
    monkeypatch.setattr(cli.db, "DATA_VERSION", cli.db.DATA_VERSION - 1)
    capsys.readouterr()

    assert user("list") == 2  # ConfigError: the data root needs a newer cmon
    assert "newer cmon" in capsys.readouterr().err

    # The global --force overrides the guard.
    assert user("--force", "list") == 0
    assert "--force" in capsys.readouterr().err


def test_upgrade_refuses_to_lower_the_stamp(
    scope: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(cli.db, "DATA_VERSION", cli.db.DATA_VERSION + 1)
    user("setup", "--no-service")
    monkeypatch.setattr(cli.db, "DATA_VERSION", cli.db.DATA_VERSION - 1)
    capsys.readouterr()
    assert user("setup", "--upgrade") == 2
    assert "newer than cmon" in capsys.readouterr().err


def test_version_is_a_nonempty_string() -> None:
    from cmon import __version__

    assert isinstance(__version__, str) and __version__


def _read_state(name: str) -> dict:
    """Read a monitor's stored state directly from the database."""
    import json

    from cmon import db

    conn = db.connect(_user_paths().db_path)
    try:
        row = db.get_monitor(conn, name)
    finally:
        conn.close()
    assert row is not None
    return json.loads(row.state_json)


@pytest.fixture
def system_scope(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Redirect the system scope, its unit directory, and the homes into tmp_path.

    Returns the temporary home root, which stands in for /home.
    """
    root = tmp_path / "system"
    paths = config_mod.Paths(
        scope=config_mod.Scope.SYSTEM,
        db_path=root / "var" / "cmon.db",
        config_file=root / "etc" / "config.toml",
        monitors_dir=root / "etc" / "monitors",
    )
    monkeypatch.setattr(cli, "paths_for", lambda _scope: paths)
    monkeypatch.setattr(cli.systemd, "_unit_dir", lambda _scope: root / "units")
    monkeypatch.setattr(
        cli.systemd, "_systemctl", lambda _scope, *_args, check=True: None
    )
    home = tmp_path / "home"
    (home / "me").mkdir(parents=True)
    monkeypatch.setattr(cli.systemd, "PROTECTED_HOMES", (home,))
    assert cli.main(["--system", "setup", "--no-service"]) == 0
    return home


def _grant(system_scope: Path, name: str) -> Path:
    return (
        system_scope.parent
        / "system"
        / "units"
        / "cmon.service.d"
        / f"monitor-{name}.conf"
    )


def test_add_read_path_grants_access_and_remove_revokes_it(system_scope: Path) -> None:
    granted = system_scope / "me"
    assert (
        cli.main(
            ["--system", "add", COUNTER, "--name", "c", "--read-path", str(granted)]
        )
        == 0
    )
    grant = _grant(system_scope, "c")
    assert f"BindReadOnlyPaths=-{granted}" in grant.read_text()
    assert cli.main(["--system", "remove", "c"]) == 0
    assert not grant.exists()


@pytest.mark.parametrize(
    ("read_path", "reason"),
    [
        pytest.param("relative/me", "must be absolute", id="relative"),
        pytest.param("{home}/ghost", "does not exist", id="missing"),
        pytest.param("{home}/me/../me", "without '..'", id="dot-dot"),
        pytest.param("{home}/me two", "whitespace", id="whitespace"),
        pytest.param("{fixtures}", "can already read", id="outside-the-homes"),
    ],
)
def test_add_rejects_a_bad_read_path_and_registers_nothing(
    system_scope: Path, read_path: str, reason: str, capsys: pytest.CaptureFixture
) -> None:
    (system_scope / "me two").mkdir()
    value = read_path.format(home=system_scope, fixtures=FIXTURES)
    assert (
        cli.main(["--system", "add", COUNTER, "--name", "c", "--read-path", value]) == 2
    )
    assert reason in capsys.readouterr().err
    assert not _grant(system_scope, "c").exists()
    assert cli.main(["--system", "remove", "c"]) == 2  # was never registered


def test_add_rolls_back_when_the_grant_fails(
    system_scope: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing(_name: str, _paths: object) -> Path:
        raise OSError("read-only file system")

    monkeypatch.setattr(cli.systemd, "install_grant", failing)
    granted = str(system_scope / "me")
    assert (
        cli.main(["--system", "add", COUNTER, "--name", "c", "--read-path", granted])
        == 2
    )
    assert cli.main(["--system", "remove", "c"]) == 2  # unregistered again
    assert not (system_scope.parent / "system" / "etc" / "monitors" / "c.py").exists()


def test_add_read_path_is_refused_in_the_user_scope(scope: Path) -> None:
    user("setup", "--no-service")
    assert user("add", COUNTER, "--name", "c", "--read-path", str(scope)) == 2
    assert user("remove", "c") == 2  # was never registered
