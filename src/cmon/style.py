"""Terminal styling: monochrome icons and ANSI color, with no dependencies.

Every helper degrades to plain text when output is not an interactive terminal (a pipe,
a redirect, ``NO_COLOR``, or ``TERM=dumb``), so scripts and test captures see clean
strings while humans at a terminal get color. Icons always print; only color is gated.
"""

import os
import re
import sys
from typing import Final

# SGR codes, applied only when color is in effect.
_RESET: Final = "\x1b[0m"
_CODES: Final = {
    "green": "32",
    "red": "31",
    "yellow": "33",
    "cyan": "36",
    "dim": "2",
    "bold": "1",
}

# Semantic icons: monochrome glyphs, no emoji, no arrows.
_OK: Final = "\N{CHECK MARK}"  # ✓
_ERR: Final = "\N{BALLOT X}"  # ✗
_ON: Final = "\N{BLACK CIRCLE}"  # ●
_OFF: Final = "\N{WHITE CIRCLE}"  # ○
_NONE: Final = "\N{EN DASH}"  # –

_ANSI_RE: Final = re.compile(r"\x1b\[[0-9;]*m")


def _use_color() -> bool:
    """Report whether styled output should carry ANSI color."""
    if os.environ.get("NO_COLOR") is not None:
        return False
    if os.environ.get("TERM") == "dumb":
        return False
    return sys.stdout.isatty()


def _paint(text: str, *names: str) -> str:
    """Wrap ``text`` in the named SGR codes, or return it unchanged without color."""
    if not _use_color():
        return text
    codes = ";".join(_CODES[name] for name in names)
    return f"\x1b[{codes}m{text}{_RESET}"


def green(text: str) -> str:
    """Color ``text`` green."""
    return _paint(text, "green")


def red(text: str) -> str:
    """Color ``text`` red."""
    return _paint(text, "red")


def yellow(text: str) -> str:
    """Color ``text`` yellow."""
    return _paint(text, "yellow")


def cyan(text: str) -> str:
    """Color ``text`` cyan."""
    return _paint(text, "cyan")


def dim(text: str) -> str:
    """Render ``text`` dimmed."""
    return _paint(text, "dim")


def bold(text: str) -> str:
    """Render ``text`` bold."""
    return _paint(text, "bold")


def status_icon(status: str | None) -> str:
    """Return a colored icon for a monitor's last run status."""
    if status == "ok":
        return green(_OK)
    if status == "error":
        return red(_ERR)
    return dim(_NONE)


def enabled_icon(enabled: bool) -> str:
    """Return a filled green dot when enabled, a dim hollow dot when not."""
    return green(_ON) if enabled else dim(_OFF)


def success(msg: str) -> str:
    """Prefix ``msg`` with a green check mark."""
    return f"{green(_OK)} {msg}"


def error(msg: str) -> str:
    """Prefix ``msg`` with a red ballot x."""
    return f"{red(_ERR)} {msg}"


def warn(msg: str) -> str:
    """Prefix ``msg`` with a yellow exclamation mark."""
    return f"{yellow('!')} {msg}"


def visible_len(text: str) -> int:
    """Return the printable width of ``text``, ignoring any ANSI escape codes."""
    return len(_ANSI_RE.sub("", text))


def pad(text: str, width: int) -> str:
    """Left-justify ``text`` to ``width`` visible columns, ANSI codes not counted."""
    padding = width - visible_len(text)
    return text + " " * padding if padding > 0 else text
