"""``checked_get`` against a real socket: who is connected to, and for how long.

The address check refuses this machine, so ``connect`` is the seam: it records
the address it was asked for and connects to a server here. All data is made up.
"""

from __future__ import annotations

import socket
import ssl
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from dotmac_integration.checked_connection import CheckedConnectionError, checked_get
from dotmac_integration.spi import NetworkTarget

ADDRESS = "127.0.0.1"  # plain HTTP goes to this computer only
TARGETS = (NetworkTarget("127.0.0.0/8", "tcp", 443, 443),)
REMOTE = (NetworkTarget("192.0.2.0/24", "tcp", 443, 443),)  # documentation range


def _answer(body: bytes = b"ok", status: str = "200 OK", *extra: str) -> bytes:
    head = [f"HTTP/1.1 {status}", f"Content-Length: {len(body)}", *extra]
    return "\r\n".join(head).encode() + b"\r\n\r\n" + body


@contextmanager
def _server(
    *chunks: bytes, pause: float = 0.0, tls: ssl.SSLContext | None = None
) -> Iterator[dict]:
    """One connection: read the request, send the chunks, ``pause`` before each."""
    listener = socket.create_server(("127.0.0.1", 0))
    seen: dict = {"asked": [], "request": b""}
    done = threading.Event()

    def serve() -> None:
        try:
            conn, _ = listener.accept()
            if tls is not None:
                conn = tls.wrap_socket(conn, server_side=True)
            with conn:
                seen["request"] = conn.recv(65536)
                for chunk in chunks:
                    if done.wait(pause):
                        return
                    conn.sendall(chunk)
        except OSError:
            pass

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()

    def connect(address, timeout):
        seen["asked"].append(address)
        return socket.create_connection(listener.getsockname(), timeout)

    seen["connect"] = connect
    try:
        yield seen
    finally:
        done.set()
        listener.close()
        thread.join(5)


def _resolves(*addresses: str):
    def resolve(host, port, **_):
        return [(2, 1, 6, "", (address, port)) for address in addresses]

    return resolve


def _get(server, host=ADDRESS, **changes):
    values = {
        "path": "/things?limit=2",
        "headers": {"X-Api-Key": "made-up-key"},
        "tls": False,
        "this_computer": True,
        "timeout": 5.0,
        "max_bytes": 1024,
        "connect": server["connect"],
        "resolve": _resolves(ADDRESS),
    }
    values.update(changes)
    targets = values.pop("targets", TARGETS)
    return checked_get(targets, host, 443, **values)


def _refused(server, **changes) -> tuple[str, bool]:
    with pytest.raises(CheckedConnectionError) as caught:
        _get(server, **changes)
    assert caught.value.__cause__ is None
    assert "made-up-key" not in str(caught.value)
    return caught.value.code, caught.value.retryable


def test_the_request_goes_to_the_checked_address_and_names_the_host() -> None:
    with _server(_answer(b"page")) as server:
        response = _get(server, host="feed.example")

    assert (response.status, response.body) == (200, b"page")
    assert server["asked"] == [(ADDRESS, 443)]
    assert server["request"].startswith(b"GET /things?limit=2 HTTP/1.1\r\n")
    assert b"Host: feed.example:443\r\n" in server["request"]


@pytest.mark.parametrize(
    "addresses", [("198.51.100.1",), ("192.0.2.10", "198.51.100.1"), ("127.0.0.1",)]
)
def test_nothing_is_opened_to_an_address_outside_the_targets(addresses) -> None:
    with _server() as server:
        found = _refused(
            server,
            host="feed.example",
            resolve=_resolves(*addresses),
            targets=REMOTE,
            tls=True,
            this_computer=False,
        )

    assert found == ("target_refused", False)
    assert server["asked"] == []


def test_plain_http_is_refused_for_a_public_address() -> None:
    targets = (NetworkTarget("100.64.0.0/24", "tcp", 443, 443),)
    with _server() as server, pytest.raises(CheckedConnectionError) as caught:
        checked_get(
            targets,
            "100.64.0.1",
            443,
            path="/",
            headers={},
            tls=False,
            timeout=5,
            max_bytes=10,
            connect=server["connect"],
            resolve=_resolves("100.64.0.1"),
        )
    assert caught.value.code == "target_refused" and server["asked"] == []


@pytest.mark.parametrize("address", ["127.0.0.1", "192.0.2.10"])
@pytest.mark.parametrize("tls", [False, True])
def test_plain_http_and_this_computer_only_go_together(address, tls) -> None:
    with _server() as server:
        found = _refused(
            server,
            host=address,
            resolve=_resolves(address),
            targets=(*TARGETS, *REMOTE),
            tls=tls,
            this_computer=tls,
        )

    assert found == ("target_refused", False)
    assert server["asked"] == []


