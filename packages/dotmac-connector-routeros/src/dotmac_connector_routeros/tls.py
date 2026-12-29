"""Open the socket and prove who answered before anything is sent.

A certificate is accepted in exactly two ways: it verifies against a trusted
authority (the system's, or the one configured) for the configured name, or its
SHA-256 fingerprint equals the pinned one. There is no third way, and no switch
that turns checking off. Plain TCP exists only when ``tls`` is configured false,
and only towards a private address.
"""

from __future__ import annotations

import hashlib
import hmac
import socket
import ssl
from dataclasses import dataclass

from dotmac_connector_routeros.errors import NotSent


@dataclass(frozen=True, slots=True)
class Trust:
    tls: bool
    fingerprint: str | None = None  # 64 lower-case hex digits
    ca_pem: str | None = None
    server_name: str | None = None


def normalise_fingerprint(text: str) -> str:
    value = text.replace(":", "").replace(" ", "").lower()
    if len(value) != 64 or any(c not in "0123456789abcdef" for c in value):
        raise ValueError("a certificate fingerprint is 64 hex digits (SHA-256)")
    return value


def _context(trust: Trust) -> ssl.SSLContext:
    if trust.fingerprint is None:
        context = ssl.create_default_context()
        if trust.ca_pem:
            context.load_verify_locations(cadata=trust.ca_pem)
    else:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE  # replaced by the pin, checked below
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    return context


def open_socket(
    address: str,
    port: int,
    trust: Trust,
    *,
    connect_timeout: float,
    read_timeout: float,
) -> socket.socket:
    try:
        sock = socket.create_connection((address, port), timeout=connect_timeout)
    except TimeoutError:
        raise NotSent("connect_timeout") from None
    except OSError:
        raise NotSent("connect_failed") from None
    try:
        if trust.tls:
            sock = _context(trust).wrap_socket(
                sock, server_hostname=trust.server_name or address
            )
            if trust.fingerprint is not None:
                der = sock.getpeercert(binary_form=True) or b""
                seen = hashlib.sha256(der).hexdigest()
                if not hmac.compare_digest(seen, trust.fingerprint):
                    raise NotSent("certificate_mismatch")
        sock.settimeout(read_timeout)
    except NotSent:
        sock.close()
        raise
    except ssl.SSLCertVerificationError:
        sock.close()
        raise NotSent("certificate_untrusted") from None
    except (OSError, ValueError):
        sock.close()
        raise NotSent("tls_failed") from None
    return sock


__all__ = ["Trust", "normalise_fingerprint", "open_socket"]
