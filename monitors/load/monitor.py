"""cmon monitor: alert when CPU load stays oversubscribed, and on recovery.

This is the advanced reference monitor and the example of a multi-file spec. The probe
lives beside this file in ``observe.py``; this module owns the state machine that folds
each observation into notifications.

It builds on the disk monitor's once-per-crossing pattern with a **sustained window**: a
short spike is expected and must not page anyone, so the monitor alerts only after the
per-core load has stayed at or above the threshold for ``sustain`` seconds, then repeats
every ``repeat_every`` while it stays high, and notifies once on recovery. That timing
is what makes it worth more than a bare threshold, and why it keeps timestamps in state.

Register it with, e.g.::

    cmon add monitors/load/ --config threshold=2 --config sustain=600

Config keys (all optional): ``threshold`` (per-core load), ``sustain`` and
``repeat_every`` (both in seconds).
"""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Final

from cmon.duration import human_duration
from cmon.notify import Notification
from cmon.spec import Case, Context, Monitor

from .observe import LoadSample, sample

DEFAULT_THRESHOLD: Final[float] = 2.0
DEFAULT_SUSTAIN: Final[int] = 15 * 60
DEFAULT_REPEAT_EVERY: Final[int] = 6 * 3600


class Event(StrEnum):
    """A notification worth sending."""

    SATURATED = "saturated"  # load stayed high past the sustain window
    STILL_SATURATED = "still_saturated"  # a reminder while it remains high
    RECOVERED = "recovered"  # load dropped back below the threshold


@dataclass
class LoadState:
    """What the monitor remembers between polls.

    ``high_since`` is the outage clock: the time the per-core load first crossed the
    threshold, or None while it sits below. ``notify_count`` drives the state machine: 0
    means no alert is outstanding, so the first crossing past ``sustain`` fires
    SATURATED, and any positive value means recovery still owes a RECOVERED.
    """

    high_since: float | None = None
    notify_count: int = 0
    last_notify: float | None = None


