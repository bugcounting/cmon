"""Parse and render human-friendly durations.

`human_duration` renders a span for a message; `parse_interval` reads the cadence a
user types when registering a monitor, e.g. "5m" or "1h30m".
"""

import re
from typing import Final

_UNIT_SECONDS: Final[dict[str, int]] = {
    "s": 1,
    "m": 60,
    "h": 3600,
    "d": 86400,
    "w": 604800,
}

_TOKEN = re.compile(r"(\d+)([smhdw])")


def human_duration(seconds: float) -> str:
    """Render a span as "2d 3h 40m", keeping the largest useful units."""
    total = max(0, int(seconds))
    days, rest = divmod(total, 86400)
    hours, rest = divmod(rest, 3600)
    minutes = rest // 60
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours:
        parts.append(f"{hours}h")
    if minutes or not parts:
        parts.append(f"{minutes}m")
    return " ".join(parts)


def ago(now: float, ts: float) -> str:
    """Render how long before ``now`` the timestamp ``ts`` occurred, as "Xh Ym ago"."""
    return f"{human_duration(now - ts)} ago"


def parse_interval(text: str) -> int:
    """Parse a cadence like "30s", "5m", "6h", "2d", or "1h30m" into whole seconds.

    A bare integer is read as seconds. Raise ValueError on anything else, so a
    mistyped interval fails at registration rather than silently polling wrong.
    """
    raw = re.sub(r"\s+", "", text).lower()
    if not raw:
        raise ValueError("empty interval")
    if raw.isdigit():
        seconds = int(raw)
        if seconds <= 0:
            raise ValueError(f"interval must be positive: {text!r}")
        return seconds
    total = 0
    pos = 0
    for match in _TOKEN.finditer(raw):
        # Contiguous from the last match: a gap means a stray character ("5x", "5m!").
        if match.start() != pos:
            raise ValueError(f"invalid interval: {text!r}")
        total += int(match.group(1)) * _UNIT_SECONDS[match.group(2)]
        pos = match.end()
    if pos != len(raw):
        raise ValueError(f"invalid interval: {text!r}")
    if total <= 0:
        raise ValueError(f"interval must be positive: {text!r}")
    return total
