"""Tests for rendering the dispatcher units."""

from cmon.config import Scope
from cmon.systemd import render_units


def test_system_units_run_the_system_scope() -> None:
    units = render_units(Scope.SYSTEM, cmon="/usr/local/bin/cmon")
    service = units["cmon.service"]
    assert "ExecStart=/usr/local/bin/cmon --system tick" in service
    assert "Type=oneshot" in service


def test_system_units_carry_hardening_and_warn_off_the_breakers() -> None:
    service = render_units(Scope.SYSTEM, cmon="cmon")["cmon.service"]
    assert "ProtectSystem=strict" in service
    assert "ReadWritePaths=/var/lib/cmon" in service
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
