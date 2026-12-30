"""One JSON object per line, on standard output, closed by default.

What may appear in a line:

* the fixed template of a log call, when it is one of the compiled constants of
  the function that logged it. An f-string or a built message is not, so such a
  line carries only the logger, the level and the place in the code;
* arguments whose type shows they are harmless; every other one is `[text]`;
* named fields on the allow-list, each only in its own shape;
* an exception's type and the places it passed through; of a `StartRefused`
  also its reasons, which name settings and never a value.
  An error line that may not say its own text carries those of the exception
  being handled: a server writes a failed start as one built text.

Once installed, only this handler writes. The standard library's console and file
handlers, which servers add on their own, are ignored. Any other kind of handler
is refused; `closed_handler` wraps one so that it receives finished lines only.

Inside an app that has its own log set-up (`attach_modules`) none of that holds:
`install_attached_logging` redacts the lines of Starter's own loggers and gives
them, finished, to the app's handlers. Everything else stays the app's.

A reader that stops reading does not stop the process: see `writer`.
"""

from __future__ import annotations

import enum
import hashlib
import hmac
import io
import ipaddress
import json
import logging
import logging.handlers
import pkgutil
import re
import sys
import threading
import traceback
import warnings
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import PurePath
from types import TracebackType
from typing import Any

from dotmac_kernel.config import settings as kernel_settings
from dotmac_kernel.database_errors import install_database_error_cleaning
from dotmac_kernel.exceptions import StartRefused
from dotmac_kernel.locked_reads import install_fresh_locked_reads
from dotmac_kernel.monitoring import writer
from dotmac_kernel.monitoring.context import current_context
from dotmac_kernel.monitoring.redaction import (
    HIDDEN,
    MAX_TEXT,
    TEXT,
    check_field,
    is_actor_code,
    is_safe_value,
    mentions_secret,
    scrub_text,
)
from dotmac_kernel.monitoring.settings import MonitoringSettings

#: Fields any app may emit. An app adds names with `MONITORING_LOG_FIELDS`.
ALLOWED_FIELDS: tuple[str, ...] = (
    "account_id",
    "actor_id",
    "actor_kind",
    "actor_scopes",
    "client_address",
    "correlation_id",
    "count",
    "duration_ms",
    "environment",
    "event_id",
    "event_type",
    "method",
    "network_code",
    "origin",
    "outcome",
    "path",
    "person_id",
    "provider",
    "request_id",
    "revision",
    "status_code",
    "task_id",
    "task_name",
    "tenant_id",
    "version",
    "warning_category",
)

_RECORD_ATTRIBUTES = frozenset(logging.makeLogRecord({}).__dict__) | {
    "message",
    "asctime",
    "taskName",
    "color_message",
    "route",
}
_REQUEST_LOGGER = "app.requests"
_UNMATCHED = "<unmatched>"
#: These write the full request target, query string included.
_ACCESS_LOGGERS = ("uvicorn.access", "gunicorn.access")
_HTTP_CLIENT_LOGGERS = ("httpx", "httpcore")
#: Exactly these, not their subclasses: ignored, because ours writes instead.
_CONSOLE_HANDLERS: frozenset[type] = frozenset(
    {
        logging.StreamHandler,
        logging.FileHandler,
        logging.handlers.WatchedFileHandler,
        logging.handlers.RotatingFileHandler,
        logging.handlers.TimedRotatingFileHandler,
    }
)
_SPEC = re.compile(
    r"%(?:\((?P<name>[^)]{0,64})\))?(?P<spec>[#0\- +]{0,5}\d{0,3}(?:\.\d{0,3})?)"
    r"(?P<conv>[diouxXeEfFgGcrsa%])"
)

_lock = threading.Lock()
_dropped = 0
_installed: tuple[MonitoringSettings, str, str] | None = None
_originals: dict[str, Any] = {}
#: The redactor of the installed set-up, for wrapped handlers.
_formatter: logging.Formatter | None = None
_line_filter: logging.Filter | None = None
#: Per logger, as first found: (level, propagate, disabled) and its handlers.
_before: dict[str, tuple[int, bool, bool]] = {}
_found: dict[str, list[logging.Handler]] = {}


