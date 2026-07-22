"""Tests for the load monitor's sustained-saturation state machine and probe parsers.

These pin the advanced reference monitor: it alerts only after the per-core load has
stayed over the threshold for the sustain window, repeats on the repeat interval,
notifies once on recovery, and advances its bookkeeping only on a delivered send. The
pure probe parsers are checked directly, without a real ``/proc``.
"""

import load.monitor as load
import pytest
from load.observe import LoadSample, cpu_count, parse_cpu_psi, parse_loadavg

from cmon import runner
from cmon.notify import LogNotifier
from cmon.spec import Context

THRESHOLD = 2.0
SUSTAIN = 100
REPEAT_EVERY = 200
NCPU = 4

# A fixed moment for "the load first went high", so the time math reads clearly.
T0 = 1000.0


def sample_at(per_core: float) -> LoadSample:
    """Build a sample whose per-core load is ``per_core`` over ``NCPU`` cores."""
    return LoadSample(
        load1=per_core * NCPU,
        load5=per_core * NCPU,
        load15=per_core * NCPU,
        ncpu=NCPU,
        psi_some10=None,
    )


OVER = sample_at(THRESHOLD + 0.5)  # a sample above the threshold
UNDER = sample_at(THRESHOLD - 0.5)  # a sample below it


@pytest.fixture
def monitor() -> load.LoadMonitor:
    return load.LoadMonitor(
        threshold=THRESHOLD, sustain=SUSTAIN, repeat_every=REPEAT_EVERY
    )


def step(
    monitor: load.LoadMonitor,
    st: load.LoadState,
    now: float,
    obs: LoadSample,
    notifier: LogNotifier,
) -> None:
    """Drive one poll of the monitor with an explicit clock and observation."""
    ctx = Context(
        now=now,
        obs=obs,
        state=st,
        notify=notifier.send,
        log=lambda _msg: None,
        config={},
    )
    monitor.step(ctx)


def titles(notifier: LogNotifier) -> list[str]:
    return [note.title for note in notifier.notifications]


def test_no_alert_before_sustain_window(monitor: load.LoadMonitor) -> None:
    st = load.LoadState()
    notifier = LogNotifier()
    step(monitor, st, now=T0, obs=OVER, notifier=notifier)
    assert st.high_since == T0  # the clock started
    assert notifier.notifications == []  # but nothing fired yet


def test_alert_when_load_holds_past_sustain(monitor: load.LoadMonitor) -> None:
    st = load.LoadState(high_since=T0)
    notifier = LogNotifier()
    step(monitor, st, now=T0 + SUSTAIN, obs=OVER, notifier=notifier)
    assert titles(notifier) == ["CPU load high"]
    assert st.notify_count == 1
    assert st.last_notify == T0 + SUSTAIN


def test_failed_send_does_not_advance_bookkeeping(monitor: load.LoadMonitor) -> None:
    st = load.LoadState(high_since=T0)
    failing = LogNotifier(sent=False)
    step(monitor, st, now=T0 + SUSTAIN, obs=OVER, notifier=failing)
    # The send was attempted but not delivered, so the state must not record it.
    assert titles(failing) == ["CPU load high"]
    assert st.notify_count == 0
    assert st.last_notify is None

    # The next poll with a working notifier delivers the alert and advances the count.
    working = LogNotifier()
    step(monitor, st, now=T0 + SUSTAIN + 5, obs=OVER, notifier=working)
    assert titles(working) == ["CPU load high"]
    assert st.notify_count == 1


def test_repeat_alert_only_after_repeat_interval(monitor: load.LoadMonitor) -> None:
    st = load.LoadState(high_since=T0, notify_count=1, last_notify=T0)
    notifier = LogNotifier()

    step(monitor, st, now=T0 + REPEAT_EVERY - 1, obs=OVER, notifier=notifier)
    assert notifier.notifications == []  # too soon to repeat
    assert st.notify_count == 1

    step(monitor, st, now=T0 + REPEAT_EVERY, obs=OVER, notifier=notifier)
    assert titles(notifier) == ["CPU load still high"]
    assert st.notify_count == 2
    assert st.last_notify == T0 + REPEAT_EVERY


def test_recovery_notifies_once_and_clears(monitor: load.LoadMonitor) -> None:
    st = load.LoadState(high_since=T0, notify_count=1, last_notify=T0)
    notifier = LogNotifier()
    step(monitor, st, now=T0 + SUSTAIN, obs=UNDER, notifier=notifier)
    assert titles(notifier) == ["CPU load back to normal"]
    assert st.high_since is None
    assert st.notify_count == 0
    assert st.last_notify is None

    # Staying below the threshold sends nothing further.
    step(monitor, st, now=T0 + SUSTAIN + 1, obs=UNDER, notifier=notifier)
    assert titles(notifier) == ["CPU load back to normal"]


def test_brief_spike_never_alerts(monitor: load.LoadMonitor) -> None:
    # High for less than the sustain window, then back down: no alert, clock cleared.
    st = load.LoadState()
    notifier = LogNotifier()
    step(monitor, st, now=T0, obs=OVER, notifier=notifier)  # crosses, clock starts
    step(monitor, st, now=T0 + 5, obs=UNDER, notifier=notifier)  # drops before sustain
    assert notifier.notifications == []
    assert st.high_since is None


def test_declared_cases_match_step(monitor: load.LoadMonitor) -> None:
    # Every declared test case's expectation matches what step() actually fires, and the
    # cases cover all three events.
    for case in monitor.test_cases():
        produced = [note.title for note in runner.run_case(monitor, case, {})]
        assert produced == case.expect, case.label
    fired = {title for case in monitor.test_cases() for title in case.expect}
    assert fired == {
        "CPU load high",
        "CPU load still high",
        "CPU load back to normal",
    }


def test_parse_loadavg_reads_the_three_averages() -> None:
    assert parse_loadavg("0.52 0.58 0.59 1/523 12345\n") == (0.52, 0.58, 0.59)


def test_cpu_count_is_at_least_one() -> None:
    assert cpu_count() >= 1


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        pytest.param(
            "some avg10=1.50 avg60=0.12 avg300=0.34 total=1234567\n"
            "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n",
            1.50,
            id="present",
        ),
        pytest.param("", None, id="empty"),
        pytest.param(
            "full avg10=0.00 avg60=0.00 avg300=0.00 total=0\n", None, id="no-some"
        ),
    ],
)
def test_parse_cpu_psi(text: str, expected: float | None) -> None:
    assert parse_cpu_psi(text) == expected
