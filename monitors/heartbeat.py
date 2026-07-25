"""Send an unconditional notification on a schedule — cmon monitor spec.

- The schedule is a calendar *slot*: a time of day and an optional set of weekdays,
  all interpreted in local time. The heartbeat is sent when the last delivered one
  predates the most recent slot.
- A failed send leaves the heartbeat due, so the next poll retries it.
- The first poll after registering the monitor always sends, confirming the notification
  path at install time.

Configuration keys and defaults:
- at: the schedule slot: a time of day with an optional weekday list
      Examples: "mon 13:00" weekly, "13:00" daily, "mon,thu 13:00" twice a week
      (default "mon 13:00")
- priority: the ``ntfy`` priority to send at, so a routine ping can be routed quietly
            (default "default")

The poll cadence is deliberately much shorter than the schedule (default 1 hour), and
the two are independent: ``interval`` only decides how often ``step`` runs, and ``step``
decides whether a heartbeat is owed.
"""

import re
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, Final

from cmon.duration import ago, human_duration
from cmon.notify import Notification
from cmon.spec import Case, Context, Monitor

DEFAULT_AT: Final[str] = "mon 13:00"
DEFAULT_PRIORITY: Final[str] = "default"

# A heartbeat closer than this to its slot counts as on time: the poll cadence alone
# costs minutes, and reporting that as lateness would be noise on every single send.
LATE_REPORT_SECONDS: Final[int] = 15 * 60

_UPTIME_PATH: Final[Path] = Path("/proc/uptime")

_WEEKDAYS: Final[dict[str, int]] = {
    "mon": 0,
    "tue": 1,
    "wed": 2,
    "thu": 3,
    "fri": 4,
    "sat": 5,
    "sun": 6,
}
_ALL_DAYS: Final[frozenset[int]] = frozenset(_WEEKDAYS.values())

# "09:00" or "mon 09:00" or "mon,thu 09:00", case and spacing forgiving.
_AT_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^(?:(?P<days>[a-z]{3}(?:,[a-z]{3})*)\s+)?(?P<hour>\d{1,2}):(?P<minute>\d{2})$"
)

_STAMP: Final[str] = "%a %d %b %H:%M"  # e.g. "Mon 27 Jul 09:00"


def _stamp(when: float) -> str:
    """Render a timestamp as a local wall-clock label, e.g. "Mon 27 Jul 09:00"."""
    return datetime.fromtimestamp(when).strftime(_STAMP)


class Event(StrEnum):
    """A notification worth sending."""

    FIRST = "first"  # the first heartbeat, right after registration
    DUE = "due"  # a scheduled heartbeat
    DELAYED = "delayed"  # a scheduled one that took failed attempts to get out


@dataclass
class HeartbeatState:
    """What the monitor remembers between polls.

    ``last_sent`` is the whole schedule: a heartbeat is owed exactly when it predates
    the most recent slot, so it is both the "already sent this slot" guard and the retry
    mechanism. ``due_since`` holds the slot of a heartbeat still owed, so one that has
    been failing since Monday still says Monday after Tuesday's slot has also passed.
    ``failures`` counts consecutive failed attempts on that heartbeat, and is what turns
    a routine heartbeat into a delayed one.
    """

    last_sent: float | None = None
    due_since: float | None = None
    failures: int = 0

    def __str__(self) -> str:
        """Report the stored facts as labelled lines, for ``cmon observe``.

        Spans are relative to the current time, so this reads as a status line rather
        than as a record. ``repr`` still gives the dataclass's exact field values.
        """
        now = time.time()
        sent = (
            f"{_stamp(self.last_sent)} ({ago(now, self.last_sent)})"
            if self.last_sent is not None
            else "never"
        )
        if self.due_since is None:
            pending = "none"
        else:
            # A failure count only ever accompanies a heartbeat still owed: step clears
            # both together on a delivered send.
            attempts = (
                f", {self.failures} failed attempt{'s' if self.failures > 1 else ''}"
                if self.failures
                else ""
            )
            pending = (
                f"due {_stamp(self.due_since)} "
                f"({human_duration(now - self.due_since)} late){attempts}"
            )
        return f"last sent: {sent}\npending:   {pending}"


