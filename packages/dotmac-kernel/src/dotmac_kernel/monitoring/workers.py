"""Celery jobs: the request's id travels with them, their runs are measured, and
a worker serves its numbers on a port of its own.

Celery is optional. Without it, only the port is here, for a relay.

With a prefork pool the numbers of the child processes reach the port only
through `PROMETHEUS_MULTIPROC_DIR`.
"""

from __future__ import annotations

import logging
import sys
import threading
import time
from socketserver import ThreadingMixIn
from typing import Any
from wsgiref.simple_server import (
    ServerHandler,
    WSGIRequestHandler,
    WSGIServer,
    make_server,
)

from dotmac_kernel.monitoring.context import bind_context, current_context
from dotmac_kernel.monitoring.settings import MonitoringSettings

#: The task header that carries the id of the request or event behind a job.
HEADER = "x_correlation_id"

_settings: MonitoringSettings | None = None
_server: WSGIServer | None = None
_running: dict[str, tuple[float, Any]] = {}
_logger = logging.getLogger("dotmac.monitoring")


def _instruments() -> tuple[Any, Any]:
    from dotmac_kernel.monitoring.metrics import metric

    labels = ("task", "status")
    buckets = _settings.job_bucket_list if _settings is not None else ()
    options = {"buckets": buckets} if buckets else {}
    return (
        metric("Counter", "job_runs_total", "Background job runs", labels),
        metric(
            "Histogram",
            "job_duration_seconds",
            "Background job time",
            labels,
            **options,
        ),
    )


def _published(headers: dict[str, Any] | None = None, **_: object) -> None:
    context = current_context()
    value = context.get("correlation_id") or context.get("request_id")
    if value and headers is not None:
        headers.setdefault(HEADER, value)


def _started(task_id: str | None = None, task: Any = None, **_: object) -> None:
    if task is None or task_id is None:
        return
    request = task.request
    carried = getattr(request, HEADER, None) or (
        getattr(request, "headers", None) or {}
    ).get(HEADER)
    bound = bind_context(
        correlation_id=carried if isinstance(carried, str) else None,
        task_id=task_id,
        task_name=task.name,
    )
    bound.__enter__()
    _running[task_id] = (time.perf_counter(), bound)


def _finished(
    task_id: str | None = None, task: Any = None, state: str | None = None, **_: object
) -> None:
    entry = _running.pop(task_id or "", None)
    if entry is None:
        return
    started, bound = entry
    bound.__exit__(None, None, None)
    if _settings is not None and _settings.metrics_enabled:
        runs, duration = _instruments()
        labels = (task.name, (state or "unknown").lower())
        runs.labels(*labels).inc()
        duration.labels(*labels).observe(time.perf_counter() - started)


def _log_failure(error: BaseException | None) -> None:
    # The type only: the text of an error can carry anything.
    _logger.error("metrics port failed: %s", type(error).__name__)


class _ThreadingServer(ThreadingMixIn, WSGIServer):
    daemon_threads = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        _log_failure(sys.exc_info()[1])


class _Answer(ServerHandler):
    """wsgiref prints tracebacks to standard error itself; this one does not."""

    #: Set by the request handler, as wsgiref's own does.
    request_handler: WSGIRequestHandler

    def log_exception(self, exc_info: Any) -> None:
        _log_failure(exc_info[1])


class _Silent(WSGIRequestHandler):
    server: WSGIServer  # the only server it is given to (`_ThreadingServer`)

    def log_message(self, format: str, *args: object) -> None:
        pass

    def handle(self) -> None:
        # As wsgiref's own, with `_Answer` in place of its handler.
        self.raw_requestline = self.rfile.readline(65537)
        if len(self.raw_requestline) > 65536:
            self.requestline = self.request_version = self.command = ""
            self.send_error(414)
            return
        if not self.parse_request():
            return
        answer = _Answer(
            self.rfile,
            self.wfile,  # type: ignore[arg-type]
            self.get_stderr(),
            self.get_environ(),
            multithread=False,
        )
        answer.request_handler = self
        answer.run(self.server.get_app())


