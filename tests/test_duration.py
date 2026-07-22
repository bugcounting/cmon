"""Tests for duration parsing and rendering."""

import pytest

from cmon.duration import ago, human_duration, parse_interval


@pytest.mark.parametrize(
    ("text", "seconds"),
    [
        ("30s", 30),
        ("5m", 300),
        ("6h", 6 * 3600),
        ("2d", 2 * 86400),
        ("1w", 604800),
        ("1h30m", 5400),
        ("1d2h3m", 86400 + 2 * 3600 + 3 * 60),
        ("90", 90),  # a bare integer is read as seconds
        (" 5m ", 300),  # surrounding and internal whitespace is ignored
        ("1h 30m", 5400),
        ("5M", 300),  # units are case-insensitive
    ],
    ids=lambda value: str(value),
)
def test_parse_interval_accepts_valid_forms(text: str, seconds: int) -> None:
    assert parse_interval(text) == seconds


@pytest.mark.parametrize(
    "text",
    ["", "  ", "5x", "5m junk", "abc", "0", "0s", "m5", "-5"],
    ids=lambda value: repr(value),
)
def test_parse_interval_rejects_invalid_forms(text: str) -> None:
    with pytest.raises(ValueError):
        parse_interval(text)


@pytest.mark.parametrize(
    ("seconds", "rendered"),
    [
        (0, "0m"),
        (59, "0m"),
        (60, "1m"),
        (3600, "1h"),
        (3660, "1h 1m"),
        (86400, "1d"),
        (90060, "1d 1h 1m"),
        (-100, "0m"),  # negative spans clamp to zero
    ],
    ids=lambda value: str(value),
)
def test_human_duration(seconds: int, rendered: str) -> None:
    assert human_duration(seconds) == rendered


@pytest.mark.parametrize(
    ("elapsed", "rendered"),
    [
        (0, "0m ago"),
        (60, "1m ago"),
        (3720, "1h 2m ago"),
        (-100, "0m ago"),  # a future timestamp clamps to zero
    ],
    ids=lambda value: str(value),
)
def test_ago(elapsed: int, rendered: str) -> None:
    now = 1_000_000.0
    assert ago(now, now - elapsed) == rendered
