"""The one checked connection a connector reads another system over.

The rule of :func:`dotmac_integration.spi.checked_address` is only worth
something if the connection then goes to the address it returned. This does
both, so a connector cannot do one without the other:

* the address is inside the connection's bound targets, and the request goes to
  that address, never to the name again;
* the certificate is checked against the name;
* no redirect is followed and no proxy is read;
* one time limit covers the name lookup, the connection, TLS, the headers and
  the body;
* the body has a maximum size.

Plain HTTP is allowed to a private address only. No error carries an address, a
key or a byte of an answer. It is not the engine performing provider I/O: only
a connector calls it, inside its own handler.
"""

from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from dotmac_integration.spi import (
    NetworkTarget,
    NetworkTargetError,
    _carried_ipv4,
    checked_address,
    require_network_target,
)

__all__ = ["CheckedConnectionError", "CheckedResponse", "checked_get", "checked_post"]


class CheckedConnectionError(RuntimeError):
    """``code`` is a stable machine code; ``retryable`` says if waiting helps."""

    def __init__(self, code: str, *, retryable: bool) -> None:
        self.code = code
        self.retryable = retryable
        super().__init__(code)


def _wait(code: str) -> CheckedConnectionError:
    return CheckedConnectionError(code, retryable=True)


def _stop(code: str) -> CheckedConnectionError:
    return CheckedConnectionError(code, retryable=False)


@dataclass(frozen=True, slots=True)
class CheckedResponse:
    """``headers`` have lower-case names; ``body`` is read for a 2xx only."""

    status: int
    headers: Mapping[str, str]
    body: bytes


class _Deadline:
    """Cuts the connection when its time is up, at whatever stage it is."""

    def __init__(self, seconds: float) -> None:
        self._end = time.monotonic() + seconds
        self._lock = threading.Lock()
        # A second handle on the same connection: it stays usable when TLS takes
        # over the first one and when http.client lets go of it.
        self._handle: socket.socket | None = None
        self._timer = threading.Timer(seconds, self._cut)
        self._timer.daemon = True
        self._timer.start()

    @property
    def expired(self) -> bool:
        return time.monotonic() >= self._end

    def left(self) -> float:
        left = self._end - time.monotonic()
        if left <= 0:
            raise _wait("timeout")
        return left

    def watch(self, sock: socket.socket) -> None:
        with self._lock:
            self._handle = sock.dup()
        self.left()

    def _cut(self) -> None:
        with self._lock:
            if self._handle is not None:
                try:
                    self._handle.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass

    def close(self) -> None:
        self._timer.cancel()
        with self._lock:
            if self._handle is not None:
                self._handle.close()
                self._handle = None


def _timed(resolve: Callable[..., Any], deadline: _Deadline) -> Callable[..., Any]:
    """The system's name lookup has no time limit of its own."""

    def look_up(*args: Any, **kwargs: Any) -> Any:
        found: list[Any] = []
        failed: list[BaseException] = []

        def run() -> None:
            try:
                found.append(resolve(*args, **kwargs))
            except BaseException as exc:
                failed.append(exc)

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join(deadline.left())
        if thread.is_alive():
            raise _wait("timeout")
        if failed:
            raise failed[0]
        return found[0]

    return look_up


class _PinnedConnection(http.client.HTTPConnection):
    """Connects to ``address`` while naming ``host`` in the request and in TLS."""

    def __init__(
        self,
        host: str,
        port: int,
        *,
        address: str,
        deadline: _Deadline,
        context: ssl.SSLContext | None,
        connect: Callable[..., socket.socket],
    ) -> None:
        if context is not None:
            self.default_port = 443  # before the base reads it for Host
        super().__init__(host, port)
        self._address = address
        self._context = context
        self._deadline = deadline
        self._open = connect

    def connect(self) -> None:
        sock = self._open((self._address, self.port), self._deadline.left())
        self.sock = sock
        self._deadline.watch(sock)
        sock.settimeout(self._deadline.left())
        if self._context is not None:
            self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def checked_get(
    targets: Iterable[NetworkTarget],
    host: str,
    port: int,
    *,
    path: str,
    headers: Mapping[str, str],
    tls: bool,
    timeout: float,
    max_bytes: int,
    server_name: str | None = None,
    ca_certificate: str | None = None,
    this_computer: bool = False,
    resolve: Callable[..., Any] = socket.getaddrinfo,
    connect: Callable[..., socket.socket] = socket.create_connection,
) -> CheckedResponse:
    """One ``GET`` from ``host:port``, or :class:`CheckedConnectionError`.

    ``server_name`` is the name on the certificate when it is not ``host``.
    ``resolve`` and ``connect`` are seams for tests.

    ``this_computer`` is plain HTTP to this machine, for a developer. Without
    TLS it must be set and with TLS it must not: nothing is sent otherwise.
    """
    return _request(
        "GET",
        None,
        tuple(targets),
        host,
        port,
        path=path,
        headers=headers,
        tls=tls,
        timeout=timeout,
        max_bytes=max_bytes,
        server_name=server_name,
        ca_certificate=ca_certificate,
        this_computer=this_computer,
        resolve=resolve,
        connect=connect,
    )


