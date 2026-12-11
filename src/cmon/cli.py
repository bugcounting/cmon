"""The ``cmon`` command-line interface.

Every command runs against one scope's data root (``--system`` or ``--user``, defaulting
to system when run as root, else user). Commands cover the whole lifecycle: set up the
data root and dispatcher, register and manage monitors, inspect their state, and fire
test notifications.
"""

import argparse
import contextlib
import json
import logging
import shutil
import sqlite3
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from cmon import __version__, db, runner, scheduler, state, style, systemd
from cmon.builtin import resolve_builtin
from cmon.config import (
    CONFIG_SKELETON,
    AppConfig,
    ConfigError,
    Paths,
    Scope,
    build_notifier,
    load_config,
    paths_for,
    resolve_scope,
)
from cmon.duration import human_duration, parse_interval
from cmon.notify import LogNotifier, Notifier
from cmon.spec import SpecError, load_spec

_log: Final = logging.getLogger(__name__)

# The user-facing one-liner for ``cmon --help``: what cmon does, not that it is a CLI.
_SUMMARY: Final = (
    "A state-machine monitoring app: register monitors, poll them on a schedule, "
    "notify on state changes."
)


def _open(paths: Paths) -> sqlite3.Connection:
    """Open the scope's database, erroring clearly if it was never initialized."""
    if not paths.db_path.exists():
        raise ConfigError(
            f"no database at {paths.db_path}; run `cmon --{paths.scope} setup` first"
        )
    return db.connect(paths.db_path)


def _config(paths: Paths) -> AppConfig:
    """Load the scope's configuration."""
    return load_config(paths)


def _require(conn: sqlite3.Connection, name: str) -> db.MonitorRow:
    """Fetch a monitor by name or raise a user-facing error."""
    row = db.get_monitor(conn, name)
    if row is None:
        raise ConfigError(f"no monitor named {name!r}")
    return row


def _check_data_version(paths: Paths, force: bool) -> None:
    """Warn or refuse when the data root's format differs from this binary's.

    A binary newer than the data root (an upgrade) warns and continues: the tolerant
    readers cope, and the user restamps with ``setup --upgrade`` once they have reviewed
    their config and monitors. A binary older than the data root (a downgrade) refuses,
    since it may misread the newer format, unless ``force`` overrides.
    """
    if not paths.db_path.exists():
        return
    conn = db.connect(paths.db_path)
    try:
        stored = db.read_data_version(conn)
    finally:
        conn.close()
    current = db.DATA_VERSION
    if stored == current:
        return
    if stored < current:
        print(
            style.warn(
                f"this {paths.scope} data root is at data format v{stored}, but cmon "
                f"{__version__} uses v{current}. Review your config.toml and monitors, "
                f"then run `cmon --{paths.scope} setup --upgrade`. See UPGRADING.md."
            ),
            file=sys.stderr,
        )
        return
    message = (
        f"this {paths.scope} data root needs cmon data format v{stored}, but cmon "
        f"{__version__} only understands v{current}; install a newer cmon or pass "
        "--force"
    )
    if not force:
        raise ConfigError(message)
    print(style.warn(f"{message} (proceeding: --force)"), file=sys.stderr)


def _validate_read_paths(raw: Sequence[str], scope: Scope) -> list[Path]:
    """Check the ``--read-path`` values of ``add`` and return them, without duplicates.

    A grant only makes sense in the system scope, and only for a path the sandbox hides:
    one under /home, /root, or /run/user. Raises ConfigError for anything else, before
    the monitor is registered.
    """
    if not raw:
        return []
    if scope is not Scope.SYSTEM:
        raise ConfigError(
            "--read-path applies to the system scope only: the user dispatcher runs "
            "unsandboxed and can already read your home"
        )
    paths: list[Path] = []
    for value in raw:
        # systemd splits BindReadOnlyPaths= on whitespace: such a path cannot be bound.
        if any(char.isspace() for char in value):
            raise ConfigError(f"--read-path cannot contain whitespace: {value!r}")
        path = Path(value)
        if not path.is_absolute() or ".." in path.parts:
            raise ConfigError(f"--read-path must be absolute, without '..': {value}")
        if not path.exists():
            raise ConfigError(f"--read-path does not exist: {path}")
        if not any(path.is_relative_to(home) for home in systemd.PROTECTED_HOMES):
            raise ConfigError(
                f"--read-path {path} is outside /home, /root, and /run/user, which the "
                "system dispatcher can already read: drop it"
            )
        if path not in paths:
            paths.append(path)
    return paths


