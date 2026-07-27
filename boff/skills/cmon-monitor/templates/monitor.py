"""Alert when a thing holds above its threshold, and on recovery — cmon monitor spec.

TEMPLATE. Rename ``thing`` throughout, and replace the placeholders marked ``TODO``. The
bulleted list below states the alerting policy; rewrite it for the real one.

- "over" fires only after a thing holds at or above its threshold for ``sustain``
  seconds, so a brief spike does not wake anyone.
- It repeats every ``repeat_every`` while the thing stays over, and clears on recovery.
- A ``deadband`` adds hysteresis on the clearing side, so a value sitting at the
  threshold does not flap between alert and recovery.
- Only one alert is ever outstanding: state carries a single ``alerting`` flag.

Configuration keys and defaults:
- threshold: the value at or above which a thing counts as a problem (default 100)
- sustain: the minimum seconds to hold at or above the threshold before alerting
           (default 5 minutes)
- repeat_every: the minimum seconds between repeats while it stays over
                (default 6 hours)
- deadband: how far below the threshold the value must fall to clear the alert
            (default 5)
- things: a list of thing names to watch (default None, which watches all)
"""

import time
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final

from cmon.duration import ago, human_duration
from cmon.notify import Notification
from cmon.spec import Case, Context, Monitor

from .check_thing import DEFAULT_THRESHOLD, ThingReading, ThingSample, sample

DEFAULT_SUSTAIN: Final[int] = 5 * 60
DEFAULT_REPEAT_EVERY: Final[int] = 6 * 3600
DEFAULT_DEADBAND: Final[float] = 5.0


class Event(StrEnum):
    """A notification worth sending."""

    OVER = "over"  # a thing held at or above its threshold past the sustain window
    STILL_OVER = "still_over"  # a reminder while it remains over
    RECOVERED = "recovered"  # back below the threshold, by more than the deadband


@dataclass
class ThingState:
    """What the monitor remembers between polls.

    Every field is a primitive so the state round-trips through JSON, which cmon
    persists after each poll. All timestamps are seconds since the epoch.

    Attrs:
        alerting: whether an alert is currently outstanding, so recovery fires once.
        over_since: when a thing first reached its threshold, or None while all are
            below it.
        last_notify: when the last notification was sent, pacing ``repeat_every``; None
            when none has been sent.
        last_value: the last worst value seen. It does not drive the machine, but
            keeping it explicit makes the persisted state self-describing.
    """

    alerting: bool = False
    over_since: float | None = None
    last_notify: float | None = None
    last_value: float | None = None

    def describe(self, now: float) -> str:
        """Render the state as of ``now``, timestamps shown as elapsed durations."""
        status = "alerting" if self.alerting else "clear"
        if self.over_since is not None:
            status += f"  (over for {human_duration(now - self.over_since)})"
        value = "n/a" if self.last_value is None else f"{self.last_value:.1f}"
        last = "never" if self.last_notify is None else ago(now, self.last_notify)
        return f"Status: {status}\nValue:  {value}\nNotify: {last}"

    def __str__(self) -> str:
        """Render the state as of the current wall-clock time."""
        return self.describe(time.time())