def serve_metrics(settings: MonitoringSettings) -> int | None:
    """Open the worker's metrics port, under the same rule as `/metrics` on the
    app. Returns the port in use, or None when there is none to open."""
    global _server
    if not settings.metrics_enabled or settings.worker_metrics_port is None:
        return None
    if _server is not None:
        return _server.server_port
    from dotmac_kernel.monitoring.endpoint import may_scrape, warn_if_open
    from dotmac_kernel.monitoring.metrics import metric, render

    def application(environ: dict[str, Any], start_response: Any) -> list[bytes]:
        try:
            return answer(environ, start_response)
        except Exception as error:
            _log_failure(error)
            start_response(
                "500 Internal Server Error",
                [("Content-Type", "text/plain")],
                sys.exc_info(),
            )
            return [b""]

    def answer(environ: dict[str, Any], start_response: Any) -> list[bytes]:
        headers = {
            key[5:].replace("_", "-").lower(): value
            for key, value in environ.items()
            if key.startswith("HTTP_")
        }
        if environ.get("PATH_INFO") != "/metrics" or not may_scrape(
            headers, environ.get("REMOTE_ADDR"), settings
        ):
            start_response("404 Not Found", [("Content-Type", "text/plain")])
            return [b"Not Found"]
        body, content_type = render()
        start_response("200 OK", [("Content-Type", content_type)])
        return [body]

    try:
        _server = make_server(
            settings.worker_metrics_address,
            settings.worker_metrics_port,
            application,
            server_class=_ThreadingServer,
            handler_class=_Silent,
        )
    except OSError as error:
        # A worker without its numbers still does its jobs; the scrape shows it
        # as down.
        _logger.error("worker metrics port not opened: %s", type(error).__name__)
        return None
    threading.Thread(
        target=_server.serve_forever, name="metrics-port", daemon=True
    ).start()
    warn_if_open(settings)
    metric(
        "Gauge",
        "worker_metrics_exporter_up",
        "1 while the worker serves its metrics",
        (),
        multiprocess_mode="max",
    ).set(1)
    return _server.server_port


def _ready(sender: Any = None, **_: object) -> None:
    """Every job's run counts start at zero, so that its first failure is a rise."""
    if _settings is None or not _settings.metrics_enabled or sender is None:
        return
    runs, _duration = _instruments()
    for name in list(sender.app.tasks):
        if not name.startswith("celery."):
            for status in ("success", "failure"):
                runs.labels(name, status).inc(0)


def _start_of_container(**_: object) -> None:
    from dotmac_kernel.monitoring.metrics import clear_stale_files

    clear_stale_files()
    if _settings is not None:
        serve_metrics(_settings)


def _beat_started(**_: object) -> None:
    if _settings is not None:
        serve_metrics(_settings)


def _child_gone(pid: int | None = None, **_: object) -> None:
    import os

    if os.environ.get("PROMETHEUS_MULTIPROC_DIR") and pid is not None:
        from prometheus_client import multiprocess

        multiprocess.mark_process_dead(pid)


_HOOKS = (
    ("before_task_publish", _published),
    ("task_prerun", _started),
    ("task_postrun", _finished),
    ("worker_init", _start_of_container),
    ("worker_ready", _ready),
    ("beat_init", _beat_started),
    ("worker_process_shutdown", _child_gone),
)


def install_worker_monitoring(settings: MonitoringSettings) -> None:
    """Connect to Celery, if the app has it. Safe to repeat."""
    global _settings
    _settings = settings
    try:
        from celery import signals
    except ImportError:
        return
    for name, hook in _HOOKS:
        getattr(signals, name).connect(
            hook, weak=False, dispatch_uid=f"dotmac-monitoring-{name}"
        )


def uninstall_worker_monitoring() -> None:
    """Disconnect, close the port and forget running jobs. For tests."""
    global _settings, _server
    _settings = None
    _running.clear()
    if _server is not None:
        _server.shutdown()
        _server.server_close()
        _server = None
    try:
        from celery import signals
    except ImportError:
        return
    for name, hook in _HOOKS:
        getattr(signals, name).disconnect(
            hook, dispatch_uid=f"dotmac-monitoring-{name}"
        )


__all__ = [
    "HEADER",
    "install_worker_monitoring",
    "serve_metrics",
    "uninstall_worker_monitoring",
]
