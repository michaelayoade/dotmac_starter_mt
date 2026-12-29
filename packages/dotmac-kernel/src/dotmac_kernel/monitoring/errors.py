"""Error reports to a Sentry-compatible service. Off until it is filled in on
the connections page; a connector sends.

The integrator writes the address to ``errors_address_file``, which is read
once at start, so reporting works with the database away. A report is rebuilt
from the exception: its type, the places it passed and the
ids of the work. Nothing else is sent: no local variables, request, breadcrumb
or log line.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from importlib.metadata import entry_points
from pathlib import Path
from typing import Any, Final

from dotmac_kernel.monitoring.context import current_context
from dotmac_kernel.monitoring.redaction import HIDDEN, scrub_text
from dotmac_kernel.monitoring.settings import MonitoringSettings

SENDER_GROUP: Final = "dotmac_kernel.error_senders"
_LOG = logging.getLogger(__name__)
_KEPT = ("event_id", "timestamp", "level", "platform", "release", "environment")
_FRAME = ("filename", "function", "module", "lineno", "in_app")
_IDS = ("request_id", "correlation_id", "tenant_id", "task_name", "event_type")


def scrub_event(
    event: Mapping[str, Any], settings: MonitoringSettings, component: str
) -> dict[str, Any] | None:
    """The report that may leave, or None when there is nothing to report."""
    values = (event.get("exception") or {}).get("values") or []
    if not values:
        return None
    found = []
    for value in values:
        frames = (value.get("stacktrace") or {}).get("frames") or []
        message = str(value.get("value") or "")
        found.append(
            {
                "type": value.get("type"),
                "module": value.get("module"),
                "value": scrub_text(message)
                if settings.log_exception_messages
                else HIDDEN,
                "stacktrace": {
                    "frames": [
                        {key: frame[key] for key in _FRAME if key in frame}
                        for frame in frames
                    ]
                },
            }
        )
    report: dict[str, Any] = {key: event[key] for key in _KEPT if key in event}
    report["exception"] = {"values": found}
    context = current_context()
    report["tags"] = {
        "component": component,
        "revision": settings.revision,
        **{key: context[key] for key in _IDS if key in context},
    }
    return report


def _address(path: str) -> tuple[str, str] | None:
    """``(address, key)`` as last written by the connections page, if any."""
    if not path:
        return None
    try:
        found = json.loads(Path(path).read_text(encoding="utf-8"))
        address, key = found["address"], found["key"]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if isinstance(address, str) and isinstance(key, str) and address and key:
        return address, key
    return None


def _sender() -> Any:
    """What a connector offers to send reports, or None. The kernel opens no
    connection of its own."""
    for point in entry_points(group=SENDER_GROUP):
        return point.load()
    return None


def install_error_reports(settings: MonitoringSettings, component: str) -> None:
    """Start the reporter at the last known address. Nothing here stops a start:
    the address is entered on a page, and a fault in it must not close the app."""
    found = _address(settings.errors_address_file)
    if found is None:
        return

    def before_send(event: Any, hint: Any) -> Any:
        try:
            return scrub_event(event, settings, component)
        except Exception:
            return None

    try:
        sender = _sender()
        if sender is None:
            _LOG.warning("error reports are on and no sender is installed")
            return
        sender.start(
            address=found[0],
            key=found[1],
            before_send=before_send,
            release=f"{settings.tag}@{settings.version}",
            environment=settings.environment,
            server_name=settings.tag,
        )
    except Exception as error:
        # The address holds a key; it is never part of the message.
        _LOG.warning("error reporting could not start: %s", type(error).__name__)


def uninstall_error_reports() -> None:
    """Stop the reporter. For tests."""
    sender = _sender()
    if sender is not None:
        sender.stop()


__all__ = [
    "SENDER_GROUP",
    "install_error_reports",
    "scrub_event",
    "uninstall_error_reports",
]
