"""The monitor plugin contract and the loader that reads a spec file.

A monitor spec is a Python file that either defines a module-level ``MONITOR`` instance
or a ``build(config)`` factory returning one. Each monitor is a state machine: an
``observe`` probe reads the world, ``step`` folds the observation into state and fires
triggers, and ``test_cases`` declares self-tests that exercise ``step``.
"""

import importlib.util
import sys
from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cmon.notify import Notification


class SpecError(Exception):
    """A spec file could not be loaded or does not implement the contract."""


@dataclass
class Context:
    """What a monitor's ``step`` is handed for one poll.

    ``state`` is a mutable instance of the monitor's own ``State`` dataclass; cmon
    persists it after ``step`` returns. ``notify`` delivers a notification through the
    configured backend and reports whether it was sent, so a monitor can advance its
    notification bookkeeping only on success. ``testing`` is true when ``cmon test`` is
    exercising ``step`` in isolation: guard any real side effect that is not ``notify``
    or ``log`` (a subprocess call, a file write) behind ``if not ctx.testing``.
    """

    now: float
    obs: Any
    state: Any
    notify: Callable[[Notification], bool]
    log: Callable[[str], None]
    config: Mapping[str, Any]
    testing: bool = False


@dataclass
class Case:
    """A monitor self-test: run ``step`` from ``pre`` on ``obs`` and assert which fire.

    The expectation is the ordered list of notification *titles* ``step`` should emit;
    an empty ``expect`` asserts that nothing fires. ``now`` sets ``ctx.now``; express
    elapsed time by setting state timestamps relative to it (e.g. ``now - 600``).
    """

    obs: Any
    expect: list[str] = field(default_factory=list)
    pre: Any = None  # a State instance; None means the monitor's default State()
    now: float = 0.0
    label: str = ""


@dataclass
class NoState:
    """The default ``State`` for a monitor that remembers nothing between polls."""


class Monitor(ABC):
    """A registered monitor: a state machine with notification triggers.

    Subclasses must implement ``observe`` and ``step``. They may set ``interval`` (a
    cadence string like "5m") and ``State`` (the dataclass describing what the monitor
    remembers between polls), and override ``test_cases``. ``State`` defaults to an
    empty dataclass and ``test_cases`` to none, so a stateless monitor that needs no
    self-tests can omit both.
    """

    interval: str = "5m"
    State: type = NoState

    @abstractmethod
    def observe(self) -> Any:
        """Read the world and return an observation. Must not change stored state.

        Called on its own by ``cmon observe`` for a dry run, so keep all side effects in
        ``step``.
        """

    @abstractmethod
    def step(self, ctx: Context) -> None:
        """Advance ``ctx.state`` by one poll, calling ``ctx.notify`` where warranted."""

    def test_cases(self) -> list[Case]:
        """Return self-tests that ``cmon test`` runs against ``step``.

        Each :class:`Case` runs ``step`` from a chosen prior state on a chosen
        observation and asserts which notifications fire. Defaults to none; override to
        describe the events the monitor should and should not emit.
        """
        return []

    def render_observe(self, obs: Any, state: Any) -> str:
        """Return a human-readable dry-run report. Override for a richer view."""
        return f"observation: {obs}\nstate:       {state}"


def load_spec(
    path: Path, name: str, config: Mapping[str, Any] | None = None
) -> Monitor:
    """Import a spec file and return its Monitor.

    Prefers a ``build(config)`` factory when present, else a module-level ``MONITOR``.
    Raises SpecError if the file cannot be imported or yields no valid Monitor.

    ``path`` may be a single ``.py`` file or a monitor *package*: a directory whose
    ``monitor.py`` is the entry module. A package is loaded with ``__path__`` set to its
    directory, so the entry module and its helpers can import each other relatively
    (``from .observe import ...``), namespaced under ``cmon._specs.<name>``.
    """
    module_name = f"cmon._specs.{name}"
    if path.is_dir():
        entry = path / "monitor.py"
        if not entry.is_file():
            raise SpecError(f"package spec {path} has no monitor.py")
        spec = importlib.util.spec_from_file_location(
            module_name, entry, submodule_search_locations=[str(path)]
        )
    else:
        spec = importlib.util.spec_from_file_location(module_name, path)
    if spec is None or spec.loader is None:
        raise SpecError(f"cannot load spec from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:  # noqa: BLE001 - report any spec import failure uniformly
        raise SpecError(f"error importing {path}: {exc}") from exc

    builder = getattr(module, "build", None)
    if callable(builder):
        monitor = builder(dict(config or {}))
    elif hasattr(module, "MONITOR"):
        monitor = module.MONITOR
    else:
        raise SpecError(f"{path} defines neither MONITOR nor build()")

    if not isinstance(monitor, Monitor):
        raise SpecError(f"{path} did not produce a Monitor instance")
    return monitor