def _parse_at(text: str) -> tuple[frozenset[int], int, int]:
    """Parse a schedule like "mon 09:00" into its weekdays, hour, and minute.

    An omitted weekday list means every day. Raise ValueError on anything else, so a
    mistyped schedule fails at ``cmon add`` rather than silently never firing.
    """
    match = _AT_PATTERN.match(text.strip().lower())
    if match is None:
        raise ValueError(f"invalid schedule: {text!r} (expected e.g. 'mon 09:00')")
    hour, minute = int(match["hour"]), int(match["minute"])
    if hour > 23 or minute > 59:
        raise ValueError(f"invalid time of day in schedule: {text!r}")
    if match["days"] is None:
        return _ALL_DAYS, hour, minute
    names = match["days"].split(",")
    unknown = [name for name in names if name not in _WEEKDAYS]
    if unknown:
        raise ValueError(f"unknown weekday(s) {unknown} in schedule: {text!r}")
    return frozenset(_WEEKDAYS[name] for name in names), hour, minute


class HeartbeatMonitor(Monitor):
    """Send one notification per scheduled slot, retrying until one is delivered."""

    interval = "1h"
    State = HeartbeatState

    def __init__(
        self, *, at: str = DEFAULT_AT, priority: str = DEFAULT_PRIORITY
    ) -> None:
        """Configure the schedule and the priority heartbeats are sent at."""
        self.at = at
        self.priority = priority
        self.days, self.hour, self.minute = _parse_at(at)

    def observe(self) -> float | None:
        """Return the host's uptime in seconds, or None where /proc is unavailable.

        There is nothing to probe for a heartbeat: this only gives the message something
        concrete to carry, so a delivered heartbeat also reports a reboot.
        """
        try:
            return float(_UPTIME_PATH.read_text(encoding="utf-8").split()[0])
        except (OSError, IndexError, ValueError):
            return None

    def step(self, ctx: Context) -> None:
        """Send the heartbeat this slot owes, if any, and retry one that failed.

        ``last_sent`` moves only when ``ctx.notify`` reports a delivered send, so a
        failed heartbeat stays owed and the next poll tries again instead of losing it.
        """
        st: HeartbeatState = ctx.state
        slot = self._previous_slot(ctx.now)
        if st.last_sent is not None and st.last_sent >= slot:
            return  # this slot's heartbeat already went out

        if st.due_since is None:
            # The first heartbeat is owed from now, not from a slot nobody was watching.
            st.due_since = slot if st.last_sent is not None else ctx.now
        if st.last_sent is None:
            event = Event.FIRST
        elif st.failures:
            event = Event.DELAYED
        else:
            event = Event.DUE

        if ctx.notify(self._compose(event, ctx.obs, st, ctx.now)):
            st.last_sent = ctx.now
            st.due_since = None
            st.failures = 0
        else:
            st.failures += 1

    def test_cases(self) -> list[Case]:
        """Drive step() through each event, and the one case that must stay silent.

        ``now`` is an arbitrary base; the slot is derived from the schedule rather than
        written as a literal, so the cases hold in any host timezone.
        """
        now = 1_700_000_000.0
        slot = self._previous_slot(now)
        uptime = 3 * 86400.0
        first = self._compose(Event.FIRST, uptime, HeartbeatState(), now).title
        due = self._compose(
            Event.DUE, uptime, HeartbeatState(due_since=slot), now
        ).title
        delayed = self._compose(
            Event.DELAYED, uptime, HeartbeatState(due_since=slot, failures=2), now
        ).title
        return [
            Case(
                obs=uptime,
                now=now,
                pre=HeartbeatState(),
                expect=[first],
                label="first run",
            ),
            Case(
                obs=uptime,
                now=now,
                pre=HeartbeatState(last_sent=slot + 60),
                expect=[],
                label="already sent this slot",
            ),
            Case(
                obs=uptime,
                now=now,
                pre=HeartbeatState(last_sent=slot - 1),
                expect=[due],
                label="slot passed",
            ),
            Case(
                obs=uptime,
                now=now,
                pre=HeartbeatState(last_sent=slot - 86400, due_since=slot, failures=2),
                expect=[delayed],
                label="retry after failures",
            ),
        ]

    def render_observe(self, obs: Any, state: Any) -> str:
        """Report the schedule, the stored state, and what the probe saw.

        The state speaks for itself through ``str``; only the schedule lines, which need
        the monitor's own configuration, and the uptime from ``observe`` are added here.
        """
        uptime: float | None = obs
        st: HeartbeatState = state
        now = time.time()
        owed = st.last_sent is None or st.last_sent < self._previous_slot(now)
        following = self._next_slot(now)
        return "\n".join(
            [
                f"schedule:  {self.at} (local time)",
                f"next slot: {_stamp(following)} "
                f"(in {human_duration(following - now)})",
                f"due now:   {'yes' if owed else 'no'}",
                str(st),
                f"uptime:    "
                f"{human_duration(uptime) if uptime is not None else '(unavailable)'}",
            ]
        )

    def _previous_slot(self, now: float) -> float:
        """Return the most recent scheduled instant at or before ``now``."""
        return self._walk(now, step=timedelta(days=-1))

    def _next_slot(self, now: float) -> float:
        """Return the first scheduled instant strictly after ``now``."""
        return self._walk(now, step=timedelta(days=1))

    def _walk(self, now: float, *, step: timedelta) -> float:
        """Find the slot nearest ``now`` in the direction of ``step``.

        The arithmetic runs on *naive* local datetimes and converts once at the end:
        replacing the hour on an aware datetime would carry the UTC offset of ``now``
        across a DST change, moving the slot by an hour. A naive calendar walk followed
        by ``astimezone`` resolves the offset that actually applies on that date, so the
        heartbeat keeps its wall-clock time all year.
        """
        local = datetime.fromtimestamp(now)
        candidate = local.replace(
            hour=self.hour, minute=self.minute, second=0, microsecond=0
        )
        backwards = step < timedelta(0)
        if (candidate > local) if backwards else (candidate <= local):
            candidate += step
        while candidate.weekday() not in self.days:  # at most six more days either way
            candidate += step
        return candidate.astimezone().timestamp()

    def _compose(
        self, event: Event, uptime: float | None, st: HeartbeatState, now: float
    ) -> Notification:
        """Build the message for an event, given the probe and the pending heartbeat."""
        lines = self._body(event, uptime, st, now)
        match event:
            case Event.FIRST:
                return Notification(
                    title="Heartbeat monitor installed",
                    message="\n".join(lines),
                    priority=self.priority,
                    tags="heartbeat",
                )
            case Event.DUE:
                return Notification(
                    title="Heartbeat",
                    message="\n".join(lines),
                    priority=self.priority,
                    tags="heartbeat",
                )
            case Event.DELAYED:
                return Notification(
                    title="Heartbeat (delayed)",
                    message="\n".join(lines),
                    priority=self.priority,
                    tags="heartbeat,warning",
                )

    def _body(
        self, event: Event, uptime: float | None, st: HeartbeatState, now: float
    ) -> list[str]:
        """Build the message body, reporting only the facts that apply this time."""
        if event is Event.FIRST:
            lines = ["cmon is polling and can reach this notification channel."]
        else:
            lines = ["cmon and its notification path are working."]
            if st.last_sent is not None:
                lines.append(f"Previous heartbeat: {ago(now, st.last_sent)}.")

        late_by = now - st.due_since if st.due_since is not None else 0.0
        if event is not Event.FIRST and late_by >= LATE_REPORT_SECONDS:
            lines.append(
                f"Due {_stamp(st.due_since or now)}, late by {human_duration(late_by)}."
            )
        if st.failures:
            lines.append(
                f"Delivered after {st.failures} failed "
                f"attempt{'s' if st.failures > 1 else ''}."
            )
        if uptime is not None:
            lines.append(f"Host up {human_duration(uptime)}.")
        following = self._next_slot(now)
        lines.append(
            f"Next heartbeat: {_stamp(following)} "
            f"(in {human_duration(following - now)})."
        )
        return lines


def build(config: Mapping[str, Any]) -> HeartbeatMonitor:
    """Construct the monitor from its registered config."""
    return HeartbeatMonitor(
        at=str(config.get("at", DEFAULT_AT)),
        priority=str(config.get("priority", DEFAULT_PRIORITY)),
    )