def checked_post(
    bound: Iterable[NetworkTarget],
    host: str,
    port: int,
    *,
    path: str,
    headers: Mapping[str, str],
    body: bytes,
    timeout: float,
    resolve: Callable[..., Any] = socket.getaddrinfo,
    connect: Callable[..., socket.socket] = socket.create_connection,
) -> CheckedResponse:
    """One ``POST`` over TLS; only the status and headers are read.

    A public address needs nothing more. Any other (a private network) has to
    lie inside the connection's ``bound`` targets. What is never an endpoint for
    :func:`~dotmac_integration.spi.checked_address` stays refused."""
    allowed = tuple(bound)

    def public_or_bound(*args: Any, **kwargs: Any) -> Any:
        answers = resolve(*args, **kwargs)
        for answer in answers:
            address = ipaddress.ip_address(str(answer[4][0]))
            reached = [getattr(address, "ipv4_mapped", None) or address]
            if isinstance(address, ipaddress.IPv6Address):
                reached.extend(_carried_ipv4(address))
            for one in reached:
                if not one.is_global:
                    require_network_target(
                        allowed, address=str(one), port=port, protocol="tcp"
                    )
        return answers

    everywhere = tuple(
        NetworkTarget(cidr, "tcp", port, port) for cidr in ("0.0.0.0/0", "::/0")
    )
    return _request(
        "POST",
        body,
        everywhere,
        host,
        port,
        path=path,
        headers=headers,
        tls=True,
        timeout=timeout,
        max_bytes=0,
        server_name=None,
        ca_certificate=None,
        this_computer=False,
        resolve=public_or_bound,
        connect=connect,
    )


def checked_ask(
    targets: Iterable[NetworkTarget],
    host: str,
    port: int,
    *,
    path: str,
    headers: Mapping[str, str],
    body: bytes,
    tls: bool,
    timeout: float,
    max_bytes: int,
    server_name: str | None = None,
    ca_certificate: str | None = None,
    this_computer: bool = False,
    resolve: Callable[..., Any] = socket.getaddrinfo,
    connect: Callable[..., socket.socket] = socket.create_connection,
) -> CheckedResponse:
    """One ``POST`` that asks and reads the answer, held to ``targets`` as
    :func:`checked_get` is: for a question whose words may not stand in an
    address."""
    return _request(
        "POST",
        body,
        tuple(targets),
        host,
        port,
        path=path,
        headers=headers,
        tls=tls,
        timeout=timeout,
        max_bytes=max_bytes,
        server_name=server_name,
        ca_certificate=ca_certificate,
        this_computer=this_computer,
        resolve=resolve,
        connect=connect,
    )


def _request(
    method: str,
    sent: bytes | None,
    targets: tuple[NetworkTarget, ...],
    host: str,
    port: int,
    *,
    path: str,
    headers: Mapping[str, str],
    tls: bool,
    timeout: float,
    max_bytes: int,
    server_name: str | None,
    ca_certificate: str | None,
    this_computer: bool,
    resolve: Callable[..., Any],
    connect: Callable[..., socket.socket],
) -> CheckedResponse:
    if tls == this_computer:  # plain HTTP goes to this computer only
        raise _stop("target_refused")
    context = None
    if tls:
        try:
            context = ssl.create_default_context(cadata=ca_certificate)
        except (ssl.SSLError, ValueError):
            raise _stop("config_invalid") from None
    deadline = _Deadline(timeout)
    connection: _PinnedConnection | None = None
    try:
        try:
            address = checked_address(
                targets,
                host,
                port,
                resolve=_timed(resolve, deadline),
                this_computer=this_computer,
            )
        except NetworkTargetError as exc:
            deadline.left()
            if "did not resolve" in str(exc):
                raise _wait("name_not_resolved") from None
            raise _stop("target_refused") from None
        # Plain HTTP would carry the key in the clear outside a private network.
        if not tls and not ipaddress.ip_address(address).is_private:
            raise _stop("target_refused")
        connection = _PinnedConnection(
            server_name or host,
            port,
            address=address,
            deadline=deadline,
            context=context,
            connect=connect,
        )
        connection.request(method, path, body=sent, headers=dict(headers))
        response = connection.getresponse()
        deadline.left()  # a cut connection can leave headers that look whole
        body = b""
        if max_bytes and 200 <= response.status < 300:
            body = response.read(max_bytes + 1)
            deadline.left()
            if len(body) > max_bytes:
                raise _stop("answer_too_large")
            if response.length:  # less than it announced
                raise _wait("connection_failed")
        return CheckedResponse(
            response.status,
            {name.lower(): value for name, value in response.getheaders()},
            body,
        )
    except CheckedConnectionError:
        raise
    except ssl.SSLCertVerificationError:
        raise _stop("certificate_refused") from None
    except TimeoutError:
        raise _wait("timeout") from None
    except (OSError, http.client.HTTPException):
        raise _wait("timeout" if deadline.expired else "connection_failed") from None
    except (ValueError, UnicodeError):
        # http.client's message can quote the header it refused.
        raise _stop("config_invalid") from None
    finally:
        if connection is not None:
            connection.close()
        deadline.close()
