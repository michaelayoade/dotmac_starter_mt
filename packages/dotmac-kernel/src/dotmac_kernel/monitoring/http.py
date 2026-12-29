"""Request metrics, as a plain ASGI middleware.

The path label is the route template; a path that matched no route has one
shared value. Method and status come from closed sets.
"""

from __future__ import annotations

import time
from typing import Any

from dotmac_kernel.monitoring.metrics import metric
from dotmac_kernel.monitoring.settings import MonitoringSettings

_METHODS = frozenset(
    {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS", "TRACE", "CONNECT"}
)
_LABELS = ("method", "path", "status")


def _instruments(settings: MonitoringSettings) -> tuple[Any, Any, Any]:
    buckets = settings.http_bucket_list
    options: dict[str, Any] = {"buckets": buckets} if buckets else {}
    return (
        metric("Counter", "http_requests_total", "Total HTTP requests", _LABELS),
        metric(
            "Histogram",
            "http_request_duration_seconds",
            "HTTP request latency",
            _LABELS,
            **options,
        ),
        metric(
            "Counter",
            "http_request_errors_total",
            "Total HTTP 5xx responses",
            _LABELS,
        ),
    )


class RequestMetricsMiddleware:
    def __init__(self, app: Any, settings: MonitoringSettings) -> None:
        self.app = app
        self.unmatched = settings.unknown_path_label
        self.unmeasured = settings.unmeasured_path_set
        self.requests, self.duration, self.errors = _instruments(settings)
        # Web only: the alert on it has no job filter.
        self.exceptions = metric(
            "Counter",
            "application_exceptions_total",
            "Unhandled application exceptions",
            ("surface", "exception_type"),
        )

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or scope["path"] in self.unmeasured:
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        status = 500

        async def noting(message: Any) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, noting)
        except Exception as error:
            self.exceptions.labels("http", type(error).__name__[:80]).inc()
            raise
        finally:
            method = scope["method"] if scope["method"] in _METHODS else "OTHER"
            template = getattr(scope.get("route"), "path", None) or self.unmatched
            labels = (method, template, str(status))
            self.requests.labels(*labels).inc()
            self.duration.labels(*labels).observe(time.perf_counter() - started)
            if status >= 500:
                self.errors.labels(*labels).inc()


__all__ = [
    "RequestMetricsMiddleware",
]
