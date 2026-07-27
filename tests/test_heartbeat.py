"""Tests for the heartbeat monitor's schedule and its delivery bookkeeping.

These pin the two things the spec exists to get right: the calendar slot arithmetic
(including across a DST change), and the rule that a heartbeat stays owed until a
send is actually delivered.
"""

import time
from collections.abc import Iterator
from datetime import datetime

import heartbeat
import pytest

from cmon import runner
from cmon.duration import human_duration
from cmon.notify import LogNotifier
from cmon.spec import Context

TZ = "Europe/Zurich"  # a zone with DST, so the DST cases are meaningful
AT = "mon 09:00"
NOW = "2026-07-23 14:30"  # a Thursday, between two Monday slots
UPTIME = 3 * 86400.0


@pytest.fixture(autouse=True)
def local_timezone(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Pin the process timezone so the calendar assertions are deterministic."""
    monkeypatch.setenv("TZ", TZ)
    time.tzset()
    yield
    monkeypatch.undo()  # restore TZ, then re-read it so later tests are unaffected
    time.tzset()


@pytest.fixture
def monitor() -> heartbeat.HeartbeatMonitor:
    """Build a monitor on the default weekly schedule."""
    return heartbeat.HeartbeatMonitor(at=AT)


def stamp(text: str) -> float:
    """Read a local wall-clock time, "2026-07-20 09:00", as a Unix timestamp."""
    return datetime.strptime(text, "%Y-%m-%d %H:%M").astimezone().timestamp()


@pytest.fixture
def frozen_now(monkeypatch: pytest.MonkeyPatch) -> float:
    """Pin the clock that render_observe and ``HeartbeatState.__str__`` read directly.

    Those two take no ``now``: their signatures come from the spec interface, so unlike
    ``step`` they call ``time.time()`` themselves. Without this, whether a stored state
    reads as owed depends on the day the suite happens to run.
    """
    now = stamp(NOW)
    monkeypatch.setattr(heartbeat.time, "time", lambda: now)
    return now


def step(
    monitor: heartbeat.HeartbeatMonitor,
    st: heartbeat.HeartbeatState,
    now: float,
    notifier: LogNotifier,
) -> None:
    """Drive one poll of the monitor at a chosen time."""
    ctx = Context(
        now=now,
        obs=UPTIME,
        state=st,
        notify=notifier.send,
        log=lambda _msg: None,
        config={},
    )
    monitor.step(ctx)


def titles(notifier: LogNotifier) -> list[str]:
    """Return the titles of everything the notifier was handed, in order."""
    return [note.title for note in notifier.notifications]


@pytest.mark.parametrize(
    ("text", "days", "hour", "minute"),
    [
        ("mon 09:00", {0}, 9, 0),
        ("09:00", set(heartbeat._ALL_DAYS), 9, 0),
        ("mon,thu 18:30", {0, 3}, 18, 30),
        ("  MON,Thu   7:05 ", {0, 3}, 7, 5),
    ],
    ids=["weekly", "daily", "twice weekly", "case and spacing"],
)
def test_parse_at_accepts_schedule(
    text: str, days: set[int], hour: int, minute: int
) -> None:
    """Each accepted schedule form parses to its weekdays and time of day."""
    assert heartbeat._parse_at(text) == (frozenset(days), hour, minute)


@pytest.mark.parametrize(
    "text",
    ["", "25:00", "09:60", "funday 09:00", "mon 09", "mon,09:00", "mon 09:00 extra"],
    ids=["empty", "hour", "minute", "weekday", "no minutes", "no space", "trailing"],
)
def test_parse_at_rejects_garbage(text: str) -> None:
    """A mistyped schedule raises, so cmon add rejects it at registration."""
    with pytest.raises(ValueError):
        heartbeat._parse_at(text)


def test_previous_slot_is_the_most_recent_scheduled_instant(
    monitor: heartbeat.HeartbeatMonitor,
) -> None:
    """Mid-week, the previous slot is the Monday just gone."""
    assert monitor._previous_slot(stamp("2026-07-23 14:30")) == stamp(
        "2026-07-20 09:00"
    )


def test_slot_boundaries_are_inclusive_then_exclusive(
    monitor: heartbeat.HeartbeatMonitor,
) -> None:
    """On a slot exactly, that instant is the previous one; the next is a week out."""
    on_slot = stamp("2026-07-20 09:00")
    assert monitor._previous_slot(on_slot) == on_slot
    assert monitor._next_slot(on_slot) == stamp("2026-07-27 09:00")


def test_daily_schedule_walks_one_day() -> None:
    """With no weekday, every day carries a slot."""
    daily = heartbeat.HeartbeatMonitor(at="09:00")
    assert daily._previous_slot(stamp("2026-07-23 14:30")) == stamp("2026-07-23 09:00")
    assert daily._next_slot(stamp("2026-07-23 14:30")) == stamp("2026-07-24 09:00")


def test_slot_keeps_its_wall_clock_time_across_dst(
    monitor: heartbeat.HeartbeatMonitor,
) -> None:
    """The heartbeat holds 09:00 local across the DST change, so the gap is not 7d."""
    # Europe/Zurich moves to summer time on Sunday 29 March 2026.
    before = stamp("2026-03-23 09:00")
    after = monitor._next_slot(before)
    assert after == stamp("2026-03-30 09:00")
    assert after - before == 7 * 86400 - 3600  # an hour short of a nominal week
    assert datetime.fromtimestamp(after).strftime("%H:%M") == "09:00"


def test_first_poll_sends_immediately(monitor: heartbeat.HeartbeatMonitor) -> None:
    """A freshly registered monitor confirms the channel at once, not next Monday."""
    st = heartbeat.HeartbeatState()
    notifier = LogNotifier()
    step(monitor, st, now=stamp("2026-07-23 14:30"), notifier=notifier)
    assert titles(notifier) == ["Heartbeat monitor installed"]
    assert st.last_sent == stamp("2026-07-23 14:30")
    assert st.due_since is None
    assert st.failures == 0


def test_one_heartbeat_per_slot(monitor: heartbeat.HeartbeatMonitor) -> None:
    """Repeated polls in one slot send one heartbeat; the next slot sends again."""
    st = heartbeat.HeartbeatState(last_sent=stamp("2026-07-20 09:04"))
    notifier = LogNotifier()
    for hour in range(10, 20):
        step(monitor, st, now=stamp(f"2026-07-23 {hour}:00"), notifier=notifier)
    assert notifier.notifications == []

    step(monitor, st, now=stamp("2026-07-27 09:30"), notifier=notifier)
    assert titles(notifier) == ["Heartbeat"]


def test_downtime_sends_one_heartbeat_not_a_backlog(
    monitor: heartbeat.HeartbeatMonitor,
) -> None:
    """A host off for a month owes one heartbeat back, not one per missed slot."""
    st = heartbeat.HeartbeatState(last_sent=stamp("2026-06-22 09:00"))
    notifier = LogNotifier()
    step(monitor, st, now=stamp("2026-07-23 14:30"), notifier=notifier)
    assert titles(notifier) == ["Heartbeat"]

    step(monitor, st, now=stamp("2026-07-23 15:30"), notifier=notifier)
    assert titles(notifier) == ["Heartbeat"]  # nothing further this slot


def test_failed_send_is_retried_and_reported(
    monitor: heartbeat.HeartbeatMonitor,
) -> None:
    """A heartbeat stays owed until delivered, then says how late it was and why."""
    slot = stamp("2026-07-20 09:00")
    st = heartbeat.HeartbeatState(last_sent=stamp("2026-07-13 09:00"))
    failing = LogNotifier(sent=False)
    step(monitor, st, now=slot + 60, notifier=failing)
    assert titles(failing) == ["Heartbeat"]
    assert st.last_sent == stamp("2026-07-13 09:00")  # unchanged: nothing was delivered
    assert st.due_since == slot
    assert st.failures == 1

    step(monitor, st, now=slot + 3660, notifier=failing)
    assert st.failures == 2

    working = LogNotifier()
    delivered = slot + 3 * 3600
    step(monitor, st, now=delivered, notifier=working)
    assert titles(working) == ["Heartbeat (delayed)"]
    assert st.last_sent == delivered
    assert st.due_since is None
    assert st.failures == 0
    message = working.notifications[0].message
    assert "late by 3h" in message
    assert "2 failed attempts" in message


def test_delay_is_measured_from_the_slot_the_heartbeat_was_owed() -> None:
    """A heartbeat failing since Monday still says Monday once Tuesday's slot passes."""
    monday = stamp("2026-07-20 09:00")
    daily = heartbeat.HeartbeatMonitor(at="09:00")
    st = heartbeat.HeartbeatState(
        last_sent=monday - 86400, due_since=monday, failures=5
    )
    notifier = LogNotifier()
    step(daily, st, now=stamp("2026-07-21 10:00"), notifier=notifier)
    assert titles(notifier) == ["Heartbeat (delayed)"]
    assert heartbeat._stamp(monday) in notifier.notifications[0].message
    assert "late by 1d 1h" in notifier.notifications[0].message


def test_late_arrival_without_a_failed_send_is_still_reported(
    monitor: heartbeat.HeartbeatMonitor,
) -> None:
    """A host switched on days later sends a plain heartbeat that admits its delay."""
    st = heartbeat.HeartbeatState(last_sent=stamp("2026-07-13 09:00"))
    notifier = LogNotifier()
    step(monitor, st, now=stamp("2026-07-22 09:00"), notifier=notifier)
    assert titles(notifier) == ["Heartbeat"]
    assert "late by 2d" in notifier.notifications[0].message


def test_message_reports_uptime_and_the_next_slot(
    monitor: heartbeat.HeartbeatMonitor,
) -> None:
    """The delivered heartbeat carries the facts that make it worth reading."""
    st = heartbeat.HeartbeatState()
    notifier = LogNotifier()
    step(monitor, st, now=stamp("2026-07-23 14:30"), notifier=notifier)
    message = notifier.notifications[0].message
    assert "Host up 3d" in message
    assert heartbeat._stamp(stamp("2026-07-27 09:00")) in message


def test_missing_proc_uptime_leaves_the_line_out(
    monitor: heartbeat.HeartbeatMonitor,
) -> None:
    """Where uptime is unavailable the heartbeat still goes out, without that line."""
    st = heartbeat.HeartbeatState()
    notifier = LogNotifier()
    ctx = Context(
        now=stamp("2026-07-23 14:30"),
        obs=None,
        state=st,
        notify=notifier.send,
        log=lambda _msg: None,
        config={},
    )
    monitor.step(ctx)
    assert titles(notifier) == ["Heartbeat monitor installed"]
    assert "Host up" not in notifier.notifications[0].message


def test_observe_reads_uptime_or_reports_nothing(
    monitor: heartbeat.HeartbeatMonitor,
) -> None:
    """The probe returns a positive uptime on Linux and None where /proc is absent."""
    observed = monitor.observe()
    if heartbeat._UPTIME_PATH.exists():
        assert observed is not None and observed > 0
    else:
        assert observed is None


def test_priority_is_configurable() -> None:
    """The registered priority reaches the notification, so a ping can be quiet."""
    quiet = heartbeat.build({"at": AT, "priority": "low"})
    st = heartbeat.HeartbeatState()
    notifier = LogNotifier()
    step(quiet, st, now=stamp("2026-07-23 14:30"), notifier=notifier)
    assert notifier.notifications[0].priority == "low"


def test_build_defaults_to_the_weekly_schedule() -> None:
    """A monitor added with no config polls on the documented default schedule."""
    built = heartbeat.build({})
    assert (built.at, built.priority) == (
        heartbeat.DEFAULT_AT,
        heartbeat.DEFAULT_PRIORITY,
    )


def test_declared_cases_match_step(monitor: heartbeat.HeartbeatMonitor) -> None:
    """Every declared case matches what step() fires, and they cover each event."""
    for case in monitor.test_cases():
        produced = [note.title for note in runner.run_case(monitor, case, {})]
        assert produced == case.expect, case.label
    fired = {title for case in monitor.test_cases() for title in case.expect}
    assert fired == {"Heartbeat monitor installed", "Heartbeat", "Heartbeat (delayed)"}


def test_state_str_reports_the_last_send_and_nothing_pending() -> None:
    """A state with no heartbeat owed says when the last one went out, and "none"."""
    sent_at = stamp("2026-07-20 09:00")
    sent_line, pending_line = str(
        heartbeat.HeartbeatState(last_sent=sent_at)
    ).splitlines()
    assert sent_line.startswith(f"last sent: {heartbeat._stamp(sent_at)} (")
    assert sent_line.endswith("ago)")
    assert pending_line == "pending:   none"


def test_state_str_reports_a_pending_heartbeat_and_its_failures() -> None:
    """A state with a heartbeat owed says since when, and how many sends failed."""
    due = stamp("2026-07-20 09:00")
    rendered = str(heartbeat.HeartbeatState(due_since=due, failures=2))
    assert rendered.splitlines()[0] == "last sent: never"
    assert f"due {heartbeat._stamp(due)}" in rendered
    assert "late), 2 failed attempts" in rendered


def test_render_observe_adds_the_schedule_and_the_probe_to_the_state(
    monitor: heartbeat.HeartbeatMonitor, frozen_now: float
) -> None:
    """The dry run is the state's own report plus the schedule and the uptime."""
    st = heartbeat.HeartbeatState(last_sent=monitor._previous_slot(frozen_now))
    rendered = monitor.render_observe(UPTIME, st)
    assert "pending:   none" in rendered  # the state's own report, verbatim
    assert f"schedule:  {AT}" in rendered
    assert f"next slot: {heartbeat._stamp(monitor._next_slot(frozen_now))}" in rendered
    assert "due now:   no" in rendered  # this slot's heartbeat has already gone out
    assert f"uptime:    {human_duration(UPTIME)}" in rendered
