"""The server's own key (made here, never leaves), and the signed byte formats."""

from __future__ import annotations

import base64
import hashlib
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

from .files import private_dir, write_private
from .refusal import Refusal

ORDER_DOMAIN = b"dotmac.deployment-order/v1\n"
REQUEST_DOMAIN = b"dotmac.agent-request/v1\n"


def b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode("ascii")


def _fresh() -> bytes:
    return Ed25519PrivateKey.generate().private_bytes(
        Encoding.Raw, PrivateFormat.Raw, NoEncryption()
    )


def fingerprint(public: bytes) -> str:
    """What the control plane's screen shows for its order key, in full."""
    return "sha256:" + hashlib.sha256(public).hexdigest()


class ServerKey:
    def __init__(self, folder: Path, *, create: bool = False) -> None:
        """Only adding the server makes a key; a missing one is never replaced."""
        self.path = private_dir(folder) / "server.key"
        if not self.path.exists():
            if not create:
                raise Refusal("server_key_missing")
            write_private(self.path, _fresh())
        raw = self.path.read_bytes()
        if len(raw) != 32:
            raise Refusal("server_key_invalid")
        self._key = Ed25519PrivateKey.from_private_bytes(raw)

    @classmethod
    def unsaved(cls, folder: Path) -> ServerKey:
        """A new key that replaces the old one only once `save` is called."""
        made = cls.__new__(cls)
        made.path = private_dir(folder) / "server.key"
        made._key = Ed25519PrivateKey.from_private_bytes(_fresh())
        return made

    def save(self) -> None:
        write_private(
            self.path,
            self._key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption()),
        )

    @property
    def public(self) -> bytes:
        return self._key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)

    def headers(
        self, server_id: str, method: str, path: str, at: int, body: bytes
    ) -> dict[str, str]:
        signed = REQUEST_DOMAIN + "\n".join(
            (method, path, str(at), hashlib.sha256(body).hexdigest())
        ).encode("ascii")
        return {
            "X-Dotmac-Server": server_id,
            "X-Dotmac-Time": str(at),
            "X-Dotmac-Signature": b64(self._key.sign(signed)),
        }


def verified(keys: tuple[bytes, ...], payload: bytes, signature: bytes) -> bytes | None:
    """The order key that signed it."""
    for key in keys:
        try:
            Ed25519PublicKey.from_public_bytes(key).verify(
                signature, ORDER_DOMAIN + payload
            )
            return key
        except InvalidSignature:
            continue
    return None
