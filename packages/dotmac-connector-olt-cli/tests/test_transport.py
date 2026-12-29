"""The SSH transport against a local server with an invented key and login."""

from __future__ import annotations

import socket
import threading

import paramiko
import pytest
from dotmac_connector_olt_cli import TransportError
from dotmac_connector_olt_cli import transport as ssh
from dotmac_device_cli import builtin_registry

PROFILE = builtin_registry().resolve("huawei", "MA5800-X2", "V100R019C00")


class _Server(paramiko.ServerInterface):
    def __init__(self, seen: list[tuple[str, str]]) -> None:
        self.seen = seen

    def check_channel_request(self, kind, chanid):
        return paramiko.OPEN_SUCCEEDED

    def get_allowed_auths(self, username):
        return "password"

    def check_auth_password(self, username, password):
        self.seen.append((username, password))
        if (username, password) == ("operator", "right"):
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def check_channel_pty_request(self, *args):
        return True

    def check_channel_shell_request(self, channel):
        channel.send(b"lab-olt>")
        return True


@pytest.fixture(scope="module")
def server():
    key = paramiko.RSAKey.generate(2048)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(5)
    seen: list[tuple[str, str]] = []
    transports: list[paramiko.Transport] = []

    def serve() -> None:
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            transport = paramiko.Transport(conn)
            transport.add_server_key(key)
            options = transport.get_security_options()
            # Group exchange needs a moduli file a test machine may not have.
            options.kex = ("diffie-hellman-group1-sha1",)
            options.ciphers = PROFILE.ssh.ciphers
            transports.append(transport)
            try:
                transport.start_server(server=_Server(seen))
            except (paramiko.SSHException, EOFError, OSError):
                pass

    threading.Thread(target=serve, daemon=True).start()
    yield {
        "port": listener.getsockname()[1],
        "key": f"{key.get_name()} {key.get_base64()}",
        "seen": seen,
    }
    listener.close()
    for transport in transports:
        transport.close()


def _open(server, **change):
    login = {
        "address": "127.0.0.1",
        "port": server["port"],
        "username": "operator",
        "password": "right",
        "host_key": server["key"],
        "profile": PROFILE,
        "timeout": 20,
    }
    return ssh.open_shell(**{**login, **change})


def test_the_shell_opens_with_the_profiles_algorithms(server) -> None:
    channel, close = _open(server)
    channel.settimeout(10)
    assert channel.recv(100) == b"lab-olt>"
    assert channel.send("\n") == 1
    close()


def test_an_unexpected_host_key_gets_no_password(server) -> None:
    before = len(server["seen"])
    with pytest.raises(TransportError) as caught:
        _open(server, host_key="ssh-rsa AAAAanother")
    assert caught.value.code == ssh.HOST_KEY_REFUSED
    assert len(server["seen"]) == before


def test_a_wrong_password_and_a_closed_port_are_told_apart(server) -> None:
    with pytest.raises(TransportError) as caught:
        _open(server, password="wrong")  # noqa: S106 - invented
    assert caught.value.code == ssh.LOGIN_REFUSED
    assert "wrong" not in str(caught.value)
    spare = socket.socket()
    spare.bind(("127.0.0.1", 0))
    port = spare.getsockname()[1]
    spare.close()
    with pytest.raises(TransportError) as caught:
        _open(server, port=port)
    assert caught.value.code == ssh.CONNECTION_FAILED