def dropped_fields_total() -> int:
    return _dropped


def failed_writes_total() -> int:
    return writer.failed


def dropped_lines_total() -> int:
    """Lines dropped because the output was not being read."""
    return writer.dropped


def _count_dropped(number: int) -> None:
    global _dropped
    if number:
        with _lock:
            _dropped += number


def network_code(address: str) -> str | None:
    """A short keyed code for a network address: the same address gives the same
    code in every process, and the code does not show it. An IPv6 client is its
    /64. The key comes from the session hash secret, for this purpose only."""
    try:
        parsed: Any = ipaddress.ip_address(address)
    except (ValueError, TypeError):
        return None
    if parsed.version == 6:
        parsed = ipaddress.ip_network(f"{parsed}/64", strict=False)
    key = hmac.new(
        kernel_settings.session_hash_secret.encode(),
        b"monitoring.network_code",
        hashlib.sha256,
    ).digest()
    return "n-" + hmac.new(key, str(parsed).encode(), hashlib.sha256).hexdigest()[:12]


def _is_fixed(record: logging.LogRecord) -> bool:
    """Whether the message is one of the compiled constants of the function that
    logged it. The call is still on the stack while it is being formatted; a
    record formatted later, or elsewhere, keeps its message hidden."""
    frame: Any = sys._getframe(1)
    while frame is not None:
        code = frame.f_code
        if (
            code.co_filename == record.pathname
            and code.co_name == record.funcName
            and frame.f_lineno == record.lineno
        ):
            return record.msg in code.co_consts
        frame = frame.f_back
    return False


def _place(record: logging.LogRecord) -> str:
    return f"{'/'.join(PurePath(record.pathname).parts[-3:])}:{record.lineno}"


