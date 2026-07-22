"""A monitor whose step always raises, for testing error handling."""

from dataclasses import dataclass

from cmon.spec import Context, Monitor


@dataclass
class BoomState:
    count: int = 0


class BoomMonitor(Monitor):
    State = BoomState

    def observe(self) -> None:
        return None

    def step(self, ctx: Context) -> None:
        ctx.state.count += 1  # mutate first, to prove a raise discards the change
        raise RuntimeError("boom")


MONITOR = BoomMonitor()
