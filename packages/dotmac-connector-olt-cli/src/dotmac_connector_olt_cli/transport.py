"""Open one authenticated shell, and nothing else.

The server's key is compared with the configured one BEFORE the password is
sent: there is no trust on first use. The algorithms offered are the device
profile's, because old devices speak only old ones and no other device should be
offered them.

Errors carry a fixed code. A provider's own text never leaves this module: it
can name a host or a user.
"""

from __future__ import annotations

import socket
from collections.abc import Callable
from typing import Final, Protocol

import paramiko
from dotmac_device_cli import Profile, ShellChannel

HOST_KEY_REFUSED: Final = "host_key_refused"
LOGIN_REFUSED: Final = "login_refused"
CONNECTION_FAILED: Final = "connection_failed"
TIMED_OUT: Final = "timed_out"


class TransportError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class Opener(Protocol):
    def __call__(
        self,
        *,
        address: str,
        port: int,
        username: str,
        password: str,
        host_key: str,
        profile: Profile,
        timeout: int,
    ) -> tuple[ShellChannel, Callable[[], None]]:
        """A shell and the call that closes it, or ``TransportError``."""
        ...


class _Shell:
    """paramiko's channel, sending whole lines."""

    def __init__(self, channel: paramiko.Channel) -> None:
        self._channel = channel

    def send(self, data: str) -> int:
        self._channel.sendall(data.encode("utf-8"))
        return len(data)

    def recv(self, nbytes: int) -> bytes:
        return self._channel.recv(nbytes)

    def recv_ready(self) -> bool:
        return self._channel.recv_ready()

    def settimeout(self, seconds: float) -> None:
        self._channel.settimeout(seconds)

    @property
    def closed(self) -> bool:
        return bool(self._channel.closed)


def _same_key(configured: str, presented: paramiko.PKey) -> bool:
    fields = configured.split()
    return fields[:2] == [presented.get_name(), presented.get_base64()]


def open_shell(
    *,
    address: str,
    port: int,
    username: str,
    password: str,
    host_key: str,
    profile: Profile,
    timeout: int,
) -> tuple[ShellChannel, Callable[[], None]]:
    transport: paramiko.Transport | None = None
    try:
        sock = socket.create_connection((address, port), timeout=timeout)
        transport = paramiko.Transport(sock)
        options = transport.get_security_options()
        options.kex = profile.ssh.kex
        options.key_types = profile.ssh.host_key_types
        options.ciphers = profile.ssh.ciphers
        options.digests = profile.ssh.macs
        transport.banner_timeout = timeout
        transport.auth_timeout = timeout
        transport.start_client(timeout=timeout)
        if not _same_key(host_key, transport.get_remote_server_key()):
            raise TransportError(HOST_KEY_REFUSED)
        transport.auth_password(username, password)
        channel = transport.open_session(timeout=timeout)
        channel.get_pty(width=512, height=200)
        channel.invoke_shell()
        return _Shell(channel), transport.close
    except BaseException as exc:
        if transport is not None:
            transport.close()
        if isinstance(exc, TransportError):
            raise
        if isinstance(exc, paramiko.AuthenticationException):
            raise TransportError(LOGIN_REFUSED) from None
        if isinstance(exc, TimeoutError):
            raise TransportError(TIMED_OUT) from None
        if isinstance(exc, paramiko.SSHException | OSError | EOFError | ValueError):
            raise TransportError(CONNECTION_FAILED) from None
        raise