def _delete_spec(spec: Path) -> None:
    """Delete a monitor's copied spec: a package directory or a single file."""
    if spec.is_dir():
        shutil.rmtree(spec, ignore_errors=True)
    else:
        spec.unlink(missing_ok=True)


# --- commands -------------------------------------------------------------------------


def _setup_upgrade(paths: Paths) -> int:
    """Restamp an existing data root to this binary's data format, clearing the warning.

    Only ever moves the stamp forward: refuse to lower it, since a data root at a newer
    format than this binary cannot be safely downgraded. Leave a ``config.toml.dist``
    with the current skeleton so the user can diff their config for new options.
    """
    paths.ensure_dirs()
    conn = db.connect(paths.db_path)
    try:
        db.init_schema(conn)  # harmless if present; stamps only a brand-new database
        stored = db.read_data_version(conn)
        current = db.DATA_VERSION
        if stored == current:
            print(f"{paths.scope} data root is already at data format v{current}")
            return 0
        if stored > current:
            raise ConfigError(
                f"{paths.scope} data root is at data format v{stored}, newer than cmon "
                f"{__version__} (v{current}); install a newer cmon to upgrade it"
            )
        db.stamp_data_version(conn)
    finally:
        conn.close()
    print(
        style.success(
            f"restamped {paths.scope} data root: data format v{stored} to v{current}"
        )
    )
    dist = paths.config_file.with_name(paths.config_file.name + ".dist")
    dist.write_text(CONFIG_SKELETON)
    print(f"wrote the current config skeleton to {dist}")
    print("diff it against your config.toml for new options, and revise your monitors")
    return 0


def cmd_setup(args: argparse.Namespace) -> int:
    """Provision the data root and, unless skipped, install the dispatcher timer."""
    paths: Paths = args.paths
    if args.upgrade:
        return _setup_upgrade(paths)
    paths.ensure_dirs()
    conn = db.connect(paths.db_path)
    db.init_schema(conn)
    conn.close()
    if not paths.config_file.exists():
        paths.config_file.write_text(CONFIG_SKELETON)
        print(
            f"wrote config skeleton to {paths.config_file} (edit it before notifying)"
        )
    print(style.success(f"initialized {paths.scope} scope:"))
    print(f"  database: {paths.db_path}")
    print(f"  config:   {paths.config_file}")
    print(f"  monitors: {paths.monitors_dir}")

    if args.no_service:
        print("skipped systemd install (--no-service)")
        return 0

    written = systemd.install(paths.scope, enable=not args.no_enable)
    for path in written:
        print(f"wrote {path}")
    if args.no_enable:
        print("skipped enabling; enable the timer yourself when ready")
    else:
        print("enabled cmon.timer")
    return 0


def cmd_teardown(args: argparse.Namespace) -> int:
    """Remove the dispatcher units and data root for the scope, reversing setup."""
    paths: Paths = args.paths

    # Guard: refuse to wipe a scope that still has monitors, unless forced.
    monitors = []
    if paths.db_path.exists():
        conn = db.connect(paths.db_path)
        try:
            monitors = db.list_monitors(conn)
        finally:
            conn.close()
    if monitors and not args.force:
        raise ConfigError(
            f"{len(monitors)} monitor(s) still registered; remove them or pass --force"
        )

    for path in systemd.uninstall(paths.scope):
        print(f"removed {path}")

    # Delete cmon-owned data: the database (plus WAL/SHM) and the copied specs.
    for suffix in ("", "-wal", "-shm"):
        paths.db_path.with_name(paths.db_path.name + suffix).unlink(missing_ok=True)
    shutil.rmtree(paths.monitors_dir, ignore_errors=True)
    if args.purge:
        paths.config_file.unlink(missing_ok=True)

    # Prune the scope's dirs only when empty: any user-authored file left in them (cmon
    # creates none of its own here) must survive, keeping its directory alive.
    for directory in (paths.db_path.parent, paths.config_file.parent):
        with contextlib.suppress(OSError):
            directory.rmdir()

    print(style.success(f"tore down {paths.scope} scope"))
    if paths.config_file.parent.exists():
        kept = ", ".join(sorted(p.name for p in paths.config_file.parent.iterdir()))
        print(f"  kept {paths.config_file.parent} ({kept})")
    return 0


