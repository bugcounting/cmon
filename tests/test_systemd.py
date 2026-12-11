"""Tests for rendering the dispatcher units and the per-monitor read-only grants."""

import subprocess
from pathlib import Path

import pytest

from cmon import systemd
from cmon.config import Scope
from cmon.systemd import render_grant, render_units


def test_system_units_run_the_system_scope() -> None:
    units = render_units(Scope.SYSTEM, cmon="/usr/local/bin/cmon")
    service = units["cmon.service"]
    assert "ExecStart=/usr/local/bin/cmon --system tick" in service
    assert "Type=oneshot" in service


def test_system_units_carry_hardening_and_warn_off_the_breakers() -> None:
    service = render_units(Scope.SYSTEM, cmon="cmon")["cmon.service"]
    assert "ProtectSystem=strict" in service
    assert "ReadWritePaths=/var/lib/cmon" in service
    # tmpfs, not yes: systemd cannot bind a grant under /home with ProtectHome=yes.
    assert "ProtectHome=tmpfs" in service
    assert "ProtectHome=yes" not in service
    # The three sandbox options that silently break /proc-walking monitors are named
    # so nobody adds them; the rendered unit must keep that warning.
    for forbidden in ("PrivateNetwork", "ProtectProc=invisible", "PrivateUsers"):
        assert forbidden in service


def test_user_units_run_the_user_scope_without_system_hardening() -> None:
    service = render_units(Scope.USER, cmon="cmon")["cmon.service"]
    assert "--user tick" in service
    assert "ProtectSystem=strict" not in service


def test_timer_fires_every_minute() -> None:
    timer = render_units(Scope.SYSTEM, cmon="cmon")["cmon.timer"]
    assert "OnUnitActiveSec=1min" in timer
    assert "Unit=cmon.service" in timer
    assert "WantedBy=timers.target" in timer


@pytest.mark.parametrize(
    "paths",
    [
        pytest.param([Path("/home/me")], id="one-path"),
        pytest.param([Path("/home/me/app"), Path("/root/conf")], id="several-paths"),
    ],
)
def test_grant_binds_each_path_read_only_and_tolerates_missing_ones(
    paths: list[Path],
) -> None:
    dropin = render_grant("fauxprez", paths)
    assert "[Service]" in dropin.splitlines()
    bound = [
        line for line in dropin.splitlines() if line.startswith("BindReadOnlyPaths=")
    ]
    # The "-" prefix keeps a vanished path from stopping the whole dispatcher.
    assert bound == [f"BindReadOnlyPaths=-{path}" for path in paths]


@pytest.fixture
def unit_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Point the unit directory at a temporary tree and record systemctl calls."""
    monkeypatch.setattr(systemd, "_unit_dir", lambda _scope: tmp_path)
    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        systemd, "_systemctl", lambda _scope, *args, check=True: calls.append(args)
    )
    return tmp_path


def test_install_and_remove_grant_write_and_delete_the_dropin(unit_dir: Path) -> None:
    name, granted = "fauxprez", [Path("/home/me")]
    path = systemd.install_grant(name, granted)
    assert path == unit_dir / "cmon.service.d" / f"monitor-{name}.conf"
    assert path.read_text() == render_grant(name, granted)
    assert systemd.remove_grant(name) == path
    assert not path.exists()
    assert systemd.remove_grant(name) is None


def test_install_grant_leaves_nothing_when_the_reload_fails(
    unit_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing(_scope: Scope, *args: str, check: bool = True) -> None:
        raise subprocess.CalledProcessError(1, ["systemctl", *args])

    monkeypatch.setattr(systemd, "_systemctl", failing)
    with pytest.raises(subprocess.CalledProcessError):
        systemd.install_grant("fauxprez", [Path("/home/me")])
    assert not list(unit_dir.rglob("*.conf"))


def test_uninstall_removes_the_units_and_every_grant(unit_dir: Path) -> None:
    (unit_dir / "cmon.service").write_text("")
    (unit_dir / "cmon.timer").write_text("")
    grant = systemd.install_grant("fauxprez", [Path("/home/me")])
    removed = systemd.uninstall(Scope.SYSTEM)
    assert grant in removed
    assert not (unit_dir / "cmon.service.d").exists()
