"""The configuration export, over SSH: REST returns an empty one.

The export has no end marker, so whole means the router closed the command with
exit status 0 after its opening comment line. The text holds secrets; it is
returned to the caller in this process and written nowhere here.
"""

from __future__ import annotations

import io
import socket
from typing import Final, Protocol

import paramiko

from dotmac_connector_routeros.errors import Lost, NotSent

_MAX_EXPORT: Final = 32 * 1024 * 1024
_KEY_TYPES: Final = ("Ed25519Key", "ECDSAKey", "RSAKey")


class Exporter(Protocol):
    def __call__(
        self,
        *,
        address: str,
        port: int,
        username: str,
        password: str | None,
        private_key: str | None,
        host_key: str,
        show_sensitive: bool,
        connect_timeout: int,
        read_timeout: int,
    ) -> str: ...


def _private_key(text: str) -> paramiko.PKey:
    for name in _KEY_TYPES:
        try:
            return getattr(paramiko, name).from_private_key(io.StringIO(text))
        except (paramiko.SSHException, ValueError):
            continue
    raise NotSent("key_unreadable")


def export_config(
    *,
    address: str,
    port: int,
    username: str,
    password: str | None,
    private_key: str | None,
    host_key: str,
    show_sensitive: bool,
    connect_timeout: int,
    read_timeout: int,
) -> str:
    command = "/export show-sensitive" if show_sensitive else "/export"
    key = None if private_key is None else _private_key(private_key)
    transport: paramiko.Transport | None = None
    sent = False
    try:
        sock = socket.create_connection((address, port), timeout=connect_timeout)
        transport = paramiko.Transport(sock)
        transport.banner_timeout = connect_timeout
        transport.auth_timeout = connect_timeout
        transport.start_client(timeout=connect_timeout)
        presented = transport.get_remote_server_key()
        if host_key.split()[:2] != [presented.get_name(), presented.get_base64()]:
            raise NotSent("host_key_mismatch")  # before any credential is sent
        if key is not None:
            transport.auth_publickey(username, key)
        else:
            transport.auth_password(username, password or "")
        channel = transport.open_session(timeout=connect_timeout)
        channel.settimeout(read_timeout)
        channel.exec_command(command)
        sent = True
        data = bytearray()
        while chunk := channel.recv(65536):
            data += chunk
            if len(data) > _MAX_EXPORT:
                raise Lost("reply_too_large")
        if channel.recv_exit_status() != 0:
            raise Lost("export_incomplete")
    except paramiko.AuthenticationException:
        raise NotSent("login_refused") from None
    except TimeoutError:
        raise (Lost if sent else NotSent)("read_timeout") from None
    except (paramiko.SSHException, OSError, EOFError):
        raise (Lost if sent else NotSent)("connection_lost") from None
    finally:
        if transport is not None:
            transport.close()
    text = data.decode("utf-8", errors="replace").replace("\r\n", "\n")
    if not text.startswith("#") or not text.endswith("\n"):
        raise Lost("export_incomplete")
    return text


__all__ = ["Exporter", "export_config"]
