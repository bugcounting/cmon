"""Tests for loading a monitor spec file."""

from pathlib import Path
from typing import Any

import pytest

from cmon.spec import Monitor, NoState, SpecError, load_spec

FIXTURES = Path(__file__).resolve().parent / "fixtures"

_MONITOR_BODY = """
from dataclasses import dataclass
from cmon.notify import Notification
from cmon.spec import Context, Monitor

@dataclass
class S:
    n: int = 0

class M(Monitor):
    State = S
    def observe(self): return None
    def step(self, ctx): pass
    def test_cases(self): return []
"""


def _write(path: Path, body: str) -> Path:
    path.write_text(body)
    return path


def test_loads_module_level_monitor() -> None:
    monitor = load_spec(FIXTURES / "counter.py", "counter")
    assert isinstance(monitor, Monitor)


def test_loads_package_spec_with_relative_import() -> None:
    # A directory whose monitor.py reaches its helper via ``from .observe import probe``
    # loads as a package, so the relative import resolves.
    monitor = load_spec(FIXTURES / "pkg_counter", "pkg_counter")
    assert isinstance(monitor, Monitor)
    assert monitor.observe() == 1  # value produced through the sibling module


def test_package_without_entry_module_is_rejected(tmp_path: Path) -> None:
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "observe.py").write_text("x = 1\n")  # present, but no monitor.py entry
    with pytest.raises(SpecError, match="no monitor.py"):
        load_spec(pkg, "pkg")


_BUILD_TAGS_CONFIG = """
def build(config):
    m = M()
    m.cfg = config
    return m
"""

_BUILD_AND_MONITOR = """
MONITOR = M()

def build(config):
    m = M()
    m.via = "build"
    return m
"""


def test_build_factory_receives_config(tmp_path: Path) -> None:
    spec = _write(tmp_path / "built.py", _MONITOR_BODY + _BUILD_TAGS_CONFIG)
    threshold = 42
    monitor: Any = load_spec(spec, "built", {"threshold": threshold})
    assert monitor.cfg == {"threshold": threshold}


def test_build_is_preferred_over_module_monitor(tmp_path: Path) -> None:
    spec = _write(tmp_path / "both.py", _MONITOR_BODY + _BUILD_AND_MONITOR)
    monitor: Any = load_spec(spec, "both", {})
    assert monitor.via == "build"


def test_missing_monitor_and_build_is_rejected(tmp_path: Path) -> None:
    spec = _write(tmp_path / "empty.py", _MONITOR_BODY)  # defines M but exports neither
    with pytest.raises(SpecError, match="neither MONITOR nor build"):
        load_spec(spec, "empty")


def test_non_monitor_object_is_rejected(tmp_path: Path) -> None:
    spec = _write(tmp_path / "wrong.py", "MONITOR = 42\n")
    with pytest.raises(SpecError, match="did not produce a Monitor"):
        load_spec(spec, "wrong")


def test_import_error_is_wrapped(tmp_path: Path) -> None:
    spec = _write(tmp_path / "bad.py", "raise ValueError('nope')\n")
    with pytest.raises(SpecError, match="error importing"):
        load_spec(spec, "bad")


def test_missing_file_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(SpecError):
        load_spec(tmp_path / "nope.py", "nope")


_MINIMAL_BODY = """
from cmon.spec import Monitor

class M(Monitor):
    def observe(self): return None
    def step(self, ctx): pass

MONITOR = M()
"""


def test_minimal_monitor_uses_contract_defaults(tmp_path: Path) -> None:
    # A spec that implements only observe and step relies on the base defaults for
    # State and test_cases.
    spec = _write(tmp_path / "minimal.py", _MINIMAL_BODY)
    monitor = load_spec(spec, "minimal")
    assert monitor.State is NoState
    assert monitor.test_cases() == []
