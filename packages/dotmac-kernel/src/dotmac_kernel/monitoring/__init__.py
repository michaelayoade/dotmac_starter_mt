"""App monitoring: one install call (ADR-0062, kernel exporter).

The kernel PRODUCES logs, metrics and health answers here. It opens no
connection to a monitoring server: that is an integrator connector's job.
"""

from __future__ import annotations

import logging
from typing import Any

from dotmac_kernel.monitoring.errors import install_error_reports
from dotmac_kernel.monitoring.events import (
    enable_relay_metrics,
    install_relay_metrics,
)
from dotmac_kernel.monitoring.health import register_check, unregister_check
from dotmac_kernel.monitoring.logs import (
    LogHandlerRefused,
    closed_handler,
    install_logging,
    reinstall_logging,
)
from dotmac_kernel.monitoring.outbound import enable_outbound_metrics
from dotmac_kernel.monitoring.settings import MonitoringSettings
from dotmac_kernel.monitoring.tracing import install_tracing
from dotmac_kernel.monitoring.workers import (
    install_worker_monitoring,
    serve_metrics,
)

COMPONENTS: frozenset[str] = frozenset({"web", "worker", "beat", "relay"})


def _build_info(settings: MonitoringSettings, component: str) -> None:
    release = {
        "version": settings.version,
        "revision": settings.revision,
        "environment": settings.environment,
    }
    logging.getLogger("dotmac.monitoring").info("monitoring started", extra=release)
    install_worker_monitoring(settings)
    enable_outbound_metrics(settings.metrics_enabled)
    if settings.metrics_enabled:
        enable_relay_metrics()
        from dotmac_kernel.monitoring import writer
        from dotmac_kernel.monitoring.database import install_database_metrics
        from dotmac_kernel.monitoring.metrics import (
            metric,
            set_build_info,
            set_tenant_label_limit,
        )

        install_database_metrics(settings, component)
        set_tenant_label_limit(settings.metrics_tenant_labels)
        writer.on_lost = metric(
            "Counter",
            "loki_logs_dropped_total",
            "Log lines that were not written",
            (),
        ).inc
        if component == "relay":
            install_relay_metrics()
            serve_metrics(settings)

        set_build_info(settings.tag, component, **release)


class _ReinstallAtStartup:
    """A server may configure logging after the app is built (`uvicorn.run`).
    The set-up is applied again when the application starts."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "lifespan":
            reinstall_logging()
        await self.app(scope, receive, send)


def setup_monitoring(
    app: Any | None,
    settings: MonitoringSettings | None = None,
    component: str = "web",
    *,
    default_service_name: str | None = None,
) -> MonitoringSettings:
    """Switch monitoring on. Safe to call twice and again after a fork.

    Call it FIRST in each entry point: what is printed before it is not checked.

    `app` is the ASGI application, or None in a worker, beat or relay process.
    With no `settings` they are read from the environment; a bad one raises
    `SettingsError` and the process does not start.
    """
    if component not in COMPONENTS:
        raise ValueError(f"component must be one of {sorted(COMPONENTS)}")
    if settings is None:
        defaults = (
            {"service_name": default_service_name} if default_service_name else {}
        )
        settings = MonitoringSettings.load(defaults=defaults)
    install_logging(settings, component)
    install_error_reports(settings, component)
    install_tracing(app, settings, component)
    if settings.metrics_enabled:
        # Refuse the start now if the extra is missing.
        from dotmac_kernel.monitoring.metrics import prometheus

        prometheus()
    if app is not None:
        if hasattr(app.state, "monitoring_settings"):
            return settings
        from dotmac_kernel.monitoring.endpoint import install_routes

        install_routes(app, settings)
        if settings.metrics_enabled:
            from dotmac_kernel.monitoring.http import RequestMetricsMiddleware

            app.add_middleware(RequestMetricsMiddleware, settings=settings)
        app.add_middleware(_ReinstallAtStartup)
        app.state.monitoring_settings = settings
    _build_info(settings, component)
    return settings


__all__ = [
    "COMPONENTS",
    "LogHandlerRefused",
    "MonitoringSettings",
    "closed_handler",
    "register_check",
    "setup_monitoring",
    "unregister_check",
]
