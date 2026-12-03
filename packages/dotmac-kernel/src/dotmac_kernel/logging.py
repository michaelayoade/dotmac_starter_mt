"""JSON structured logging (ported pattern from dotmac_sub app/logging.py)."""

from __future__ import annotations

import contextvars
import json
import logging
import sys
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


class _StderrStreamHandler(logging.StreamHandler):
    """Resolve sys.stderr at emit time so pytest's stream teardown can't break us."""

    def __init__(self) -> None:
        super().__init__()

    @property
    def stream(self):
        return sys.stderr

    @stream.setter
    def stream(self, value) -> None:
        pass


#: HTTP-client loggers that write each outbound request URL, query string
#: included: `httpx` at INFO ("HTTP Request: GET <url>") and `httpcore` at
#: DEBUG. A connector that carries a query parameter would otherwise log it.
_HTTP_CLIENT_LOGGERS = ("httpx", "httpcore")


def setup_logging(level: str = "INFO") -> None:
    handler = _StderrStreamHandler()
    handler.setFormatter(JsonLogFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level.upper())
    for name in _HTTP_CLIENT_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


__all__ = [
    "setup_logging",
]
