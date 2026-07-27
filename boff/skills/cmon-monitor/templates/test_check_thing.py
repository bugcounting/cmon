#!/usr/bin/env python3
# ruff: noqa: D101, D102, D103, D107  # a test script: method names document the cases
"""Minimal sanity checks for the thing probe, using only the standard library.

TEMPLATE. Rename ``thing`` throughout and replace these cases with the real ones. A
small smoke test, not exhaustive coverage: the parser rejects garbage, the probe
tolerates a half-exposed source, the rendering reads back, and the CLI exit code tracks
the threshold. Run it directly::

    python3 test_check_thing.py     # or: python3 -m unittest test_check_thing -v

It needs nothing beyond ``unittest``: the probe (``check_thing.py``) has no third-party
dependency, so the suite runs anywhere without installing ``cmon``. The monitor state
machine in ``monitor.py`` is cmon-bound and is exercised by cmon's own ``cmon test``.
"""

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

# Make the probe importable when this file is run directly: put the folder holding it on
# the path, so the import works whatever the package folder happens to be called.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import check_thing  # noqa: E402
from check_thing import (  # noqa: E402
    ThingReading,
    ThingSample,
    parse_value,
    read_things,
    select,
)

THRESHOLD = 100.0


def reading(value: float, name: str = "thing0") -> ThingReading:
    """Build one reading, judged against the shared threshold."""
    return ThingReading(name=name, value=value, threshold=THRESHOLD)


def write_thing(root: Path, name: str, value: str | None) -> None:
    """Create one thing under a fake source tree; no value file when value is None."""
    folder = root / name
    folder.mkdir()
    if value is not None:
        (folder / "value").write_text(value, encoding="utf-8")


class ParseValueTests(unittest.TestCase):
    CASES = [
        # label, raw text, expected value
        ("integer", "42", 42.0),
        ("decimal", "42.5", 42.5),
        ("surrounding whitespace", "  42\n", 42.0),
    ]

    def test_parses_a_raw_reading(self):
        for label, raw, expected in self.CASES:
            with self.subTest(label):
                self.assertEqual(parse_value(raw), expected)

    def test_rejects_unparsable_text(self):
        for label, raw in [("empty", ""), ("not a number", "n/a")]:
            with self.subTest(label), self.assertRaises(ValueError):
                parse_value(raw)


class ProbeTests(unittest.TestCase):
    def test_reads_every_thing_that_answers(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_thing(root, "thing0", "10")
            write_thing(root, "thing1", "20")
            readings = read_things(root)
        self.assertEqual([r.name for r in readings], ["thing0", "thing1"])
        self.assertEqual([r.value for r in readings], [10.0, 20.0])

    def test_skips_a_thing_that_exposes_no_value(self):
        # A source that documents an attribute does not always expose it, so a partial
        # tree must yield the readable things rather than fail the whole poll.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_thing(root, "thing0", "10")
            write_thing(root, "thing1", None)
            write_thing(root, "thing2", "garbage")
            readings = read_things(root)
        self.assertEqual([r.name for r in readings], ["thing0"])

    def test_reports_nothing_when_the_source_is_absent(self):
        readings = read_things(Path("/nonexistent/thing/root"))
        self.assertEqual(readings, [])


class SelectTests(unittest.TestCase):
    READINGS = [reading(1.0, "thing0"), reading(2.0, "thing1")]

    def test_keeps_everything_when_no_name_is_given(self):
        self.assertEqual(select(self.READINGS, None), self.READINGS)

    def test_keeps_only_the_named_things(self):
        self.assertEqual(select(self.READINGS, ["thing1"]), [self.READINGS[1]])

    def test_ignores_a_name_that_no_longer_exists(self):
        # A thing can disappear across a reboot; a stale name must not hide the rest.
        self.assertEqual(select(self.READINGS, ["gone"]), [])


class RenderTests(unittest.TestCase):
    def test_marks_a_reading_at_the_threshold_as_over(self):
        self.assertIn("OVER", str(reading(THRESHOLD)))
        self.assertIn("ok", str(reading(THRESHOLD - 1)))

    def test_summary_names_the_worst_thing(self):
        obs = ThingSample(readings=(reading(10.0, "cool"), reading(90.0, "hot")))
        self.assertIn("hot", obs.summary())

    def test_full_rendering_marks_the_worst_thing(self):
        obs = ThingSample(readings=(reading(10.0, "cool"), reading(90.0, "hot")))
        lines = str(obs).splitlines()
        self.assertEqual(lines[0], "things:")
        self.assertIn("*", lines[1])
        self.assertIn("hot", lines[1])

    def test_renders_an_empty_sample_explicitly(self):
        self.assertIn("(no readable things)", str(ThingSample(readings=())))


def run_main(readings: list[ThingReading]) -> int:
    """Run the CLI against fixed readings, swallowing what it prints."""
    with (
        mock.patch.object(check_thing, "read_things", return_value=readings),
        contextlib.redirect_stdout(io.StringIO()),
    ):
        return check_thing.main([])


class ExitCodeTests(unittest.TestCase):
    def test_exit_code_tracks_the_threshold(self):
        for label, value, expected in [
            # label, the worst value read, the expected exit code
            ("below the threshold", THRESHOLD - 1, 0),
            ("at the threshold", THRESHOLD, 1),
        ]:
            with self.subTest(label):
                self.assertEqual(run_main([reading(value)]), expected)

    def test_exit_code_is_zero_when_nothing_is_readable(self):
        self.assertEqual(run_main([]), 0)


if __name__ == "__main__":
    unittest.main()