class RedactingFormatter(logging.Formatter):
    def __init__(self, settings: MonitoringSettings, component: str) -> None:
        super().__init__()
        self.settings = settings
        self.component = component
        self.allowed = frozenset(ALLOWED_FIELDS) | settings.extra_log_fields
        self.codes = settings.code_set
        self.record_types = settings.record_type_set

    def format(self, record: logging.LogRecord) -> str:
        head: dict[str, object] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "app": self.settings.tag,
            "component": self.component,
        }
        try:
            head["at"] = _place(record)
            return json.dumps({**head, **self._body(record)})
        except Exception:
            # A redactor that fails replaces the line's content. It never
            # passes it through.
            return json.dumps({**head, "message": "[redaction failed]"})

    def _body(self, record: logging.LogRecord) -> dict[str, object]:
        request_line = record.name == _REQUEST_LOGGER
        found: dict[str, object] = dict(current_context())
        dropped = 0
        for key, value in record.__dict__.items():
            if key in _RECORD_ATTRIBUTES:
                continue
            # The raw path is never read: it can hold a token from a link.
            if key not in self.allowed or key == "path":
                dropped += not (request_line and key == "path")
            elif value is not None:
                found[key] = value
        body = {
            key: check_field(key, value, self.codes, self.record_types)
            for key, value in found.items()
        }
        # A dotted code names a system or a service, never a person.
        if body.get("actor_kind") not in ("system", "service") and is_actor_code(
            body.get("actor_id")
        ):
            body["actor_id"] = HIDDEN
        _count_dropped(dropped + sum(value == HIDDEN for value in body.values()))
        # The address itself is never written.
        address = found.get("client_address")
        body.pop("client_address", None)
        if type(address) is str and (code := network_code(address)):
            body["network_code"] = code
        if request_line:
            body["path"] = getattr(record, "route", None) or _UNMATCHED
            body["message"] = self._request_message(record)
        else:
            body["message"] = self._message(record)
        if record.exc_info and record.exc_info[0] is not None:
            body["exception"] = self._exception(record.exc_info[1])
        elif record.levelno >= logging.ERROR and body["message"] is None:
            # A server writes a failed start as one built text. What is being
            # handled says its type and place.
            if (error := sys.exc_info()[1]) is not None:
                body["exception"] = self._exception(error)
        return {key: value for key, value in body.items() if value not in (None, "")}

    def _request_message(self, record: logging.LogRecord) -> str:
        failed = self.settings.request_failed_message
        status = getattr(record, "status_code", None)
        broken = type(status) is int and status >= 500
        return failed if failed and broken else self.settings.request_message

    def _message(self, record: logging.LogRecord) -> str | None:
        template = record.msg
        if isinstance(template, BaseException):
            return self._error_text(template)
        if type(template) is not str or not _is_fixed(record):
            return None
        return scrub_text(self._fill(template[:MAX_TEXT], record.args))

    def _fill(self, template: str, args: object) -> str:
        if not args:
            return template
        secret = mentions_secret(template)
        named = isinstance(args, Mapping) and "%(" in template
        values = iter(args if isinstance(args, tuple) else (args,))

        def one(found: re.Match[str]) -> str:
            if found["conv"] == "%":
                return "%"
            if named:
                value = args.get(found["name"], HIDDEN)  # type: ignore[attr-defined]
            else:
                value = next(values, HIDDEN)
            if isinstance(value, BaseException):
                return self._error_text(value)
            if not is_safe_value(value, self.codes, secret=secret):
                return TEXT if isinstance(value, str) else HIDDEN
            if isinstance(value, enum.Enum):
                value = value.value
            try:
                return f"%{found['spec']}{found['conv']}" % (value,)
            except (TypeError, ValueError, OverflowError):
                return HIDDEN

        return _SPEC.sub(one, template)

    def _error_text(self, error: BaseException) -> str:
        name = type(error).__name__
        if isinstance(error, StartRefused):
            return scrub_text(f"{name}: {str(error)[:MAX_TEXT]}")
        if not self.settings.log_exception_messages:
            return name
        return scrub_text(f"{name}: {str(error)[:MAX_TEXT]}")

    def _exception(self, error: BaseException | None) -> str:
        parts: list[str] = []
        seen: set[int] = set()
        while error is not None and id(error) not in seen and len(seen) < 10:
            seen.add(id(error))
            places = [
                f"  {frame.f_code.co_filename}:{line} {frame.f_code.co_name}"
                for frame, line in traceback.walk_tb(error.__traceback__)
            ]
            parts.append("\n".join([self._error_text(error), *places[-30:]]))
            error = error.__cause__ or (
                None if error.__suppress_context__ else error.__context__
            )
        return "\ncaused by ".join(parts)


def _succeeded(status: object) -> bool:
    return type(status) is int and status < 400


class _LineFilter(logging.Filter):
    def __init__(self, quiet: frozenset[str]) -> None:
        super().__init__()
        self.quiet = quiet

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name in _ACCESS_LOGGERS:
            return False
        return not (
            record.name == _REQUEST_LOGGER
            and getattr(record, "path", None) in self.quiet
            and _succeeded(getattr(record, "status_code", None))
        )


class _OutputHandler(logging.StreamHandler):
    """Resolve the stream at emit time, so a replaced stream is followed."""

    def __init__(self, name: str) -> None:
        self.stream_name = name
        super().__init__()

    @property
    def stream(self):
        current = getattr(sys, self.stream_name)
        # Celery replaces the streams with a proxy that logs what is written.
        if type(current).__name__ == "LoggingProxy":
            return getattr(sys, f"__{self.stream_name}__")
        return current

    @stream.setter
    def stream(self, value) -> None:
        pass

    def emit(self, record: logging.LogRecord) -> None:
        # Formatted here, on the caller's stack; written by the writer.
        try:
            writer.write_line(self.stream, self.format(record))
        except Exception:
            self.handleError(record)

    def flush(self) -> None:
        writer.drain()

    def handleError(self, record: logging.LogRecord) -> None:
        # The default prints the record's message and arguments to stderr.
        writer._lost(full=False)


class LogHandlerRefused(RuntimeError):
    """A log handler that would receive records nothing has redacted."""


def _lost(record: logging.LogRecord) -> None:
    writer._lost(full=False)


