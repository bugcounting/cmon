"""Compose notifications and deliver them.

`Notification` is the backend-neutral message a monitor emits. `Notifier` is the
delivery boundary. One backend ships: `ScriptNotifier` hands a JSON payload on stdin to
an external command (e.g. an ntfy.sh in its ``-M`` mode), so one notifier setup can
serve cmon and everything else on the host. The boundary is a Protocol so more backends
can be added without touching monitors.
"""

import json
import logging
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final, Protocol, runtime_checkable

_log: Final = logging.getLogger(__name__)

# ntfy priorities, lowest to highest. "default" is sent as no header, matching the
# server's own default, so a normal message carries no Priority header at all.
_DEFAULT_PRIORITY: Final[str] = "default"


@dataclass(frozen=True)
class Notification:
    """A composed message, ready for any notifier."""

    title: str
    message: str
    priority: str = _DEFAULT_PRIORITY
    tags: str = (
        ""  # comma-separated ntfy emoji shortcuts, e.g. "warning,rotating_light"
    )
    identity: str = ""  # sender label, prepended to the title as "[identity]"


@runtime_checkable
class Notifier(Protocol):
    """Delivers a notification, reporting whether it actually went out."""

    def send(self, notification: Notification) -> bool:
        """Deliver the notification. Return True only on confirmed delivery."""
        ...


class LogNotifier:
    """A notifier that records to the log instead of sending, for tests and dry runs.

    `sent` records whether it should report success, so a test can exercise both the
    delivered and the failed-send paths of a monitor's triggers.
    """

    def __init__(self, *, sent: bool = True) -> None:
        """Create a notifier that records sends and reports ``sent`` for each."""
        self.sent = sent
        self.notifications: list[Notification] = []

    def send(self, notification: Notification) -> bool:
        """Record the notification and report the preconfigured outcome."""
        self.notifications.append(notification)
        _log.info("would send %r: %s", notification.title, notification.message)
        return self.sent


class ScriptNotifier:
    """Delivers notifications by handing a JSON payload to an external command.

    Rather than duplicate a delivery script's logic, this backend hands the command a
    single JSON payload on stdin and lets it POST to the server. The invocation vector
    (executable plus the flag that tells it to read stdin, e.g. an ntfy.sh's ``-M``) is
    configured whole, so notifications stay flexible without more code here. The command
    owns identity title-prefixing (via its ``-i``), so the raw identity is passed
    through and must not be pre-prefixed here. Server, channel, and token come from the
    child's environment (``env``), which the caller loads from the command's own env
    file. Any failure returns False so the monitor retries next poll, and delivery is
    reported from the command's exit code (it runs curl --fail-with-body, so a rejected
    send is a non-zero exit).
    """

    def __init__(
        self,
        command: Sequence[str],
        *,
        env: Mapping[str, str],
        identity: str = "",
        timeout: float = 120.0,
    ) -> None:
        """Configure the command to invoke, its environment, and a default identity."""
        self._command = list(command)
        self._env = dict(env)
        self._identity = identity
        self._timeout = timeout

    def send(self, notification: Notification) -> bool:
        """Hand the notification to the command as JSON; report whether it accepted."""
        # A per-notification identity wins; otherwise fall back to the scope's default.
        # Do NOT prefix the title here: the script's -i does that, so prefixing would
        # double the "[host]".
        identity = notification.identity or self._identity
        payload: dict[str, str] = {"message": notification.message}
        if notification.title:
            payload["title"] = notification.title
        if notification.priority and notification.priority != _DEFAULT_PRIORITY:
            payload["priority"] = notification.priority
        if notification.tags:
            payload["tags"] = notification.tags
        if identity:
            payload["identity"] = identity
        try:
            proc = subprocess.run(
                self._command,
                input=json.dumps(payload),
                env=self._env,
                text=True,
                capture_output=True,
                timeout=self._timeout,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            _log.warning("not sent (%s); will retry next poll", exc)
            return False
        if proc.returncode == 0:
            _log.info("sent %r via %s", notification.title, self._command[0])
            return True
        _log.warning(
            "not sent (exit %s: %s); will retry next poll",
            proc.returncode,
            (proc.stdout + proc.stderr).strip(),
        )
        return False