def test_a_redirect_is_returned_and_not_followed() -> None:
    moved = _answer(b"away", "302 Found", "Location: http://192.0.2.99/")
    with _server(moved) as server:
        response = _get(server)

    assert (response.status, response.body) == (302, b"")
    assert server["asked"] == [(ADDRESS, 443)]


@pytest.mark.parametrize("part", ["headers", "body"])
def test_one_time_limit_covers_a_slow_answer(part) -> None:
    whole = _answer(b"x" * 200)
    cut = 0 if part == "headers" else whole.index(b"x")
    drip = [whole[:cut], *(bytes([b]) for b in whole[cut:])]
    with _server(*drip, pause=0.2) as server:
        started = time.monotonic()
        found = _refused(server, timeout=0.6)
        took = time.monotonic() - started

    assert found == ("timeout", True)
    assert took < 1.5


def test_the_time_limit_covers_the_name_lookup() -> None:
    release = threading.Event()

    def slow(host, port, **_):
        release.wait(30)
        return []

    with _server() as server:
        started = time.monotonic()
        found = _refused(server, host="feed.example", resolve=slow, timeout=0.3)
        took = time.monotonic() - started
    release.set()

    assert found == ("timeout", True) and took < 1.5
    assert server["asked"] == []


def test_a_name_that_does_not_resolve_is_retryable() -> None:
    with _server() as server:
        found = _refused(server, host="feed.example", resolve=_resolves())
    assert found == ("name_not_resolved", True)


def test_an_answer_over_the_maximum_is_refused() -> None:
    with _server(_answer(b"x" * 2000)) as server:
        assert _refused(server) == ("answer_too_large", False)


def test_an_answer_cut_short_is_retryable() -> None:
    with _server(_answer(b"x" * 100)[:-50]) as server:
        assert _refused(server) == ("connection_failed", True)


def test_a_header_the_library_refuses_is_not_quoted() -> None:
    with _server() as server:
        found = _refused(server, headers={"X-Api-Key": "made-up-key\r\nX: 1"})
    assert found == ("config_invalid", False)


# ── The certificate ─────────────────────────────────────────────────────────


def _certificate(name: str, signer=None):
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    issuer_name, issuer_key = (subject, key) if signer is None else signer
    now = datetime.now(UTC)
    builder = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(
            x509.BasicConstraints(ca=signer is None, path_length=None), critical=True
        )
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
            critical=False,
        )
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()),
            critical=False,
        )
    )
    if signer is None:
        builder = builder.add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_cert_sign=True,
                crl_sign=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
    else:
        builder = builder.add_extension(
            x509.SubjectAlternativeName([x509.DNSName(name)]), critical=False
        )
    return builder.sign(issuer_key, hashes.SHA256()), key


@pytest.fixture(scope="module")
def certificates(tmp_path_factory) -> tuple[str, ssl.SSLContext]:
    """A made-up authority, and a server that holds ``feed.example``."""
    authority, authority_key = _certificate("made-up authority")
    leaf, leaf_key = _certificate("feed.example", (authority.subject, authority_key))
    where = tmp_path_factory.mktemp("tls") / "server.pem"
    where.write_bytes(
        leaf.public_bytes(serialization.Encoding.PEM)
        + leaf_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(where)
    return authority.public_bytes(serialization.Encoding.PEM).decode(), context


#: A server elsewhere, the only kind that is spoken to over TLS.
ELSEWHERE = {
    "tls": True,
    "this_computer": False,
    "targets": REMOTE,
    "resolve": _resolves("192.0.2.10"),
}


def test_the_certificate_is_checked_against_the_name(certificates) -> None:
    ca, context = certificates
    with _server(_answer(), tls=context) as server:
        response = _get(server, host="feed.example", ca_certificate=ca, **ELSEWHERE)
    assert response.body == b"ok"

    with _server(_answer(), tls=context) as server:
        response = _get(
            server,
            host="192.0.2.10",
            ca_certificate=ca,
            server_name="feed.example",
            **ELSEWHERE,
        )
    assert response.body == b"ok"


@pytest.mark.parametrize(
    ("host", "trusted"), [("other.example", True), ("feed.example", False)]
)
def test_a_wrong_or_unknown_certificate_is_not_retried(
    certificates, host, trusted
) -> None:
    ca, context = certificates
    with _server(_answer(), tls=context) as server:
        found = _refused(
            server, host=host, ca_certificate=ca if trusted else None, **ELSEWHERE
        )
    assert found == ("certificate_refused", False)
    assert server["request"] == b""
