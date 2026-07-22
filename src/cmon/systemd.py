"""Render and install the single dispatcher timer and service for a scope.

Each scope gets exactly one timer that fires ``cmon tick`` every minute; per-monitor
cadence lives in the database, not in unit files. The system units carry a hardening
profile and, deliberately, omit the three sandbox options that break monitors which walk
/proc and cgroups.
"""

import shutil
import subprocess
import sys
from pathlib import Path
from typing import Final

from cmon.config import Scope

_SERVICE: Final[str] = "cmon.service"
_TIMER: Final[str] = "cmon.timer"

# ExecStart is filled with the resolved cmon binary and the scope.
_SERVICE_COMMON = """\
[Unit]
Description=cmon monitor dispatcher ({scope} scope)

[Service]
Type=oneshot
ExecStart={cmon} --{scope} tick
"""

# Hardening carried over from the autossh monitor unit. The three forbidden options are
# named so a future editor does not "tighten" the unit into silently breaking probes.
_SYSTEM_HARDENING = """\
# Do NOT add PrivateNetwork=yes, ProtectProc=invisible, or PrivateUsers=yes: monitors
# that inspect the host's connections, PIDs, and root-owned file descriptors need the
# host network namespace, visible processes, and unmapped root. Each breaks them
# silently, by making a live service look dead rather than by failing loudly.
NoNewPrivileges=yes
ProtectSystem=strict
ReadWritePaths=/var/lib/cmon
ProtectHome=yes
PrivateTmp=yes
ProtectKernelTunables=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
"""

_TIMER_UNIT = """\
[Unit]
Description=cmon dispatcher timer ({scope} scope)

[Timer]
# The tick granularity only bounds how late an alert is; per-monitor thresholds are far
# coarser than a minute, so a 1-minute tick is plenty.
OnBootSec=1min
OnUnitActiveSec=1min
AccuracySec=15s
Unit=cmon.service

[Install]
WantedBy=timers.target
"""


def _cmon_executable() -> str:
    """Find the cmon binary to call from the unit, falling back to ``-m cmon``."""
    found = shutil.which("cmon")
    if found:
        return found
    return f"{sys.executable} -m cmon"


def render_units(scope: Scope, cmon: str | None = None) -> dict[str, str]:
    """Return the unit filename to contents for a scope's dispatcher."""
    binary = cmon or _cmon_executable()
    service = _SERVICE_COMMON.format(scope=scope.value, cmon=binary)
    service += _SYSTEM_HARDENING if scope is Scope.SYSTEM else ""
    return {
        _SERVICE: service,
        _TIMER: _TIMER_UNIT.format(scope=scope.value),
    }


def _unit_dir(scope: Scope) -> Path:
    """Return the directory that holds the scope's unit files."""
    if scope is Scope.SYSTEM:
        return Path("/etc/systemd/system")
    return Path.home() / ".config" / "systemd" / "user"


def _systemctl(scope: Scope, *args: str, check: bool = True) -> None:
    """Run systemctl for the scope. Raises on failure unless ``check`` is false."""
    prefix = ["systemctl"] if scope is Scope.SYSTEM else ["systemctl", "--user"]
    subprocess.run([*prefix, *args], check=check)


def install(scope: Scope, *, enable: bool = True) -> list[Path]:
    """Write the dispatcher units for a scope and, unless disabled, enable the timer.

    Returns the paths written. Installing the system scope requires root to write under
    /etc/systemd/system.
    """
    unit_dir = _unit_dir(scope)
    unit_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for filename, contents in render_units(scope).items():
        path = unit_dir / filename
        path.write_text(contents)
        written.append(path)
    if enable:
        _systemctl(scope, "daemon-reload")
        _systemctl(scope, "enable", "--now", _TIMER)
    return written


def uninstall(scope: Scope) -> list[Path]:
    """Disable the timer and remove the dispatcher units for a scope.

    Reverses :func:`install`. Tolerates a partial or non-systemd install: systemctl
    failures are ignored, and only unit files that exist are removed. Returns the paths
    removed.
    """
    unit_dir = _unit_dir(scope)
    present = [
        unit_dir / name for name in (_TIMER, _SERVICE) if (unit_dir / name).exists()
    ]
    if not present:
        return []
    # Disable before deleting the files; the timer may never have been enabled.
    _systemctl(scope, "disable", "--now", _TIMER, check=False)
    removed: list[Path] = []
    for path in present:
        path.unlink(missing_ok=True)
        removed.append(path)
    _systemctl(scope, "daemon-reload", check=False)
    return removed
