"""A trivial monitor for tests: it counts polls and notifies on each.

Registered by the scheduler and CLI tests to exercise the machinery without touching the
real world.
"""

from dataclasses import dataclass

from cmon.notify import Notification
from cmon.spec import Case, Context, Monitor


@dataclass
class CounterState:
    count: int = 0


class CounterMonitor(Monitor):
    interval = "1m"
    State = CounterState

    def observe(self) -> int:
        return 1

    def step(self, ctx: Context) -> None:
        ctx.state.count += ctx.obs
        ctx.notify(Notification(title="tick", message=f"count={ctx.state.count}"))

    def test_cases(self) -> list[Case]:
        return [Case(obs=1, pre=CounterState(count=0), expect=["tick"])]


MONITOR = CounterMonitor()