def cmd_add(args: argparse.Namespace) -> int:
    """Register a monitor from a spec file or a builtin, copying it into the scope."""
    paths: Paths = args.paths
    if bool(args.spec) == bool(args.builtin):
        raise ConfigError("give a spec path or --builtin NAME, not both or neither")
    if args.builtin:
        source = resolve_builtin(args.builtin)
        default_name = args.builtin
    else:
        source = Path(args.spec).expanduser().resolve()
        if not source.is_file() and not source.is_dir():
            raise ConfigError(f"spec not found: {source}")
        default_name = source.stem
    name = args.name or default_name
    config = _parse_config(args.config)
    read_paths = _validate_read_paths(args.read_path or [], paths.scope)

    # Validate by loading it now, and read its default interval, so a broken spec is
    # rejected at registration rather than at the next tick.
    monitor = load_spec(source, name, config)
    interval = parse_interval(args.interval or monitor.interval)

    now = time.time()
    conn = _open(paths)
    try:
        # Check the name before copying, so a duplicate does not clobber the spec of the
        # monitor already registered under it.
        if db.get_monitor(conn, name) is not None:
            raise ConfigError(
                f"a monitor named {name!r} already exists; remove it or pass --name"
            )
        paths.ensure_dirs()
        # A package spec is a directory (entry module monitor.py); a simple spec is one
        # file. Copy the whole package so its helper modules travel with it.
        if source.is_dir():
            dest = paths.monitors_dir / name
            shutil.copytree(
                source, dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc")
            )
        else:
            dest = paths.monitors_dir / f"{name}.py"
            shutil.copyfile(source, dest)
        db.add_monitor(
            conn,
            name=name,
            spec_path=str(dest),
            interval_seconds=interval,
            config_json=json.dumps(config, sort_keys=True),
            next_due=now,
            created_at=now,
        )
        grant = None
        if read_paths:
            # Grant after registering, and unregister if the grant fails, so no monitor
            # runs without the access it was added with.
            try:
                grant = systemd.install_grant(name, read_paths)
            except (OSError, subprocess.CalledProcessError) as exc:
                db.remove_monitor(conn, name)
                _delete_spec(dest)
                raise ConfigError(
                    f"cannot grant --read-path to {name!r}: {exc}"
                ) from exc
    finally:
        conn.close()
    print(
        style.success(
            f"registered {name!r} (every {human_duration(interval)}); spec at {dest}"
        )
    )
    if grant is not None:
        shown = ", ".join(str(path) for path in read_paths)
        print(f"  read-only access to {shown} via {grant}")
    return 0


def cmd_remove(args: argparse.Namespace) -> int:
    """Unregister a monitor and delete its copied spec."""
    paths: Paths = args.paths
    conn = _open(paths)
    try:
        row = db.get_monitor(conn, args.name)
        removed = db.remove_monitor(conn, args.name)
    finally:
        conn.close()
    if not removed:
        raise ConfigError(f"no monitor named {args.name!r}")
    if row is not None:
        _delete_spec(Path(row.spec_path))
    print(style.success(f"removed {args.name!r}"))
    if paths.scope is Scope.SYSTEM:
        grant = systemd.remove_grant(args.name)
        if grant is not None:
            print(f"  removed its read-only grant {grant}")
    return 0


def cmd_enable(args: argparse.Namespace) -> int:
    """Enable a monitor (idempotent); with --reset, clear its state and reschedule."""
    paths: Paths = args.paths
    conn = _open(paths)
    try:
        if not db.set_enabled(conn, args.name, True):
            raise ConfigError(f"no monitor named {args.name!r}")
        if args.reset:
            db.reset(conn, args.name, time.time())
    finally:
        conn.close()
    if args.reset:
        print(style.success(f"enabled {args.name!r} and reset its state"))
    else:
        print(style.success(f"enabled {args.name!r}"))
    return 0


