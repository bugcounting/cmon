#!/usr/bin/env python3
"""Probe the current value of every thing this monitor watches.

TEMPLATE. Rename ``thing`` throughout, and replace the placeholders marked ``TODO``. The
bulleted list below states the choices behind a probe; rewrite it for the real source.

- Reads ``/sys/class/thing/*/value`` directly, so it needs no external tool.
- Identifies each thing by its stable directory name, never by an enumeration index,
  which can shuffle between reboots.
- Reports what it could read and skips what it could not: a source that exposes only
  part of what it documents is normal, and must not fail the whole poll.
- Splits parsing (the pure ``parse_value``) from I/O (the ``read_*`` wrappers), so the
  parser is unit-testable without the real source.
"""

import argparse
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Final

# TODO: point this at the real source.
THINGS_ROOT: Final[Path] = Path("/sys/class/thing")

# The value at which a thing counts as a problem, used for any thing whose source does
# not declare a limit of its own. The monitor can override it through --config.
DEFAULT_THRESHOLD: Final[float] = 100.0


@dataclass(frozen=True)
class ThingReading:
    """One thing's value at one instant, with the threshold it is judged against.

    Attrs:
        name: the thing's stable identity, used both for selection and for display.
        value: the current value, in the unit ``parse_value`` produces.
        threshold: the value at or above which this thing counts as a problem.
    """

    name: str
    value: float
    threshold: float

    @property
    def over(self) -> bool:
        """Whether the thing has reached its threshold."""
        return self.value >= self.threshold

    @property
    def margin(self) -> float:
        """How far the value sits above its threshold; negative while it is healthy."""
        return self.value - self.threshold

    def __str__(self) -> str:
        """Render object state as ``{name}: {value} (threshold {t}, {status})``."""
        status = "OVER" if self.over else "ok"
        return (
            f"{self.name}: {self.value:.1f} (threshold {self.threshold:.1f}, {status})"
        )


@dataclass(frozen=True)
class ThingSample:
    """The readings of every watched thing at one instant."""

    readings: tuple[ThingReading, ...]

    @property
    def worst(self) -> ThingReading | None:
        """Return the reading furthest above its threshold, or None when none read."""
        return max(self.readings, key=lambda reading: reading.margin, default=None)

    def summary(self) -> str:
        """Return a one-line summary naming the worst thing."""
        worst = self.worst
        if worst is None:
            return "no readable things"
        return f"worst: {worst}"

    def __str__(self) -> str:
        """Render every thing worst-first, marking the worst with ``*``."""
        worst = self.worst
        if not self.readings:
            return "things:\n    (no readable things)"
        lines = ["things:"]
        for reading in sorted(self.readings, key=lambda r: r.margin, reverse=True):
            mark = " *" if reading is worst else "  "
            lines.append(f" {mark} {reading}")
        return "\n".join(lines)


def parse_value(text: str) -> float:
    """Parse one raw reading into the unit the monitor works in.

    Kept pure and separate from the I/O below, so it can be exercised without the real
    source. Raise ValueError on anything unparsable; the caller turns that into a skip.
    """
    # TODO: convert from the source's own unit, e.g. millidegrees to degrees.
    return float(text.strip())


def _read_value(path: Path) -> float | None:
    """Read one thing's value, or None when the file is absent or malformed.

    A missing or unreadable file is normal: not every thing exposes every attribute, so
    partial exposure must not raise.
    """
    try:
        return parse_value(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def read_things(root: Path = THINGS_ROOT) -> list[ThingReading]:
    """Read every thing under ``root``, skipping the ones that do not answer."""
    readings: list[ThingReading] = []
    try:
        entries = sorted(root.iterdir())
    except OSError:
        # The source is absent on this host: report nothing rather than raising, so the
        # monitor records an empty sample instead of a failed run.
        return readings
    for entry in entries:
        value = _read_value(entry / "value")  # TODO: the real attribute file
        if value is None:
            continue  # not a thing, or it stopped answering while we walked
        readings.append(
            ThingReading(name=entry.name, value=value, threshold=DEFAULT_THRESHOLD)
        )
    return readings


def select(
    readings: Sequence[ThingReading], names: Sequence[str] | None
) -> list[ThingReading]:
    """Keep only the named things, or all of them when ``names`` is empty.

    An unknown name is ignored rather than reported: a thing can disappear across a
    reboot, and a probe that failed on a stale name would stop reporting the rest.
    """
    if not names:
        return list(readings)
    wanted = set(names)
    return [reading for reading in readings if reading.name in wanted]


def sample(names: Sequence[str] | None = None, root: Path = THINGS_ROOT) -> ThingSample:
    """Read every watched thing right now, as one observation."""
    return ThingSample(readings=tuple(select(read_things(root), names)))


def main(argv: Sequence[str] | None = None) -> int:
    """Print the current readings.

    Return 1 when any watched thing is at or above its threshold, else 0.
    """
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "--thing",
        action="append",
        metavar="NAME",
        help="Watch only this thing (repeatable); default watches all.",
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="List every thing with its threshold (by default, only the worst).",
    )
    args = parser.parse_args(argv)

    obs = sample(args.thing)
    print(obs if args.verbose else obs.summary())
    return 1 if any(reading.over for reading in obs.readings) else 0


if __name__ == "__main__":
    sys.exit(main())
