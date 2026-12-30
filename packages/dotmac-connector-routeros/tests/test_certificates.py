"""Who answered is proven before a password is sent, on both transports."""

from __future__ import annotations

import datetime
import hashlib
import json
import socket
import ssl
import threading
import time
from dataclasses import replace

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from dotmac_connector_routeros.connection import Router, connect, identify
from dotmac_connector_routeros.errors import Lost, NotSent, Rejected
from dotmac_connector_routeros.tls import Trust, normalise_fingerprint
from dotmac_connector_routeros.wire import sentence

PASSWORD = "invented-wire-pass"  # noqa: S105


def _certificate(tmp_path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "router.example")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(days=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.DNSName("router.example")]), False
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .sign(key, hashes.SHA256())
    )
    pem = cert.public_bytes(serialization.Encoding.PEM)
    (tmp_path / "cert.pem").write_bytes(
        pem
        + key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    der = cert.public_bytes(serialization.Encoding.DER)
    return pem.decode(), hashlib.sha256(der).hexdigest()


class _Server:
    """A TLS listener that records what a client sends after the handshake."""

    def __init__(self, tmp_path, reply) -> None:
        self.pem, self.fingerprint = _certificate(tmp_path)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(tmp_path / "cert.pem")
        self.received: list[bytes] = []
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(8)
        self.port = self.listener.getsockname()[1]

        def serve() -> None:
            while True:
                try:
                    plain, _ = self.listener.accept()
                except OSError:
                    return
                try:
                    with context.wrap_socket(plain, server_side=True) as conn:
                        conn.settimeout(5)
                        while data := conn.recv(65536):
                            self.received.append(data)
                            answer = reply(data)
                            if answer is None:
                                break
                            conn.sendall(answer)
                except (ssl.SSLError, OSError):
                    pass

        threading.Thread(target=serve, daemon=True).start()


def _router(server, transport: str, read_timeout: int = 3, **trust) -> Router:
    return Router(
        address="127.0.0.1",
        port=server.port,
        transport=transport,
        trust=Trust(tls=True, **trust),
        username="admin",
        password=PASSWORD,
        owner_mark="owned",
        connect_timeout=10,
        read_timeout=read_timeout,
    )


def _api_ok(_data: bytes) -> bytes:
    return sentence(["!done"])


def _rest(status: str, body: object):
    def reply(_data: bytes) -> bytes:
        text = json.dumps(body).encode()
        return (
            f"HTTP/1.1 {status}\r\nContent-Length: {len(text)}\r\n\r\n".encode() + text
        )

    return reply


@pytest.fixture(params=["api", "rest"])
def server(request, tmp_path):
    reply = _api_ok if request.param == "api" else _rest("200 OK", [])
    started = _Server(tmp_path, reply)
    yield request.param, started
    started.listener.close()


def _reaches(router: Router) -> None:
    wire = connect(router)
    wire.rows("/system/identity")
    wire.close()


def test_a_pinned_fingerprint_or_a_trusted_authority_is_accepted(server) -> None:
    transport, started = server
    pinned = normalise_fingerprint(started.fingerprint.upper())
    _reaches(_router(started, transport, fingerprint=pinned))
    _reaches(
        _router(started, transport, ca_pem=started.pem, server_name="router.example")
    )


@pytest.mark.parametrize(
    ("trust", "code"),
    [
        (lambda s: {}, "certificate_untrusted"),
        (lambda s: {"fingerprint": "0" * 64}, "certificate_mismatch"),
        (
            lambda s: {"ca_pem": s.pem, "server_name": "another.example"},
            "certificate_untrusted",
        ),
    ],
)
def test_an_unproven_router_receives_nothing(server, trust, code: str) -> None:
    transport, started = server
    with pytest.raises(NotSent) as caught:
        _reaches(_router(started, transport, **trust(started)))
    assert caught.value.code == code
    assert PASSWORD.encode() not in b"".join(started.received)
    assert b"Authorization" not in b"".join(started.received)


@pytest.mark.parametrize(
    ("reply", "error"),
    [
        (_rest("401 Unauthorized", {}), NotSent),
        (_rest("400 Bad Request", {"detail": "planted"}), Rejected),
        (_rest("500 Internal", {}), Lost),
        (lambda _d: b"HTTP/1.1 200 OK\r\nContent-Length: 90\r\n\r\n[{", Lost),
        (lambda _d: None, Lost),
    ],
)
def test_rest_failures(tmp_path, reply, error) -> None:
    started = _Server(tmp_path, reply)
    with pytest.raises(error) as caught:
        _reaches(_router(started, "rest", fingerprint=started.fingerprint))
    assert "planted" not in str(caught.value)
    started.listener.close()


@pytest.mark.parametrize(
    ("reply", "error"),
    [
        (sentence(["!trap", "=message=planted"]) + sentence(["!done"]), Rejected),
        (sentence(["!fatal"]), Lost),
        (sentence(["!re", "=name=a"]), Lost),  # no !done: cut off
        (b"", Lost),
    ],
)
def test_api_failures_and_a_cut_reply(tmp_path, reply: bytes, error) -> None:
    calls: list[int] = []

    def answer(_data: bytes):
        calls.append(1)
        if len(calls) == 1:
            return sentence(["!done"])  # the login
        return reply or None

    started = _Server(tmp_path, answer)
    wire = connect(_router(started, "api", fingerprint=started.fingerprint))
    with pytest.raises(error) as caught:
        wire.rows("/ip/address")
    assert "planted" not in str(caught.value)
    wire.close()
    started.listener.close()


@pytest.mark.parametrize("transport", ["api", "rest"])
def test_a_slow_router_is_given_up(tmp_path, transport: str) -> None:
    calls: list[int] = []

    def answer(_data: bytes) -> bytes:
        calls.append(1)
        if transport == "api" and len(calls) == 1:
            return sentence(["!done"])
        time.sleep(2)
        return b""

    started = _Server(tmp_path, answer)
    with pytest.raises(Lost) as caught:
        _reaches(
            _router(started, transport, 1, fingerprint=started.fingerprint),
        )
    assert caught.value.code == "read_timeout"
    started.listener.close()


@pytest.mark.parametrize("transport", ["api", "rest"])
def test_a_failed_tls_connection_is_never_retried_in_the_clear(transport: str) -> None:
    """The peer speaks no TLS. Nothing but the handshake may reach it, once."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    seen: list[bytes] = []

    def serve() -> None:
        while True:
            try:
                conn, _ = listener.accept()
            except OSError:
                return
            with conn:
                seen.append(conn.recv(65536))
                conn.sendall(b"not a tls server\r\n")

    threading.Thread(target=serve, daemon=True).start()

    class _At:
        port = listener.getsockname()[1]

    with pytest.raises(NotSent) as caught:
        _reaches(_router(_At, transport, fingerprint="0" * 64))
    time.sleep(0.3)
    listener.close()
    assert caught.value.code == "tls_failed"
    assert len(seen) == 1 and seen[0][:1] == b"\x16"  # a TLS handshake record
    assert PASSWORD.encode() not in seen[0]


class _Identity:
    def __init__(self, tables: dict[str, list[dict[str, str]]]) -> None:
        self.tables, self.closed = tables, False

    def rows(self, path: str, where=None) -> list[dict[str, str]]:
        return self.tables.get(path, [])

    def close(self) -> None:
        self.closed = True


@pytest.mark.parametrize(
    "tables",
    [
        {"/system/routerboard": [{"serial-number": "unit-a"}]},
        {"/system/license": [{"system-id": "unit-a"}]},
    ],
)
def test_the_configured_router_answers(tables) -> None:
    class _At:
        port = 1

    wanted = replace(_router(_At, "api"), serial_number="unit-a")
    identify(_Identity(tables), wanted)
    other = _Identity(tables)
    with pytest.raises(NotSent) as caught:
        identify(other, replace(wanted, serial_number="unit-b"))
    assert caught.value.code == "router_identity_mismatch" and other.closed
    assert "unit-" not in str(caught.value)