def cmd_disable(args: argparse.Namespace) -> int:
    """Disable a monitor so the dispatcher skips it, keeping its state."""
    return _set_enabled(args, enabled=False)


def _set_enabled(args: argparse.Namespace, *, enabled: bool) -> int:
    paths: Paths = args.paths
    conn = _open(paths)
    try:
        if not db.set_enabled(conn, args.name, enabled):
            raise ConfigError(f"no monitor named {args.name!r}")
    finally:
        conn.close()
    print(style.success(f"{'enabled' if enabled else 'disabled'} {args.name!r}"))
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    """List registered monitors with cadence, next due, and last status."""
    paths: Paths = args.paths
    conn = _open(paths)
    try:
        rows = db.list_monitors(conn)
    finally:
        conn.close()
    if not rows:
        print("no monitors registered")
        return 0
    now = time.time()
    headers = ("NAME", "ENABLED", "EVERY", "NEXT", "LAST")
    cells: list[tuple[str, ...]] = []
    for row in rows:
        due = row.next_due - now
        nxt = "now" if due <= 0 else f"in {human_duration(due)}"
        enabled = f"{style.enabled_icon(row.enabled)} {'yes' if row.enabled else 'no'}"
        last = f"{style.status_icon(row.last_status)} {row.last_status or '-'}"
        cells.append(
            (row.name, enabled, human_duration(row.interval_seconds), nxt, last)
        )
    # Size each column to its widest cell (header included) so columns stay aligned
    # regardless of monitor name length.
    widths = [
        max(style.visible_len(col) for col in column)
        for column in zip(headers, *cells, strict=True)
    ]
    print(style.bold(_render_row(headers, widths)))
    for row_cells in cells:
        print(_render_row(row_cells, widths))
    return 0


def _render_row(cells: Sequence[str], widths: Sequence[int]) -> str:
    """Pad each cell to its width, join with a space, and drop the trailing padding."""
    padded = (style.pad(cell, width) for cell, width in zip(cells, widths, strict=True))
    return " ".join(padded).rstrip()


def cmd_state(args: argparse.Namespace) -> int:
    """Show the stored state and run metadata for one or all monitors."""
    paths: Paths = args.paths
    conn = _open(paths)
    try:
        rows = [_require(conn, args.name)] if args.name else db.list_monitors(conn)
    finally:
        conn.close()
    if not rows:
        print("no monitors registered")
        return 0
    for row in rows:
        _print_state(row)
    return 0


def _print_state(row: db.MonitorRow) -> None:
    """Print one monitor's registration, scheduling, and stored state."""

    def label(text: str) -> str:
        return style.pad(style.dim(text), 13)

    print(f"{label('monitor:')}{row.name}")
    print(
        f"{label('enabled:')}"
        f"{style.enabled_icon(row.enabled)} {'yes' if row.enabled else 'no'}"
    )
    print(f"{label('interval:')}{human_duration(row.interval_seconds)}")
    print(
        f"{label('last run:')}{_stamp(row.last_run)} "
        f"{style.status_icon(row.last_status)} {row.last_status or 'never run'}"
    )
    if row.last_error:
        print(f"{label('last error:')}{style.red(row.last_error)}")
    print(f"{label('next due:')}{_stamp(row.next_due)}")
    stored = json.loads(row.state_json or "{}")
    print(style.dim("state:"))
    print("  " + json.dumps(stored, indent=2, sort_keys=True).replace("\n", "\n  "))
    print()


def cmd_observe(args: argparse.Namespace) -> int:
    """Run a monitor's observe() probe and print what it sees, changing nothing."""
    paths: Paths = args.paths
    conn = _open(paths)
    try:
        row = _require(conn, args.name)
    finally:
        conn.close()
    monitor = runner.load_monitor(row)
    stored = state.from_dict(monitor.State, json.loads(row.state_json or "{}"))
    obs = monitor.observe()
    print(monitor.render_observe(obs, stored))
    return 0