class ThingMonitor(Monitor):
    """Alert when a thing holds at or above its threshold, then clear on recovery."""

    interval = "5m"
    State = ThingState

    def __init__(
        self,
        *,
        threshold: float = DEFAULT_THRESHOLD,
        sustain: int = DEFAULT_SUSTAIN,
        repeat_every: int = DEFAULT_REPEAT_EVERY,
        deadband: float = DEFAULT_DEADBAND,
        things: list[str] | None = None,
    ) -> None:
        """Configure the threshold, timing, deadband, and the things to watch."""
        self.threshold = threshold
        self.sustain = sustain
        self.repeat_every = repeat_every
        self.deadband = deadband
        self.things = things

    def observe(self) -> ThingSample:
        """Return the current value of every watched thing."""
        return sample(self.things)

    def step(self, ctx: Context) -> None:
        """Fold one sample into the state, alerting when a thing holds over its limit.

        Bookkeeping only moves when ``ctx.notify`` reports a delivered send, so a failed
        notification is retried on the next poll instead of being silently dropped.
        """
        st: ThingState = ctx.state
        obs: ThingSample = ctx.obs
        now = ctx.now

        worst = obs.worst
        st.last_value = None if worst is None else worst.value

        # 1. Nothing was readable: hold the current state rather than guess a recovery.
        if worst is None:
            ctx.log("no readable things; keeping the previous state")
            return

        # 2. A thing is at or above its threshold.
        if worst.over:
            if st.over_since is None:
                st.over_since = now
            elapsed = now - st.over_since
            ## 2.1 The first alert, once the value has held long enough.
            if not st.alerting:
                if elapsed >= self.sustain and ctx.notify(
                    self._compose(Event.OVER, worst, elapsed)
                ):
                    st.alerting = True
                    st.last_notify = now
            ## 2.2 A reminder while it stays over, paced by repeat_every.
            elif now - (st.last_notify or 0) >= self.repeat_every and ctx.notify(
                self._compose(Event.STILL_OVER, worst, elapsed)
            ):
                st.last_notify = now
            return

        # 3. Everything is below its threshold. While an alert is outstanding, require
        #    the value to fall a further deadband before clearing, so a value sitting
        #    at the threshold does not flap.
        if st.alerting:
            if worst.value > worst.threshold - self.deadband:
                return
            elapsed = now - (st.over_since or now)
            if not ctx.notify(self._compose(Event.RECOVERED, worst, elapsed)):
                return  # retry the recovery notice next poll rather than losing it
            st.alerting = False
            st.last_notify = now
        st.over_since = None

    def test_cases(self) -> list[Case]:
        """Monitoring test cases.

        1. Over the threshold, but not for long enough  -> no notify
        2. Over the threshold past the sustain window   -> notify OVER
        3. Still over, past the repeat window           -> notify STILL_OVER
        4. Still over, inside the repeat window         -> no notify
        5. Back below the threshold while alerting      -> notify RECOVERED
        6. Below the threshold but inside the deadband  -> no notify
        7. Steady and healthy                           -> no notify

        ``now`` is an arbitrary base; state timestamps are set relative to it to express
        the sustain and repeat windows. Values are expressed relative to the configured
        threshold, so the cases stay valid under any --config.
        """
        now = 1_000_000.0
        over = self._sample(self.threshold + 1)
        clear = self._sample(self.threshold - self.deadband - 1)
        inside_deadband = self._sample(self.threshold - 1)
        return [
            Case(
                label="too brief to alert",
                obs=over,
                pre=ThingState(over_since=now - self.sustain + 1),
                now=now,
                expect=[],
            ),
            Case(
                label="over fires",
                obs=over,
                pre=ThingState(over_since=now - self.sustain),
                now=now,
                expect=[self._title(Event.OVER)],
            ),
            Case(
                label="still over",
                obs=over,
                pre=ThingState(
                    alerting=True,
                    over_since=now - self.sustain - self.repeat_every,
                    last_notify=now - self.repeat_every,
                ),
                now=now,
                expect=[self._title(Event.STILL_OVER)],
            ),
            Case(
                label="inside the repeat window",
                obs=over,
                pre=ThingState(
                    alerting=True,
                    over_since=now - self.sustain,
                    last_notify=now - 1,
                ),
                now=now,
                expect=[],
            ),
            Case(
                label="recovers",
                obs=clear,
                pre=ThingState(
                    alerting=True, over_since=now - self.sustain, last_notify=now - 1
                ),
                now=now,
                expect=[self._title(Event.RECOVERED)],
            ),
            Case(
                label="inside the deadband",
                obs=inside_deadband,
                pre=ThingState(
                    alerting=True, over_since=now - self.sustain, last_notify=now - 1
                ),
                now=now,
                expect=[],
            ),
            Case(label="steady and healthy", obs=clear, now=now, expect=[]),
        ]

    def render_observe(self, obs: Any, state: Any) -> str:
        """Report what the probe sees and the stored state, changing nothing."""
        thing_obs: ThingSample = obs
        watched = "all" if not self.things else ", ".join(self.things)
        return (
            f"observation:\n{thing_obs}\n\n"
            f"threshold: {self.threshold:.1f} (deadband {self.deadband:.1f})\n"
            f"sustain: {human_duration(self.sustain)}, "
            f"repeat every {human_duration(self.repeat_every)}\n"
            f"watching: {watched}\n\n"
            f"state:\n{state}"
        )

    def _sample(self, value: float, name: str = "thing0") -> ThingSample:
        """Build a one-reading sample for the self-tests."""
        return ThingSample(
            readings=(ThingReading(name=name, value=value, threshold=self.threshold),)
        )

    def _title(self, event: Event) -> str:
        """Return the notification title for an event, for the self-tests."""
        return self._compose(event, None, 0.0).title

    def _compose(
        self, event: Event, reading: ThingReading | None, elapsed: float
    ) -> Notification:
        """Build the notification for an event, from the reading that triggered it."""
        what = "a thing" if reading is None else reading.name
        value = "n/a" if reading is None else f"{reading.value:.1f}"
        held = human_duration(elapsed)
        match event:
            case Event.OVER:
                return Notification(
                    title="Thing over threshold",
                    message=f"{what} has been at {value} for {held}.",
                    priority="high",
                    tags="warning",
                )
            case Event.STILL_OVER:
                return Notification(
                    title="Thing still over threshold",
                    message=f"{what} is still at {value}, {held} after it went over.",
                    priority="high",
                    tags="warning",
                )
            case Event.RECOVERED:
                return Notification(
                    title="Thing back to normal",
                    message=f"{what} is back to {value} after {held} over its limit.",
                    priority="default",
                    tags="white_check_mark",
                )


def build(config: Mapping[str, Any]) -> ThingMonitor:
    """Construct the monitor from its registered config."""
    raw_things = config.get("things")
    if isinstance(raw_things, str):
        # A single --config things=thing0 arrives as a bare string, and a comma-
        # separated list is the natural way to write several without repeating the flag.
        things = [item.strip() for item in raw_things.split(",") if item.strip()]
    elif raw_things:
        things = [str(item) for item in raw_things]
    else:
        things = None
    return ThingMonitor(
        threshold=float(config.get("threshold", DEFAULT_THRESHOLD)),
        sustain=int(config.get("sustain", DEFAULT_SUSTAIN)),
        repeat_every=int(config.get("repeat_every", DEFAULT_REPEAT_EVERY)),
        deadband=float(config.get("deadband", DEFAULT_DEADBAND)),
        things=things,
    )
