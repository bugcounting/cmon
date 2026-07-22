"""A monitor whose declared test case expects the wrong notification, for the CLI test
that a failing `cmon test` case exits non-zero."""

from dataclasses import dataclass

from cmon.notify import Notification
from cmon.spec import Case, Context, Monitor


@dataclass
class MismatchState:
    n: int = 0


class MismatchMonitor(Monitor):
    State = MismatchState

    def observe(self) -> int:
        return 1

    def step(self, ctx: Context) -> None:
        ctx.notify(Notification(title="real", message="fires"))

    def test_cases(self) -> list[Case]:
        return [Case(obs=1, pre=MismatchState(), expect=["wrong"])]


MONITOR = MismatchMonitor()
