"""Traces over OpenTelemetry. Off until switched on. Needs the `tracing` extra.

A span leaves only with the attributes named here. SQL appears as a fingerprint,
never as text, and no exception message leaves.
"""

from __future__ import annotations

from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any

from sqlalchemy import event
from sqlalchemy.engine import Engine

from dotmac_kernel.config import SettingsError
from dotmac_kernel.monitoring.context import current_context
from dotmac_kernel.monitoring.redaction import fingerprint
from dotmac_kernel.monitoring.settings import MonitoringSettings

_KEPT = frozenset(
    {
        "http.method",
        "http.request.method",
        "http.route",
        "http.status_code",
        "http.response.status_code",
        "db.system",
        "db.statement_fingerprint",
        "celery.task_name",
        "celery.state",
        "celery.action",
        "exception.type",
        "request_id",
        "correlation_id",
        "tenant_id",
    }
)
_IDS = ("request_id", "correlation_id", "tenant_id")
_SPAN = "dotmac_monitoring_trace"

_provider: Any = None
_listeners: list[tuple[str, Any]] = []
_apps: list[Any] = []
_celery: Any = None


def _packages() -> Any:
    try:
        from opentelemetry import trace
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
            OTLPSpanExporter,
        )
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor, TracerProvider
        from opentelemetry.sdk.trace.export import (
            BatchSpanProcessor,
            SpanExporter,
        )
    except ImportError:
        raise SettingsError(
            "tracing is on but its packages are missing: "
            "install dotmac-kernel[tracing]"
        ) from None
    return SimpleNamespace(
        trace=trace,
        OTLPSpanExporter=OTLPSpanExporter,
        Resource=Resource,
        ReadableSpan=ReadableSpan,
        SpanProcessor=SpanProcessor,
        TracerProvider=TracerProvider,
        BatchSpanProcessor=BatchSpanProcessor,
        SpanExporter=SpanExporter,
    )


def _exporter(settings: MonitoringSettings, otel: Any) -> Any:
    return otel.OTLPSpanExporter(endpoint=settings.tracing_endpoint or None, timeout=3)


def _redacting(inner: Any, otel: Any) -> Any:
    def kept(attributes: Any) -> dict[str, Any]:
        found = {k: v for k, v in (attributes or {}).items() if k in _KEPT}
        statement = (attributes or {}).get("db.statement")
        if statement:
            found["db.statement_fingerprint"] = fingerprint(str(statement))
        return found

    def clean(span: Any) -> Any:
        from opentelemetry.sdk.trace import Event
        from opentelemetry.trace import Status

        return otel.ReadableSpan(
            name=span.name,
            context=span.context,
            parent=span.parent,
            resource=span.resource,
            attributes=kept(span.attributes),
            events=[
                Event(item.name, kept(item.attributes), item.timestamp)
                for item in span.events
                if item.name == "exception"
            ],
            kind=span.kind,
            status=Status(span.status.status_code),
            start_time=span.start_time,
            end_time=span.end_time,
            instrumentation_scope=span.instrumentation_scope,
        )

    class Redacting(otel.SpanExporter):
        def export(self, spans: Sequence[Any]) -> Any:
            return inner.export([clean(span) for span in spans])

        def shutdown(self) -> None:
            inner.shutdown()

        def force_flush(self, timeout_millis: int = 30000) -> bool:
            return inner.force_flush(timeout_millis)

    return Redacting()


def _identified(otel: Any) -> Any:
    class Identified(otel.SpanProcessor):
        def on_start(self, span: Any, parent_context: Any = None) -> None:
            context = current_context()
            for key in _IDS:
                if key in context:
                    span.set_attribute(key, context[key])

        def force_flush(self, timeout_millis: int = 30000) -> bool:
            # Anything else stops the provider before the processor that sends.
            return True

    return Identified()


def _trace_statements(tracer: Any) -> None:
    def before(
        connection: Any,
        cursor: Any,
        statement: str,
        parameters: Any,
        context: Any,
        executemany: bool,
    ) -> None:
        if context is None:
            return
        words = statement.split(None, 1)
        span = tracer.start_span(words[0].upper()[:16] if words else "SQL")
        span.set_attribute("db.system", connection.dialect.name)
        span.set_attribute("db.statement_fingerprint", fingerprint(statement))
        setattr(context, _SPAN, span)

    def after(connection: Any, cursor: Any, s: str, p: Any, context: Any, m: bool):
        span = getattr(context, _SPAN, None)
        if span is not None:
            span.end()

    def failed(exception: Any) -> None:
        span = getattr(exception.execution_context, _SPAN, None)
        if span is not None:
            from opentelemetry.trace import Status, StatusCode

            span.set_status(Status(StatusCode.ERROR))
            span.end()

    for name, listener in (
        ("before_cursor_execute", before),
        ("after_cursor_execute", after),
        ("handle_error", failed),
    ):
        event.listen(Engine, name, listener)
        _listeners.append((name, listener))


def install_tracing(
    app: Any | None, settings: MonitoringSettings, component: str
) -> None:
    """Trace requests, statements and jobs. Safe to repeat. An unreachable
    collector slows nothing: spans are queued and the newest dropped when full."""
    global _provider, _celery
    if not settings.tracing_enabled:
        return
    otel = _packages()
    if _provider is None:
        provider = otel.TracerProvider(
            resource=otel.Resource.create(
                {
                    "service.name": settings.service_name,
                    "service.version": settings.version,
                    "deployment.environment": settings.environment,
                    "revision": settings.revision,
                    "component": component,
                }
            ),
            sampler=_sampler(settings),
        )
        provider.add_span_processor(_identified(otel))
        provider.add_span_processor(
            otel.BatchSpanProcessor(
                _redacting(_exporter(settings, otel), otel),
                max_queue_size=2048,
                export_timeout_millis=5000,
            )
        )
        _provider = provider
        _trace_statements(provider.get_tracer("dotmac.monitoring"))
        _celery = _trace_jobs(provider)
    if app is not None and app not in _apps:
        try:
            from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
        except ImportError:
            raise SettingsError(
                "tracing is on but its packages are missing: "
                "install dotmac-kernel[tracing]"
            ) from None
        FastAPIInstrumentor.instrument_app(
            app, tracer_provider=_provider, excluded_urls="/health,/metrics"
        )
        _apps.append(app)


def _sampler(settings: MonitoringSettings) -> Any:
    from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased

    return ParentBased(TraceIdRatioBased(settings.tracing_sample_ratio))


def _trace_jobs(provider: Any) -> Any:
    try:
        import celery  # noqa: F401
    except ImportError:
        return None
    try:
        from opentelemetry.instrumentation.celery import CeleryInstrumentor
    except ImportError:
        raise SettingsError(
            "tracing is on but its packages are missing: "
            "install dotmac-kernel[tracing]"
        ) from None
    instrumentor = CeleryInstrumentor()
    instrumentor.instrument(tracer_provider=provider)
    return instrumentor


def flush() -> None:
    """Send what is queued now."""
    if _provider is not None:
        _provider.force_flush()


def uninstall_tracing() -> None:
    """Undo, for tests."""
    global _provider, _celery
    for name, listener in _listeners:
        event.remove(Engine, name, listener)
    _listeners.clear()
    if _apps:
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

        for app in _apps:
            FastAPIInstrumentor.uninstrument_app(app)
        _apps.clear()
    if _celery is not None:
        _celery.uninstrument()
        _celery = None
    if _provider is not None:
        _provider.shutdown()
        _provider = None


__all__ = [
    "flush",
    "install_tracing",
    "uninstall_tracing",
]
