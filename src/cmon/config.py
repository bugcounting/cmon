"""Resolve where a scope keeps its data and how it delivers notifications.

A single cmon binary serves two scopes: ``system`` (shared, root-run, under /var/lib and
/etc) and ``user`` (the invoking user's XDG tree). The scope determines every path; the
config file within it holds the notify command and, optionally, the env file that feeds
that command its server, channel, and token.
"""

import os
import shlex
import socket
import tomllib
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Final

from cmon.notify import Notifier, ScriptNotifier


class ConfigError(Exception):
    """The configuration is missing something a command needs."""


class Scope(StrEnum):
    """Which data root and systemd manager a command acts on."""

    SYSTEM = "system"
    USER = "user"


def resolve_scope(explicit: str | None) -> Scope:
    """Pick the scope: the explicit choice, else system when root, else user."""
    if explicit is not None:
        return Scope(explicit)
    return Scope.SYSTEM if os.geteuid() == 0 else Scope.USER


@dataclass(frozen=True)
class Paths:
    """Every filesystem location a scope uses."""

    scope: Scope
    db_path: Path
    config_file: Path
    monitors_dir: Path

    def ensure_dirs(self) -> None:
        """Create the directories that hold the database, config, and specs."""
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.monitors_dir.mkdir(parents=True, exist_ok=True)
        self.config_file.parent.mkdir(parents=True, exist_ok=True)


def _user_base(env_var: str, default: Path) -> Path:
    """Resolve an XDG base directory from the environment, falling back to default."""
    value = os.environ.get(env_var)
    return Path(value) if value else default


def paths_for(scope: Scope) -> Paths:
    """Return the filesystem layout for a scope."""
    if scope is Scope.SYSTEM:
        return Paths(
            scope=scope,
            db_path=Path("/var/lib/cmon/cmon.db"),
            config_file=Path("/etc/cmon/config.toml"),
            monitors_dir=Path("/etc/cmon/monitors"),
        )
    home = Path.home()
    state = _user_base("XDG_STATE_HOME", home / ".local" / "state") / "cmon"
    config = _user_base("XDG_CONFIG_HOME", home / ".config") / "cmon"
    return Paths(
        scope=scope,
        db_path=state / "cmon.db",
        config_file=config / "config.toml",
        monitors_dir=config / "monitors",
    )


@dataclass(frozen=True)
class AppConfig:
    """Scope-wide settings loaded from ``config.toml``."""

    identity: str
    # Full invocation line for the delivery command, e.g. "/path/ntfy.sh -M". cmon
    # shlex-splits it and pipes the JSON payload to the command's stdin. ``env_file``
    # (optional) is overlaid on the command's environment, supplying its server,
    # channel, and token.
    command: str = ""
    env_file: str = ""


def load_config(paths: Paths) -> AppConfig:
    """Read ``config.toml`` for a scope, filling defaults for anything absent."""
    data: dict[str, object] = {}
    if paths.config_file.is_file():
        with paths.config_file.open("rb") as handle:
            data = tomllib.load(handle)
    notify = data.get("notify", {})
    if not isinstance(notify, dict):
        raise ConfigError(f"[notify] must be a table in {paths.config_file}")
    return AppConfig(
        identity=str(notify.get("identity") or socket.gethostname()),
        command=str(notify.get("command", "")),
        env_file=str(notify.get("env_file", "")),
    )


def _load_env_file(path: Path) -> dict[str, str]:
    """Parse a ``KEY=value`` env file into a dict.

    Skips blank lines and ``#`` comments, tolerates a leading ``export ``, and strips a
    single pair of matching surrounding quotes from the value. Raises ConfigError when
    the file is missing, so a misconfigured ``env_file`` fails loudly rather than
    silently dropping the auth token.
    """
    if not path.is_file():
        raise ConfigError(f"notify env_file not found: {path}")
    env: dict[str, str] = {}
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].lstrip()
        key, sep, value = line.partition("=")
        if not sep:
            continue
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        env[key] = value
    return env


def build_notifier(config: AppConfig) -> Notifier:
    """Build the configured notifier from config and the environment.

    Raises ConfigError when ``notify.command`` is unset or its first word is not an
    executable file, or when ``env_file`` is set but missing, so a misconfigured scope
    fails loudly at ``poll``/``test`` instead of silently dropping notifications.
    """
    if not config.command:
        raise ConfigError(
            "notify command must be set in config.toml (run `cmon setup` and edit it)"
        )
    argv = shlex.split(config.command)
    if not argv:
        raise ConfigError("notify.command is empty after parsing")
    executable = Path(argv[0])
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise ConfigError(f"notify command is not an executable file: {executable}")
    # Start from the current environment, then let the env file win: it is the source
    # of truth for the server, channel, and token the command authenticates with.
    env = dict(os.environ)
    if config.env_file:
        env.update(_load_env_file(Path(config.env_file)))
    return ScriptNotifier(argv, env=env, identity=config.identity)


CONFIG_SKELETON: Final[str] = """\
# cmon configuration.
#
# Notifications are delivered by handing a JSON payload to an external command on its
# stdin, so one notifier setup serves cmon and everything else on the host. The command
# is the whole invocation line, including the flag that makes it read stdin (an ntfy.sh
# uses -M). cmon runs it, pipes the payload, and reports delivery from its exit code.
#
# System scope only: the command and env_file must live OUTSIDE any user's home (e.g.
# /usr/local/bin and /etc/cmon). The system dispatcher runs hardened with ProtectHome,
# so a path under /home is invisible to it and every tick fails (a monitor's
# `cmon add --read-path` grant does not cover the notifier). Under the user scope a
# path in your own home (as shown below) is fine.

[notify]
command  = "/home/me/scripts/ntfy.sh -M"
# env_file: a KEY=value file overlaid on the command's environment, supplying its
# server, channel, and token. Keep it 0600 so the token stays private.
# env_file = "/home/me/scripts/ntfy.env"
# identity: added to every payload. Defaults to the hostname.
# identity = "myhost"
"""