def _closed(record: logging.LogRecord) -> logging.LogRecord | None:
    """A new record holding only the finished line."""
    if _formatter is None or _line_filter is None:
        _lost(record)
        return None
    if not _line_filter.filter(record):
        return None
    return logging.makeLogRecord(
        {
            "name": record.name,
            "levelno": record.levelno,
            "levelname": record.levelname,
            "msg": _formatter.format(record),
            "created": record.created,
            "msecs": record.msecs,
        }
    )


class _ClosedHandler(logging.Handler):
    """Hands another handler a new record holding only the finished line."""

    def __init__(self, target: logging.Handler) -> None:
        super().__init__(target.level)
        self.target = target
        # The default prints the failure, which can hold the address sent to.
        target.handleError = _lost  # type: ignore[method-assign]

    def emit(self, record: logging.LogRecord) -> None:
        if (line := _closed(record)) is not None:
            self.target.handle(line)

    def handleError(self, record: logging.LogRecord) -> None:
        _lost(record)


def closed_handler(target: logging.Handler) -> logging.Handler:
    """The only way to attach a handler of an app's own, such as a log shipper:
    it receives each line as written here, and nothing else from the record."""
    return _ClosedHandler(target)


class _AttachedHandler(logging.Handler):
    """Hands the app's own handlers the finished line and nothing else."""

    def emit(self, record: logging.LogRecord) -> None:
        if (line := _closed(record)) is not None:
            logging.getLogger().handle(line)

    def handleError(self, record: logging.LogRecord) -> None:
        _lost(record)


def _refusal(logger: logging.Logger, handler: logging.Handler) -> LogHandlerRefused:
    kind = type(handler)
    return LogHandlerRefused(
        f"log handler {kind.__module__}.{kind.__qualname__} on logger "
        f"{logger.name!r} is refused: it would receive records before they are "
        "redacted. Attach closed_handler(handler) instead."
    )


def _admitted(handler: logging.Handler) -> bool | None:
    """True: stays. False: ignored, ours writes instead. None: refused."""
    kind = type(handler)
    if kind in (_ClosedHandler, _OutputHandler, _Quiet, logging.NullHandler):
        return True
    # The test runner's own capture handlers keep lines in memory.
    if kind.__module__ == "_pytest.logging":
        return True
    if kind is logging.StreamHandler and isinstance(
        getattr(handler, "stream", None), io.StringIO
    ):
        return True
    # The attached part's own gives way to the full set-up.
    return False if kind in _CONSOLE_HANDLERS | {_AttachedHandler} else None


def _guard_handlers() -> None:
    if _originals:
        return
    add, remove = logging.Logger.addHandler, logging.Logger.removeHandler
    _originals.update(
        add=add,
        remove=remove,
        last_resort=logging.lastResort,
        excepthook=sys.excepthook,
        thread_hook=threading.excepthook,
        unraisable=sys.unraisablehook,
        showwarning=warnings.showwarning,
    )

    def add_handler(logger: logging.Logger, handler: logging.Handler) -> None:
        admitted = _admitted(handler)
        if admitted is None:
            raise _refusal(logger, handler)
        if admitted:
            add(logger, handler)

    def remove_handler(logger: logging.Logger, handler: logging.Handler) -> None:
        # One removed by its owner is not to come back with the undo.
        found = _found.get(logger.name, [])
        if handler in found:
            found.remove(handler)
        if not isinstance(handler, _OutputHandler):
            remove(logger, handler)

    logging.Logger.addHandler = add_handler  # type: ignore[method-assign, assignment]
    logging.Logger.removeHandler = remove_handler  # type: ignore[method-assign, assignment]


def _uncaught(
    kind: type[BaseException],
    error: BaseException | None,
    trace: TracebackType | None,
) -> None:
    logging.getLogger("dotmac.uncaught").critical(
        "uncaught exception", exc_info=(kind, error or kind(), trace)
    )


def _uncaught_in_thread(args: threading.ExceptHookArgs) -> None:
    if args.exc_type is not SystemExit:
        _uncaught(args.exc_type, args.exc_value, args.exc_traceback)