def cmd_poll(args: argparse.Namespace) -> int:
    """Force one poll of a monitor now, advancing state and sending notifications."""
    paths: Paths = args.paths
    config = _config(paths)
    notifier = build_notifier(config)
    now = time.time()
    conn = _open(paths)
    try:
        row = _require(conn, args.name)
        db.claim(conn, row.name, now + row.interval_seconds)
        conn.commit()
        result = runner.run_one(conn, row, notifier, now)
    finally:
        conn.close()
    print(
        f"{style.status_icon(result.status)} {result.name}: {result.status}, "
        f"{result.sent} notification(s) sent"
    )
    if result.error:
        print(f"  {style.red('error:')} {result.error}")
    return 0 if result.status == "ok" else 1


def cmd_tick(args: argparse.Namespace) -> int:
    """Run every monitor whose next poll is due. This is the dispatcher entry point."""
    paths: Paths = args.paths
    config = _config(paths)
    # A broken notifier must not freeze all monitoring. In the unattended dispatcher,
    # fall back to a notifier that reports every delivery as failed, so monitors still
    # poll and advance their state (and retry the send next poll) instead of the whole
    # tick aborting before any monitor runs. The error is still logged and the exit code
    # stays non-zero, so the failure remains visible in the journal.
    notifier: Notifier
    notify_error: str | None = None
    try:
        notifier = build_notifier(config)
    except ConfigError as exc:
        notify_error = str(exc)
        notifier = LogNotifier(sent=False)
        _log.error("notifier unavailable, polling without delivery: %s", exc)
    conn = _open(paths)
    try:
        results = scheduler.tick(conn, notifier, time.time())
    finally:
        conn.close()
    ran = len(results)
    failed = sum(1 for r in results if r.status != "ok")
    sent = sum(r.sent for r in results)
    icon = style.status_icon("error" if failed or notify_error else "ok")
    failed_str = style.red(str(failed)) if failed else str(failed)
    print(f"{icon} tick: ran {ran}, failed {failed_str}, sent {sent}")
    if notify_error:
        print(f"  {style.red('notifier:')} {notify_error}")
    return 1 if failed or notify_error else 0


def cmd_test(args: argparse.Namespace) -> int:
    """Run a monitor's test cases against step(), optionally delivering the results."""
    paths: Paths = args.paths
    conn = _open(paths)
    try:
        row = _require(conn, args.name)
    finally:
        conn.close()
    monitor = runner.load_monitor(row)
    monitor_config = json.loads(row.config_json or "{}")
    cases = monitor.test_cases()
    if not cases:
        print(f"{row.name!r} defines no test cases")
        return 0

    notifier = build_notifier(_config(paths)) if args.send else None
    ok = True
    for index, case in enumerate(cases):
        label = case.label or f"case {index + 1}"
        try:
            produced = runner.run_case(monitor, case, monitor_config)
        except Exception as exc:  # noqa: BLE001 - a raising step is a failed case, not a crash
            ok = False
            print(f"  {style.error(label)}: step raised {type(exc).__name__}: {exc}")
            continue
        actual = [note.title for note in produced]
        passed = actual == case.expect
        ok = ok and passed
        mark = style.success(label) if passed else style.error(label)
        print(f"  {mark}: expected {case.expect}, got {actual}")
        if notifier is not None:
            for note in produced:
                delivered = notifier.send(note)
                ok = ok and delivered
                outcome = style.green("sent") if delivered else style.red("send FAILED")
                print(f"       {outcome}: {note.title}")
    return 0 if ok else 1


# --- helpers --------------------------------------------------------------------------


def _parse_config(items: list[str] | None) -> dict[str, object]:
    """Parse ``key=value`` pairs, reading each value as JSON, else as a string."""
    result: dict[str, object] = {}
    for item in items or []:
        if "=" not in item:
            raise ConfigError(f"--config expects key=value, got {item!r}")
        key, value = item.split("=", 1)
        try:
            result[key] = json.loads(value)
        except json.JSONDecodeError:
            result[key] = value
    return result


def _stamp(when: float | None) -> str:
    """Render a timestamp as local time, or a dash when unset."""
    if when is None:
        return "-"
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(when))


