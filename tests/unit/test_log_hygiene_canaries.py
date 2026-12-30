"""Canary tests: a query-parameter value must reach no log.

Each test installs an obviously fake canary, drives the path, and captures
every record any logger accepts: `logging.Logger.handle` is wrapped, so a record
is seen whether or not its logger propagates to the root or has a handler (the
uvicorn loggers configure their own handlers and do not propagate). Attaching a
handler to `uvicorn.access` instead would itself switch its access log on,
because uvicorn gates that log on the logger having a handler.

Nothing here reads a real secret and nothing touches the network: the server
binds an ephemeral loopback socket and the outbound client uses
`httpx.MockTransport`.

Every test has a CONTROL that re-enables the logging and must see the canary,
so a pass means the capture can see the canary (ADR-0018 sensitivity), not that
the capture is blind.
"""

from __future__ import annotations

import asyncio
import http.client
import logging
import socket
import threading
from collections.abc import Iterator

import httpx
import pytest
import uvicorn
from dotmac_kernel.logging import setup_logging
from dotmac_kernel.middleware.observability import ObservabilityMiddleware
from dotmac_kernel.monitoring.logs import uninstall_logging

from app.runtime import APP, BIND_ADDRESS, main, uvicorn_options

CANARY = "canary-not-a-secret-7f3a91c2"
_LOGGERS = (
    "",
    "uvicorn",
    "uvicorn.error",
    "uvicorn.access",
    "httpx",
    "httpcore",
    "app.requests",
)


class _Capture(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.DEBUG)
        self.text: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        # The message, its arguments and every extra field, as a formatter or a
        # structured handler could render them.
        self.text.append(record.getMessage())
        self.text.append(repr(record.__dict__))

    def saw(self, needle: str) -> bool:
        return any(needle in item for item in self.text)


@pytest.fixture
def capture(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Capture]:
    """Capture every record of every logger and restore all logger state."""
    handler = _Capture()
    original = logging.Logger.handle

    def handle(self: logging.Logger, record: logging.LogRecord) -> None:
        handler.emit(record)
        original(self, record)

    monkeypatch.setattr(logging.Logger, "handle", handle)
    saved = {
        name: (
            logging.getLogger(name).level,
            list(logging.getLogger(name).handlers),
            logging.getLogger(name).propagate,
            logging.getLogger(name).disabled,
        )
        for name in _LOGGERS
    }
    root_level = logging.getLogger().level
    yield handler
    for name, (level, handlers, propagate, disabled) in saved.items():
        logger = logging.getLogger(name)
        logger.setLevel(level)
        logger.handlers = handlers
        logger.propagate = propagate
        logger.disabled = disabled
    logging.getLogger().setLevel(root_level)


def _debug_everything() -> None:
    """Root at DEBUG, so only a logger's own level or handlers can filter."""
    logging.getLogger().setLevel(logging.DEBUG)


# ── 2. the application request log ───────────────────────────────────────


async def _app(scope, receive, send):  # type: ignore[no-untyped-def]
    assert scope["type"] == "http"
    await send(
        {"type": "http.response.start", "status": 200, "headers": [(b"a", b"b")]}
    )
    await send({"type": "http.response.body", "body": b"ok"})


def _serve_and_get(handler: _Capture, *, access_log: bool) -> None:
    """Serve through real uvicorn, with the launcher's own options except for
    `access_log` when a control overrides it, and request a canary query."""
    options = uvicorn_options(8000)
    options.update(host="127.0.0.1", access_log=access_log)
    del options["port"]
    config = uvicorn.Config(ObservabilityMiddleware(_app), **options)  # type: ignore[arg-type]
    _debug_everything()
    server = uvicorn.Server(config)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    thread = threading.Thread(
        target=lambda: asyncio.run(server.serve(sockets=[sock])), daemon=True
    )
    thread.start()
    try:
        for _ in range(200):
            if server.started:
                break
            threading.Event().wait(0.05)
        assert server.started
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            connection.request("GET", f"/hub/verify?hub.verify_token={CANARY}")
            assert connection.getresponse().status == 200
        finally:
            connection.close()
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()


def test_the_launcher_turns_the_uvicorn_access_log_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[tuple[object, ...], dict[str, object]]] = []
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: calls.append((a, k)))
    main(["--port", "8123"])
    ((args, kwargs),) = calls
    assert args == (APP,)
    assert kwargs == {"host": BIND_ADDRESS, "port": 8123, "access_log": False}


def test_a_query_canary_reaches_no_logger_through_the_launcher_options(
    capture: _Capture,
) -> None:
    _serve_and_get(capture, access_log=uvicorn_options(1)["access_log"])  # type: ignore[arg-type]
    # The path-only request log is what replaced the access log: prove it ran
    # and recorded the path, so the absence below is not an empty capture.
    assert capture.saw("/hub/verify")
    assert capture.saw("'status_code': 200")
    assert not capture.saw(CANARY)


def test_control_with_the_access_log_on_the_canary_is_captured(
    capture: _Capture,
) -> None:
    # The kernel's log set-up refuses console handlers; the control removes it.
    uninstall_logging()
    _serve_and_get(capture, access_log=True)
    assert capture.saw(CANARY), "the capture cannot see uvicorn's access log"


def test_the_log_set_up_keeps_the_access_log_off_when_asked_for(
    capture: _Capture,
) -> None:
    setup_logging()
    _serve_and_get(capture, access_log=True)
    assert not capture.saw(CANARY)


# ── 3. outbound HTTP clients ─────────────────────────────────────────────


def _outbound_call() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text="ok"))
    with httpx.Client(transport=transport) as client:
        assert client.get(f"https://example.invalid/verify?token={CANARY}").is_success


def test_setup_logging_quiets_the_http_client_loggers(capture: _Capture) -> None:
    setup_logging()
    _debug_everything()  # only the httpx level may filter
    _outbound_call()
    assert not capture.saw(CANARY)
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING
    assert not logging.getLogger("httpcore.http11").isEnabledFor(logging.DEBUG)


def test_control_with_httpx_at_info_the_canary_is_captured(
    capture: _Capture,
) -> None:
    setup_logging()
    _debug_everything()
    logging.getLogger("httpx").setLevel(logging.INFO)  # what setup_logging stops
    _outbound_call()
    assert capture.saw(CANARY), "the capture cannot see httpx's request log"


def test_control_without_setup_logging_httpx_logs_the_url(capture: _Capture) -> None:
    logging.getLogger("httpx").setLevel(logging.NOTSET)
    logging.getLogger().setLevel(logging.INFO)
    _outbound_call()
    assert capture.saw(CANARY)
