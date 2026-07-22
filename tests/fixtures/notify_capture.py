#!/usr/bin/env python3
"""A stand-in ntfy.sh for ScriptNotifier tests: capture stdin, report a chosen exit.

Reads the whole JSON payload from stdin and writes it verbatim to the file named by
``$PAYLOAD_OUT`` so a test can inspect what the notifier sent. Exits 0 by default, or 1
when ``$FAIL`` is set, to exercise both the delivered and the rejected paths. The ``-M``
argument the notifier passes is accepted and ignored.
"""

import os
import sys


def main() -> int:
    """Capture stdin to ``$PAYLOAD_OUT`` and exit per ``$FAIL``."""
    payload = sys.stdin.read()
    out = os.environ.get("PAYLOAD_OUT")
    if out:
        with open(out, "w", encoding="utf-8") as handle:
            handle.write(payload)
    if os.environ.get("FAIL"):
        sys.stderr.write("notify_capture: FAIL set\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