# --- argument parsing -----------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser with every subcommand."""
    parser = argparse.ArgumentParser(prog="cmon", description=_SUMMARY)
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument(
        "--system",
        dest="scope",
        action="store_const",
        const=Scope.SYSTEM.value,
        help="act on the shared system data root (/var/lib/cmon, /etc/cmon)",
    )
    scope.add_argument(
        "--user",
        dest="scope",
        action="store_const",
        const=Scope.USER.value,
        help="act on the invoking user's data root (default when not root)",
    )
    parser.set_defaults(
        scope=None
    )  # unset: resolved by euid (system as root, else user)
    parser.add_argument(
        "--force",
        action="store_true",
        help="run even if the data root needs a newer cmon (see UPGRADING.md)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    setup = sub.add_parser(
        "setup", help="provision the data root and install the dispatcher timer"
    )
    setup.add_argument(
        "--no-enable", action="store_true", help="write units but do not enable"
    )
    setup.add_argument(
        "--no-service",
        action="store_true",
        help="provision the data root only, skipping systemd",
    )
    setup.add_argument(
        "--upgrade",
        action="store_true",
        help="restamp an existing data root to this cmon's format (see UPGRADING.md)",
    )
    setup.set_defaults(func=cmd_setup)

    teardown = sub.add_parser(
        "teardown", help="remove the dispatcher and data root (reverses setup)"
    )
    teardown.add_argument(
        "--force",
        action="store_true",
        help="proceed even if monitors are still registered, removing them",
    )
    teardown.add_argument(
        "--purge", action="store_true", help="also delete the generated config.toml"
    )
    teardown.set_defaults(func=cmd_teardown)

    add = sub.add_parser("add", help="register a monitor from a spec file or package")
    add.add_argument(
        "spec",
        nargs="?",
        help="path to the monitor spec (.py file, or a package dir with monitor.py)",
    )
    add.add_argument(
        "--builtin",
        metavar="NAME",
        help="register a bundled monitor by name (e.g. heartbeat) instead of a path",
    )
    add.add_argument(
        "--interval", help="poll cadence, e.g. 5m (default: the spec's own)"
    )
    add.add_argument("--name", help="monitor name (default: the spec filename)")
    add.add_argument(
        "--config",
        action="append",
        metavar="KEY=VALUE",
        help="per-monitor config (repeatable)",
    )
    add.add_argument(
        "--read-path",
        action="append",
        metavar="PATH",
        help="system scope: let the probe read PATH under /home, /root, or /run/user, "
        "which the sandbox otherwise hides (repeatable)",
    )
    add.set_defaults(func=cmd_add)

    for name, func, help_text in [
        ("remove", cmd_remove, "unregister a monitor and delete its spec"),
        ("disable", cmd_disable, "disable a monitor"),
        ("observe", cmd_observe, "print what observe() sees, changing nothing"),
        ("poll", cmd_poll, "force one poll now (advances state, sends notifications)"),
    ]:
        one = sub.add_parser(name, help=help_text)
        one.add_argument("name", help="monitor name")
        one.set_defaults(func=func)

    enable = sub.add_parser("enable", help="enable a monitor (idempotent)")
    enable.add_argument("name", help="monitor name")
    enable.add_argument(
        "--reset",
        action="store_true",
        help="also clear its state and history and reschedule it to run now",
    )
    enable.set_defaults(func=cmd_enable)

    test = sub.add_parser("test", help="run the monitor's step() self-tests")
    test.add_argument("name", help="monitor name")
    test.add_argument(
        "--send",
        action="store_true",
        help="also deliver the produced notifications through the real backend",
    )
    test.set_defaults(func=cmd_test)

    sub.add_parser("list", help="list registered monitors").set_defaults(func=cmd_list)

    state_cmd = sub.add_parser(
        "state", help="show stored state for one or all monitors"
    )
    state_cmd.add_argument("name", nargs="?", help="monitor name (default: all)")
    state_cmd.set_defaults(func=cmd_state)

    sub.add_parser(
        "tick", help="run all due monitors (dispatcher entry point)"
    ).set_defaults(func=cmd_tick)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse arguments and run the chosen command, reporting errors cleanly."""
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    parser = build_parser()
    args = parser.parse_args(argv)
    args.paths = paths_for(resolve_scope(args.scope))
    try:
        # setup fixes a mismatch (via --upgrade) and teardown removes the data root, so
        # both are exempt from the guard; every other command checks before it runs.
        if args.command not in ("setup", "teardown"):
            _check_data_version(args.paths, args.force)
        return args.func(args)
    except (ConfigError, SpecError, ValueError) as exc:
        print(style.error(f"cmon: {exc}"), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
