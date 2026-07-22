"""Shared test setup: make the bundled monitor specs importable by name.

Specs live in ``monitors/`` and are loaded by path at runtime, not installed as a
package. Adding that directory to the path lets tests ``import load.monitor`` directly.
"""

import sys
from pathlib import Path

_MONITORS = Path(__file__).resolve().parent.parent / "monitors"
if str(_MONITORS) not in sys.path:
    sys.path.insert(0, str(_MONITORS))
