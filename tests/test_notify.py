"""Tests for notification delivery and payload composition."""

import json
import os
from pathlib import Path
from typing import Any

import pytest

from cmon.notify import Notification, ScriptNotifier

_CAPTURE_SCRIPT = Path(__file__).resolve().parent / "fixtures" / "notify_capture.py"


@pytest.fixture
def sent_payload(tmp_path: Path) -> Any:
    """Send through a real capture script and return the JSON payload it received.

    The capture fixture writes the stdin payload to ``PAYLOAD_OUT``; this parses it back
    so a test asserts on exactly what ScriptNotifier put on the wire.
    """
    out = tmp_path / "payload.json"

    def send(notification: Notification, *, identity: str = "") -> dict[str, Any]:
        env = {"PATH": os.environ.get("PATH", ""), "PAYLOAD_OUT": str(out)}
        notifier = ScriptNotifier(
            [str(_CAPTURE_SCRIPT), "-M"], env=env, identity=identity
        )
        assert notifier.send(notification) is True
        return json.loads(out.read_text())

    return send


def test_script_payload_carries_all_set_fields(sent_payload: Any) -> None:
    payload = sent_payload(
        Notification(title="Down", message="body", priority="high", tags="warning")
    )
    assert payload == {
        "title": "Down",
        "message": "body",
        "priority": "high",
        "tags": "warning",
    }


def test_script_omits_absent_fields(sent_payload: Any) -> None:
    payload = sent_payload(Notification(title="", message="body"))
    assert payload == {"message": "body"}


def test_script_omits_default_priority(sent_payload: Any) -> None:
    payload = sent_payload(Notification(title="t", message="m"))
    assert "priority" not in payload


def test_script_preserves_multiline_message(sent_payload: Any) -> None:
    message = "line 1\nline 2\nline 3"
    payload = sent_payload(Notification(title="t", message=message))
    assert payload["message"] == message


def test_script_identity_rides_unprefixed(sent_payload: Any) -> None:
    title = "Down"
    payload = sent_payload(Notification(title=title, message="m"), identity="host1")
    # The script owns the [identity] prefixing via -i; the notifier must pass both the
    # raw identity and the raw title, never a pre-prefixed "[host1] Down".
    assert payload["identity"] == "host1"
    assert payload["title"] == title


def test_script_notification_identity_overrides_default(sent_payload: Any) -> None:
    payload = sent_payload(
        Notification(title="t", message="m", identity="host2"), identity="host1"
    )
    assert payload["identity"] == "host2"


def test_script_nonzero_exit_reports_failure() -> None:
    env = {"PATH": os.environ.get("PATH", ""), "FAIL": "1"}
    notifier = ScriptNotifier([str(_CAPTURE_SCRIPT), "-M"], env=env)
    assert notifier.send(Notification("t", "m")) is False


def test_script_missing_command_reports_failure(tmp_path: Path) -> None:
    notifier = ScriptNotifier([str(tmp_path / "nope.sh"), "-M"], env={})
    assert notifier.send(Notification("t", "m")) is False