def _unraisable(args: Any) -> None:
    error = args.exc_value or args.exc_type()
    logging.getLogger("dotmac.uncaught").error(
        "exception that could not be raised",
        exc_info=(args.exc_type, error, args.exc_traceback),
    )


def _warning(
    message: Warning | str,
    category: type[Warning],
    filename: str,
    lineno: int,
    file: object = None,
    line: str | None = None,
) -> None:
    logging.getLogger("py.warnings").warning(
        "python warning",
        extra={
            "warning_category": category.__name__,
            "origin": f"{'/'.join(PurePath(filename).parts[-3:])}:{lineno}",
        },
    )


def _task_failed(
    sender: Any = None,
    task_id: str | None = None,
    exception: BaseException | None = None,
    **_: object,
) -> None:
    if exception is None:
        return
    logging.getLogger("dotmac.tasks").error(
        "task failed",
        extra={"task_name": getattr(sender, "name", None), "task_id": task_id},
        exc_info=(type(exception), exception, exception.__traceback__),
    )


def _celery_logging(**_: object) -> None:
    reinstall_logging()
    # Celery only turns `print` into log lines when it sets logging up itself.
    from celery import current_app

    if current_app.conf.worker_redirect_stdouts:
        current_app.log.redirect_stdouts(name="celery.redirected")


def _connect_celery() -> None:
    """A connected `setup_logging` receiver stops Celery replacing the handlers."""
    try:
        from celery import signals
    except ImportError:
        return
    signals.setup_logging.connect(
        _celery_logging, weak=False, dispatch_uid="dotmac-monitoring"
    )
    signals.task_failure.connect(
        _task_failed, weak=False, dispatch_uid="dotmac-monitoring-task"
    )


def _disconnect_celery() -> None:
    try:
        from celery import signals
    except ImportError:
        return
    signals.setup_logging.disconnect(_celery_logging, dispatch_uid="dotmac-monitoring")
    signals.task_failure.disconnect(_task_failed, dispatch_uid="dotmac-monitoring-task")


def reinstall_logging() -> None:
    """Apply the installed set-up again, after something else configured logging."""
    if _installed is not None:
        settings, component, stream = _installed
        install_logging(settings, component, stream=stream)


def ensure_logging(level: str = "INFO") -> None:
    """For `setup_logging`: keep the installed set-up, or install the defaults."""
    if _installed is not None:
        reinstall_logging()
        return
    install_logging(
        MonitoringSettings.load(
            defaults={"service_name": "app", "log_level": level.upper()}
        ),
        "web",
        # Where `setup_logging` has always written: a command whose standard
        # output is its result must not find log lines in it.
        stream="stderr",
    )


class _Quiet(logging.NullHandler):
    """Holds an access logger shut."""


def _remember(logger: logging.Logger) -> None:
    """Keep a logger as it was, once."""
    if logger.name not in _before:
        _before[logger.name] = (logger.level, logger.propagate, logger.disabled)
        _found[logger.name] = list(logger.handlers)


def install_logging(
    settings: MonitoringSettings, component: str, *, stream: str = "stdout"
) -> None:
    """Make the redacting handler the only way out. Safe to repeat. Refuses,
    changing nothing, while a handler of an unknown kind is attached."""
    global _installed, _formatter, _line_filter
    root = logging.getLogger()
    loggers = [
        logger
        for logger in list(logging.Logger.manager.loggerDict.values())
        if isinstance(logger, logging.Logger)
    ]
    named = [logging.getLogger(n) for n in (*_ACCESS_LOGGERS, *_HTTP_CLIENT_LOGGERS)]
    for logger in (root, *loggers, *named):
        for item in logger.handlers:
            if _admitted(item) is None:
                raise _refusal(logger, item)
    install_database_error_cleaning()
    install_fresh_locked_reads()
    _installed = (settings, component, stream)
    _guard_handlers()
    writer.limit = settings.log_queue_lines
    handler = _OutputHandler(stream)
    _formatter = RedactingFormatter(settings, component)
    _line_filter = _LineFilter(settings.quiet_path_set)
    handler.setFormatter(_formatter)
    handler.addFilter(_line_filter)
    for logger in (root, *loggers, *named):
        _remember(logger)
        logger.handlers = [
            item
            for item in logger.handlers
            if _admitted(item) and not isinstance(item, _OutputHandler)
        ]
        logger.disabled = False
        logger.propagate = True
    root.handlers.append(handler)
    root.setLevel(settings.log_level)
    # A logger with no handler anywhere falls back to this one.
    logging.lastResort = handler
    for name in _ACCESS_LOGGERS:
        logger = logging.getLogger(name)
        logger.handlers = [_Quiet()]
        logger.propagate = False
    for name in _HTTP_CLIENT_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    sys.excepthook = _uncaught
    threading.excepthook = _uncaught_in_thread
    sys.unraisablehook = _unraisable
    warnings.showwarning = _warning
    _connect_celery()


