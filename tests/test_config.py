"""Tests for scope resolution, paths, and configuration loading."""

import socket
from pathlib import Path
from typing import Any

import pytest

from cmon import config as cfg
from cmon.notify import ScriptNotifier


def test_resolve_scope_honors_explicit_choice() -> None:
    assert cfg.resolve_scope("system") is cfg.Scope.SYSTEM
    assert cfg.resolve_scope("user") is cfg.Scope.USER


def test_resolve_scope_defaults_by_euid(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cfg.os, "geteuid", lambda: 0)
    assert cfg.resolve_scope(None) is cfg.Scope.SYSTEM
    monkeypatch.setattr(cfg.os, "geteuid", lambda: 1000)
    assert cfg.resolve_scope(None) is cfg.Scope.USER


def test_system_paths_are_fixed() -> None:
    paths = cfg.paths_for(cfg.Scope.SYSTEM)
    assert paths.db_path == Path("/var/lib/cmon/cmon.db")
    assert paths.config_file == Path("/etc/cmon/config.toml")
    assert paths.monitors_dir == Path("/etc/cmon/monitors")


def test_user_paths_follow_xdg(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    paths = cfg.paths_for(cfg.Scope.USER)
    assert paths.db_path == tmp_path / "state" / "cmon" / "cmon.db"
    assert paths.config_file == tmp_path / "config" / "cmon" / "config.toml"


def _executable(path: Path) -> Path:
    """Create an executable no-op script at ``path`` and return it."""
    path.write_text("#!/bin/sh\nexit 0\n")
    path.chmod(0o755)
    return path


def test_load_config_uses_hostname_when_identity_absent(tmp_path: Path) -> None:
    config_file = tmp_path / "config.toml"
    config_file.write_text('[notify]\ncommand = "/opt/ntfy.sh -M"\n')
    paths = cfg.Paths(cfg.Scope.USER, tmp_path / "db", config_file, tmp_path / "mon")
    loaded = cfg.load_config(paths)
    assert loaded.command == "/opt/ntfy.sh -M"
    assert loaded.identity == socket.gethostname()


def test_load_config_defaults_when_file_absent(tmp_path: Path) -> None:
    paths = cfg.Paths(
        cfg.Scope.USER, tmp_path / "db", tmp_path / "missing.toml", tmp_path / "mon"
    )
    loaded = cfg.load_config(paths)
    assert loaded.command == ""
    assert loaded.env_file == ""


def test_load_config_reads_notify_table(tmp_path: Path) -> None:
    command = "/opt/ntfy.sh -M"
    env_file = "/opt/ntfy.env"
    config_file = tmp_path / "config.toml"
    config_file.write_text(
        f'[notify]\ncommand = "{command}"\nenv_file = "{env_file}"\nidentity = "box"\n'
    )
    paths = cfg.Paths(cfg.Scope.USER, tmp_path / "db", config_file, tmp_path / "mon")
    loaded = cfg.load_config(paths)
    assert loaded.command == command
    assert loaded.env_file == env_file
    assert loaded.identity == "box"


def test_build_notifier_requires_command() -> None:
    with pytest.raises(cfg.ConfigError):
        cfg.build_notifier(cfg.AppConfig(identity="h"))


def test_build_notifier_returns_script_notifier(tmp_path: Path) -> None:
    script = _executable(tmp_path / "ntfy.sh")
    configured = cfg.AppConfig(identity="h", command=f"{script} -M")
    notifier = cfg.build_notifier(configured)
    assert isinstance(notifier, ScriptNotifier)
    # The flag rides along with the executable in the parsed command vector.
    assert notifier._command == [str(script), "-M"]


def test_build_notifier_requires_executable(tmp_path: Path) -> None:
    plain = tmp_path / "ntfy.sh"
    plain.write_text("#!/bin/sh\n")  # exists but not executable
    configured = cfg.AppConfig(identity="h", command=f"{plain} -M")
    with pytest.raises(cfg.ConfigError):
        cfg.build_notifier(configured)


def test_build_notifier_requires_env_file_present(tmp_path: Path) -> None:
    script = _executable(tmp_path / "ntfy.sh")
    configured = cfg.AppConfig(
        identity="h",
        command=f"{script} -M",
        env_file=str(tmp_path / "missing.env"),
    )
    with pytest.raises(cfg.ConfigError):
        cfg.build_notifier(configured)


def test_env_file_token_reaches_notifier(tmp_path: Path) -> None:
    token = "s3cr3t-token"
    env_file = tmp_path / "ntfy.env"
    env_file.write_text(f'# auth\nexport NTFY_TOKEN="{token}"\n')
    script = _executable(tmp_path / "ntfy.sh")
    configured = cfg.AppConfig(
        identity="h",
        command=f"{script} -M",
        env_file=str(env_file),
    )
    notifier: Any = cfg.build_notifier(configured)
    assert notifier._env["NTFY_TOKEN"] == token


@pytest.mark.parametrize(
    ("line", "key", "value"),
    [
        ("PLAIN=value", "PLAIN", "value"),
        ('QUOTED="quoted value"', "QUOTED", "quoted value"),
        ("SINGLE='single'", "SINGLE", "single"),
        ("export EXPORTED=exp", "EXPORTED", "exp"),
        ("SPACED = spaced", "SPACED", "spaced"),
    ],
)
def test_load_env_file_parses_lines(
    tmp_path: Path, line: str, key: str, value: str
) -> None:
    env_file = tmp_path / "vars.env"
    env_file.write_text(f"# a comment\n\n{line}\n")
    parsed = cfg._load_env_file(env_file)
    assert parsed == {key: value}


def test_load_env_file_missing_raises(tmp_path: Path) -> None:
    with pytest.raises(cfg.ConfigError):
        cfg._load_env_file(tmp_path / "nope.env")
