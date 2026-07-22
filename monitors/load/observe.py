"""Probe CPU saturation from /proc/loadavg, normalized per core.

This is the "observe" half of the load monitor: it reads the world and changes nothing.
A raw load average is not comparable across machines (a load of 4 saturates a 4-core box
and idles a 32-core one), so the probe divides by the CPU count to yield a per-core
saturation the state machine can threshold uniformly. ``monitor.py`` folds the result
into a state machine.

The parsing lives in pure ``parse_*`` helpers that take text, with thin ``read_*``
wrappers that supply the ``/proc`` contents. That split keeps the parsers unit-testable
without a real ``/proc`` and mirrors the structure of the tunnel monitor's probe.
"""

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Final

LOADAVG: Final[Path] = Path("/proc/loadavg")
CPU_PRESSURE: Final[Path] = Path("/proc/pressure/cpu")


@dataclass(frozen=True)
class LoadSample:
    """CPU load at one instant, normalized by core count.

    ``psi_some10`` is the CPU PSI "some" 10-second average: the percent of the last ten
    seconds in which at least one task stalled waiting for a runnable CPU, or None when
    the kernel does not expose ``/proc/pressure/cpu``. It is an enrichment for the
    human-readable output only; the state machine thresholds on ``per_core`` alone, so
    the monitor works the same on kernels without PSI.
    """

    load1: float
    load5: float
    load15: float
    ncpu: int
    psi_some10: float | None

    @property
    def per_core(self) -> float:
        """Return the 1-minute load average per CPU core."""
        return self.load1 / self.ncpu


def parse_loadavg(text: str) -> tuple[float, float, float]:
    """Return the 1-, 5-, and 15-minute load averages from ``/proc/loadavg`` text.

    The file reads ``0.52 0.58 0.59 1/523 12345``: the three averages, the
    running/total task counts, and the last-created PID. Only the averages matter here.
    """
    fields = text.split()
    return float(fields[0]), float(fields[1]), float(fields[2])


def read_loadavg() -> tuple[float, float, float]:
    """Read the 1-, 5-, and 15-minute load averages from ``/proc/loadavg``."""
    return parse_loadavg(LOADAVG.read_text())


def cpu_count() -> int:
    """Return the number of CPUs available to this process, at least 1.

    Prefers the scheduler affinity mask, which honors cpuset and cgroup limits, so a
    container pinned to two cores is measured against two, not the host's total. Falls
    back to ``os.cpu_count()`` on platforms without affinity. Never returns 0: dividing
    the load by this must be safe even on the strangest host.
    """
    try:
        return len(os.sched_getaffinity(0)) or 1
    except AttributeError:
        return os.cpu_count() or 1


def parse_cpu_psi(text: str) -> float | None:
    """Return the CPU PSI "some" 10-second average as a percent, or None if absent.

    ``/proc/pressure/cpu`` begins with a line like
    ``some avg10=0.00 avg60=0.12 avg300=0.34 total=1234567``. Return the ``avg10``
    value, or None when the text has no such field.
    """
    for line in text.splitlines():
        if not line.startswith("some "):
            continue
        for token in line.split():
            if token.startswith("avg10="):
                return float(token.removeprefix("avg10="))
    return None


def read_cpu_psi() -> float | None:
    """Read the CPU PSI "some" 10-second average, or None when PSI is unavailable.

    ``/proc/pressure/cpu`` is absent on kernels built without ``CONFIG_PSI`` or booted
    with it disabled, so a missing file is normal and reported as None, not an error.
    """
    try:
        return parse_cpu_psi(CPU_PRESSURE.read_text())
    except OSError:
        return None


def sample() -> LoadSample:
    """Read the current load and CPU pressure into a LoadSample."""
    load1, load5, load15 = read_loadavg()
    return LoadSample(
        load1=load1,
        load5=load5,
        load15=load15,
        ncpu=cpu_count(),
        psi_some10=read_cpu_psi(),
    )