def _starter_loggers() -> list[logging.Logger]:
    """The top logger of every Starter package that can be imported, and the two
    names Starter also writes under."""
    found = {item.name for item in pkgutil.iter_modules()} | set(sys.modules)
    packages = {
        name for name in found if name.startswith("dotmac_") and "." not in name
    } | {"dotmac", _REQUEST_LOGGER}
    return [logging.getLogger(name) for name in sorted(packages)]


def install_attached_logging(settings: MonitoringSettings, component: str) -> None:
    """For Starter inside an app with its own log set-up. Safe to repeat. A
    process where the full set-up is installed keeps that one."""
    global _formatter, _line_filter
    if _installed is not None:
        return
    _formatter = RedactingFormatter(settings, component)
    _line_filter = _LineFilter(settings.quiet_path_set)
    ours = _starter_loggers()
    names = tuple(f"{logger.name}." for logger in ours)
    below = [
        logger
        for name, logger in list(logging.Logger.manager.loggerDict.items())
        if isinstance(logger, logging.Logger) and name.startswith(names)
    ]
    # The one way out: a handler left further down would get the raw record.
    for logger in (*ours, *below):
        _remember(logger)
        logger.handlers = []
        logger.disabled = False
        logger.propagate = True
    for logger in ours:
        logger.handlers = [_AttachedHandler()]
        logger.propagate = False


def uninstall_logging() -> None:
    """Put back everything installing changed. For tests."""
    global _installed, _dropped, _formatter, _line_filter
    _installed = _formatter = _line_filter = None
    _dropped = 0
    writer.reset()
    if _originals:
        logging.Logger.addHandler = _originals["add"]  # type: ignore[method-assign]
        logging.Logger.removeHandler = _originals["remove"]  # type: ignore[method-assign]
        logging.lastResort = _originals["last_resort"]
    for name, (level, propagate, disabled) in _before.items():
        logger = logging.getLogger(None if name == "root" else name)
        current = [
            item
            for item in logger.handlers
            if not isinstance(item, _OutputHandler | _Quiet | _AttachedHandler)
        ]
        # As found (less those their owners removed), then any added since.
        found = _found.get(name, [])
        logger.handlers = found + [item for item in current if item not in found]
        logger.setLevel(level)
        logger.propagate, logger.disabled = propagate, disabled
    _before.clear()
    _found.clear()
    # A hook someone else replaced since is theirs, not ours to undo.
    if sys.excepthook is _uncaught:
        sys.excepthook = _originals["excepthook"]
    if threading.excepthook is _uncaught_in_thread:
        threading.excepthook = _originals["thread_hook"]
    if sys.unraisablehook is _unraisable:
        sys.unraisablehook = _originals["unraisable"]
    if warnings.showwarning is _warning:
        warnings.showwarning = _originals["showwarning"]
    _disconnect_celery()
    _originals.clear()


__all__ = [
    "ALLOWED_FIELDS",
    "LogHandlerRefused",
    "RedactingFormatter",
    "closed_handler",
    "dropped_fields_total",
    "dropped_lines_total",
    "ensure_logging",
    "failed_writes_total",
    "install_attached_logging",
    "install_logging",
    "network_code",
    "reinstall_logging",
    "uninstall_logging",
]
