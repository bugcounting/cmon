"""A trivial package monitor for tests: the flat counter.py split across two modules.

The observation comes from a sibling module reached by a relative import, so loading
this fixture proves a monitor package's entry module can pull in its helpers.
"""

from dataclasses import dataclass

from cmon.notify import Notification
from cmon.spec import Case, Context, Monitor

from .observe import probe


@dataclass
class CounterState:
    count: int = 0


class CounterMonitor(Monitor):
    interval = "1m"
    State = CounterState

    def observe(self) -> int:
        return probe()

    def step(self, ctx: Context) -> None:
        ctx.state.count += ctx.obs
        ctx.notify(Notification(title="tick", message=f"count={ctx.state.count}"))

    def test_cases(self) -> list[Case]:
        return [Case(obs=1, pre=CounterState(count=0), expect=["tick"])]


MONITOR = CounterMonitor()