class LoadMonitor(Monitor):
    """Alert when per-core load holds above a threshold, then clear on recovery."""

    interval = "2m"
    State = LoadState

    def __init__(
        self,
        *,
        threshold: float = DEFAULT_THRESHOLD,
        sustain: int = DEFAULT_SUSTAIN,
        repeat_every: int = DEFAULT_REPEAT_EVERY,
    ) -> None:
        """Configure the per-core load threshold and the timing thresholds (seconds)."""
        self.threshold = threshold
        self.sustain = sustain
        self.repeat_every = repeat_every

    def observe(self) -> LoadSample:
        """Return the current per-core load sample."""
        return sample()

    def step(self, ctx: Context) -> None:
        """Advance the state machine by one poll, notifying where warranted.

        Bookkeeping only moves when ``ctx.notify`` reports a delivered send, so a failed
        notification is retried next poll instead of being silently dropped.
        """
        st: LoadState = ctx.state
        obs: LoadSample = ctx.obs
        now = ctx.now

        if obs.per_core >= self.threshold:
            if st.high_since is None:
                st.high_since = now
            elapsed = now - st.high_since
            if st.notify_count == 0:
                if elapsed >= self.sustain and ctx.notify(
                    self._compose(Event.SATURATED, obs, elapsed)
                ):
                    st.notify_count = 1
                    st.last_notify = now
            elif now - (st.last_notify or 0) >= self.repeat_every and ctx.notify(
                self._compose(Event.STILL_SATURATED, obs, elapsed)
            ):
                st.notify_count += 1
                st.last_notify = now
        elif st.notify_count > 0:
            elapsed = now - (st.high_since or now)
            if ctx.notify(self._compose(Event.RECOVERED, obs, elapsed)):
                st.high_since = None
                st.notify_count = 0
                st.last_notify = None
        else:
            # A spike that never sustained: clear the clock without alerting.
            st.high_since = None

    def test_cases(self) -> list[Case]:
        """Drive step() through each event and the two no-fire cases.

        ``now`` is an arbitrary base; state timestamps are set relative to it to express
        the sustain and repeat windows. Samples fix ``ncpu`` so ``per_core`` lands a set
        margin either side of the threshold.
        """
        now = 1_000_000.0
        over = self._sample(self.threshold + 0.5)
        under = self._sample(max(self.threshold - 0.5, 0.0))
        saturated = self._compose(Event.SATURATED, over, self.sustain).title
        still = self._compose(Event.STILL_SATURATED, over, self.repeat_every).title
        recovered = self._compose(Event.RECOVERED, under, 0).title
        return [
            Case(
                obs=over,
                now=now,
                pre=LoadState(high_since=now - self.sustain),
                expect=[saturated],
                label="saturates",
            ),
            Case(
                obs=over,
                now=now,
                pre=LoadState(
                    high_since=now - self.sustain - self.repeat_every,
                    notify_count=1,
                    last_notify=now - self.repeat_every,
                ),
                expect=[still],
                label="still high",
            ),
            Case(
                obs=under,
                now=now,
                pre=LoadState(
                    high_since=now - self.sustain,
                    notify_count=1,
                    last_notify=now - 50,
                ),
                expect=[recovered],
                label="recovers",
            ),
            Case(
                obs=over,
                now=now,
                pre=LoadState(),
                expect=[],
                label="just crossed",
            ),
            Case(
                obs=under,
                now=now,
                pre=LoadState(),
                expect=[],
                label="steady clear",
            ),
        ]

    def render_observe(self, obs: Any, state: Any) -> str:
        """Report what the probe sees and the stored state, changing nothing."""
        sample_obs: LoadSample = obs
        over = "over" if sample_obs.per_core >= self.threshold else "under"
        psi = (
            f"{sample_obs.psi_some10:.1f}%"
            if sample_obs.psi_some10 is not None
            else "(unavailable)"
        )
        return "\n".join(
            [
                f"load avg:  {sample_obs.load1:.2f} {sample_obs.load5:.2f} "
                f"{sample_obs.load15:.2f} (1m 5m 15m)",
                f"cpus:      {sample_obs.ncpu}",
                f"per core:  {sample_obs.per_core:.2f} "
                f"({over} {self.threshold:.2f} threshold)",
                f"cpu psi:   {psi}",
                f"state:     {state}",
            ]
        )

    def _sample(self, per_core: float) -> LoadSample:
        """Build a sample whose per-core load is ``per_core``, for the self-tests."""
        ncpu = 4
        return LoadSample(
            load1=per_core * ncpu,
            load5=per_core * ncpu,
            load15=per_core * ncpu,
            ncpu=ncpu,
            psi_some10=None,
        )

    def _compose(self, event: Event, obs: LoadSample, elapsed: float) -> Notification:
        """Build the message for an event, given the sample and how long load held."""
        held = human_duration(elapsed)
        load = f"{obs.per_core:.2f} per core ({obs.load1:.2f} over {obs.ncpu} CPUs)"
        match event:
            case Event.SATURATED:
                return Notification(
                    title="CPU load high",
                    message=f"Load has held at {load} for {held} "
                    f"(threshold {self.threshold:.2f} per core).",
                    priority="high",
                    tags="fire,warning",
                )
            case Event.STILL_SATURATED:
                return Notification(
                    title="CPU load still high",
                    message=f"Load is still {load}, now {held} in.",
                    priority="high",
                    tags="fire,warning",
                )
            case Event.RECOVERED:
                return Notification(
                    title="CPU load back to normal",
                    message=f"Load is down to {load}, "
                    f"below the {self.threshold:.2f} per-core threshold.",
                    priority="default",
                    tags="white_check_mark",
                )


def build(config: Mapping[str, Any]) -> LoadMonitor:
    """Construct the monitor from its registered config."""
    return LoadMonitor(
        threshold=float(config.get("threshold", DEFAULT_THRESHOLD)),
        sustain=int(config.get("sustain", DEFAULT_SUSTAIN)),
        repeat_every=int(config.get("repeat_every", DEFAULT_REPEAT_EVERY)),
    )
