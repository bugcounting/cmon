"""cmon monitor: alert when a filesystem fills past a threshold, and on recovery.

This is the simple reference monitor: it needs no root and reads one easy number, so it
is the one to copy when writing your first spec. It shows every basic feature of the
Monitor contract: an ``observe`` probe, a small state dataclass, a ``step`` state
machine that notifies once per event, ``test_cases`` for ``cmon test``, a
``render_observe`` dry-run view, and a ``build`` factory that reads config.

Register it with:

    cmon add monitors/disk.py --config path=/ --config threshold=90

Config keys (both optional): ``path`` (the filesystem to watch) and ``threshold``
(percent used, 0-100, at or above which to alert).
"""

import shutil
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final

from cmon.notify import Notification
from cmon.spec import Case, Context, Monitor

DEFAULT_PATH: Final[str] = "/"
DEFAULT_THRESHOLD: Final[float] = 90.0


class Event(StrEnum):
    """A notification worth sending."""

    FULL = "full"  # usage crossed the threshold
    RECOVERED = "recovered"  # usage dropped back below it


@dataclass
class DiskState:
    """What the monitor remembers between polls.

    ``alerted`` is the whole state machine: it flips true when the FULL alert is
    delivered and false when RECOVERED is, so each event fires exactly once per crossing
    rather than on every poll while usage stays over the line.
    """

    alerted: bool = False


class DiskMonitor(Monitor):
    """Alert once when a filesystem crosses a usage threshold, and once on recovery."""

    interval = "15m"
    State = DiskState

    def __init__(
        self, *, path: str = DEFAULT_PATH, threshold: float = DEFAULT_THRESHOLD
    ) -> None:
        """Configure the watched filesystem and the percent-used alert threshold."""
        self.path = path
        self.threshold = threshold

    def observe(self) -> float:
        """Return the percent of ``self.path``'s filesystem currently in use."""
        usage = shutil.disk_usage(self.path)
        return usage.used / usage.total * 100

    def step(self, ctx: Context) -> None:
        """Advance the state machine by one poll, notifying on each crossing.

        The ``alerted`` flag only moves when ``ctx.notify`` reports a delivered send, so
        a failed notification is retried next poll instead of being silently dropped.
        """
        st: DiskState = ctx.state
        percent: float = ctx.obs

        if percent >= self.threshold:
            if not st.alerted and ctx.notify(self._compose(Event.FULL, percent)):
                st.alerted = True
        elif st.alerted and ctx.notify(self._compose(Event.RECOVERED, percent)):
            st.alerted = False

    def test_cases(self) -> list[Case]:
        """Exercise each crossing of the threshold, and the two no-fire cases."""
        over = min(self.threshold + 3, 100.0)
        under = max(self.threshold - 10, 0.0)
        full = self._compose(Event.FULL, over).title
        recovered = self._compose(Event.RECOVERED, under).title
        return [
            Case(
                obs=over,
                pre=DiskState(alerted=False),
                expect=[full],
                label="crosses",
            ),
            Case(
                obs=over,
                pre=DiskState(alerted=True),
                expect=[],
                label="already alerted",
            ),
            Case(
                obs=under,
                pre=DiskState(alerted=True),
                expect=[recovered],
                label="recovers",
            ),
            Case(
                obs=under,
                pre=DiskState(alerted=False),
                expect=[],
                label="stays clear",
            ),
        ]

    def render_observe(self, obs: Any, state: Any) -> str:
        """Report what the probe sees and the stored state, changing nothing."""
        percent: float = obs
        over = "over" if percent >= self.threshold else "under"
        return "\n".join(
            [
                f"path:      {self.path}",
                f"used:      {percent:.1f}% ({over} {self.threshold:.0f}% threshold)",
                f"state:     {state}",
            ]
        )

    def _compose(self, event: Event, percent: float) -> Notification:
        """Build the message for an event, given the current percent used."""
        match event:
            case Event.FULL:
                return Notification(
                    title="Disk almost full",
                    message=f"{self.path} is {percent:.1f}% full "
                    f"(threshold {self.threshold:.0f}%).",
                    priority="high",
                    tags="floppy_disk,warning",
                )
            case Event.RECOVERED:
                return Notification(
                    title="Disk usage back to normal",
                    message=f"{self.path} is down to {percent:.1f}%, "
                    f"below the {self.threshold:.0f}% threshold.",
                    priority="default",
                    tags="white_check_mark",
                )


def build(config: Mapping[str, Any]) -> DiskMonitor:
    """Construct the monitor from its registered config."""
    return DiskMonitor(
        path=str(config.get("path", DEFAULT_PATH)),
        threshold=float(config.get("threshold", DEFAULT_THRESHOLD)),
    )
