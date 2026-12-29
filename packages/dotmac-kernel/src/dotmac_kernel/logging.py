"""JSON structured logging (ported pattern from dotmac_sub app/logging.py)."""

from __future__ import annotations

import contextvars
import json
import logging
from datetime import UTC, datetime

request_id_var: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "request_id", default=None
)


class JsonLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, object] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "request_id": request_id_var.get(),
        }
        for key in (
            "method",
            "path",
            "status_code",
            "duration_ms",
            "tenant_id",
            "actor_kind",
            "actor_id",
            "actor_scopes",
            "client_address",
        ):
            value = getattr(record, key, None)
            if value is not None:
                payload[key] = value
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def setup_logging(level: str = "INFO") -> None:
    """Install the closed-by-default log set-up (`dotmac_kernel.monitoring`), or
    keep the one `setup_monitoring` already installed."""
    from dotmac_kernel.monitoring.logs import ensure_logging

    ensure_logging(level)


def setup_attached_logging(service_name: str) -> None:
    """For `attach_modules`: redact Starter's own lines only, and leave the log
    set-up of the app around it alone."""
    from dotmac_kernel.monitoring.logs import install_attached_logging
    from dotmac_kernel.monitoring.settings import MonitoringSettings

    install_attached_logging(
        MonitoringSettings.load(defaults={"service_name": service_name}), "web"
    )


__all__ = [
    "setup_attached_logging",
    "setup_logging",
]
