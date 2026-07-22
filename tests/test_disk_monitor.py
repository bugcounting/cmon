"""Tests for the disk monitor's threshold state machine and triggers.

These pin the simple reference monitor's behavior: it alerts once when usage crosses the
threshold, stays quiet while it remains over, notifies once on recovery, and moves its
``alerted`` flag only on a delivered send.
"""

import disk
import pytest

from cmon import runner
from cmon.notify import LogNotifier
from cmon.spec import Context

THRESHOLD = 90.0
T0 = 1000.0

OVER = THRESHOLD + 5  # a reading above the threshold
UNDER = THRESHOLD - 5  # a reading below it


@pytest.fixture
def monitor() -> disk.DiskMonitor:
    return disk.DiskMonitor(path="/data", threshold=THRESHOLD)


def step(
    monitor: disk.DiskMonitor,
    st: disk.DiskState,
    percent: float,
    notifier: LogNotifier,
) -> None:
    """Drive one poll of the monitor with an explicit observation."""
    ctx = Context(
        now=T0,
        obs=percent,
        state=st,
        notify=notifier.send,
        log=lambda _msg: None,
        config={},
    )
    monitor.step(ctx)


def titles(notifier: LogNotifier) -> list[str]:
    return [note.title for note in notifier.notifications]


def test_no_alert_below_threshold(monitor: disk.DiskMonitor) -> None:
    st = disk.DiskState()
    notifier = LogNotifier()
    step(monitor, st, percent=UNDER, notifier=notifier)
    assert notifier.notifications == []
    assert st.alerted is False


def test_alerts_once_when_usage_crosses_threshold(monitor: disk.DiskMonitor) -> None:
    st = disk.DiskState()
    notifier = LogNotifier()
    step(monitor, st, percent=OVER, notifier=notifier)
    assert titles(notifier) == ["Disk almost full"]
    assert st.alerted is True


def test_no_repeat_alert_while_still_over(monitor: disk.DiskMonitor) -> None:
    st = disk.DiskState(alerted=True)
    notifier = LogNotifier()
    step(monitor, st, percent=OVER, notifier=notifier)
    assert notifier.notifications == []
    assert st.alerted is True


def test_failed_send_does_not_set_alerted(monitor: disk.DiskMonitor) -> None:
    st = disk.DiskState()
    failing = LogNotifier(sent=False)
    step(monitor, st, percent=OVER, notifier=failing)
    # The send was attempted but not delivered, so the flag must not flip.
    assert titles(failing) == ["Disk almost full"]
    assert st.alerted is False

    # The next poll with a working notifier delivers the alert and sets the flag.
    working = LogNotifier()
    step(monitor, st, percent=OVER, notifier=working)
    assert titles(working) == ["Disk almost full"]
    assert st.alerted is True


def test_recovery_notifies_once_and_clears(monitor: disk.DiskMonitor) -> None:
    st = disk.DiskState(alerted=True)
    notifier = LogNotifier()
    step(monitor, st, percent=UNDER, notifier=notifier)
    assert titles(notifier) == ["Disk usage back to normal"]
    assert st.alerted is False

    # Staying below the threshold sends nothing further.
    step(monitor, st, percent=UNDER, notifier=notifier)
    assert titles(notifier) == ["Disk usage back to normal"]


def test_recovery_without_prior_alert_is_silent(monitor: disk.DiskMonitor) -> None:
    st = disk.DiskState()
    notifier = LogNotifier()
    step(monitor, st, percent=UNDER, notifier=notifier)
    assert notifier.notifications == []
    assert st.alerted is False


def test_declared_cases_match_step(monitor: disk.DiskMonitor) -> None:
    # Every declared test case's expectation matches what step() actually fires, and the
    # cases cover both events.
    for case in monitor.test_cases():
        produced = [note.title for note in runner.run_case(monitor, case, {})]
        assert produced == case.expect, case.label
    fired = {title for case in monitor.test_cases() for title in case.expect}
    assert fired == {"Disk almost full", "Disk usage back to normal"}
