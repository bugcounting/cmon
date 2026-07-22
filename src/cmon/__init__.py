"""cmon: a reusable, state-machine monitoring app.

A monitor is a state machine (persisted state plus update rules) with triggers that
react to state, send notifications, and record that they fired. Monitors are registered
in a per-scope SQLite database and polled by a single systemd dispatcher timer, rather
than by a unit and timer hand-written for each one.
"""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("cmon")
except PackageNotFoundError:  # running from a source tree without installed metadata
    __version__ = "0+unknown"
