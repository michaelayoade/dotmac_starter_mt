"""A key that only the signer process can use.

The private half is made by the signer and sealed under the signing key, which
lies in a folder of its own that only the signer mounts (``app_keys``). The web
app and the job runner hold neither: they cannot open it, and cannot put
another in its place. They read the public half alone.
"""

from __future__ import annotations

import base64
import json
import secrets
import uuid
from dataclasses import dataclass
from typing import Final

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)
from sqlalchemy.orm import Session

from dotmac_kernel import platform_second_factor, settings_crypto
from dotmac_kernel.models_platform import PlatformAdmin
from dotmac_kernel.settings_resolver import SettingSpec, resolve, upsert_by_key

_NOBODY: Final = uuid.UUID(int=0)
#: Outside the forms the database guards as app-key values: ``app_keys`` counts
#: and discards these itself.
PREFIX: Final = "sealed:signing:v1:"
_KEYS: dict[str, bytes] = {}
_ACTIVE: list[str] = []


def install(keys: dict[str, bytes], active: str) -> None:
    """What ``app_keys.start_check`` read from the signing folder; empty for
    every program that is not the signer."""
    _KEYS.clear()
    _ACTIVE.clear()
    if keys:
        _KEYS.update(keys)
        _ACTIVE.append(active)


class SigningKeyError(RuntimeError):
    """A signing key cannot be sealed or opened here. Never another instead."""


def public_bytes(private: Ed25519PrivateKey) -> bytes:
    return private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)


@dataclass(frozen=True, slots=True)
class SealedSigningKey:
    """``purpose`` is bound into the seal: one key cannot stand in for another."""

    purpose: str
    private: SettingSpec[str]
    public: SettingSpec[str]

    def _old_context(self) -> settings_crypto.SealContext:
        return settings_crypto.SealContext(
            organisation_id=_NOBODY,
            connection_id=uuid.uuid5(_NOBODY, self.purpose),
            name=self.private.key,
            allowed_hosts=("signer",),
            port=443,
            mode="sign",
        )

    def _bound(self, key_id: str) -> bytes:
        return json.dumps([self.purpose, self.private.key, key_id]).encode()

    def _seal(self, raw: bytes) -> str:
        from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

        if not _ACTIVE:
            raise SigningKeyError("this process holds no signing key: not the signer")
        key_id, nonce = _ACTIVE[0], secrets.token_bytes(12)
        box = ChaCha20Poly1305(_KEYS[key_id]).encrypt(nonce, raw, self._bound(key_id))
        return f"{PREFIX}{key_id}:{base64.b64encode(nonce + box).decode()}"

    def _open(self, stored: str) -> bytes:
        from cryptography.exceptions import InvalidTag
        from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

        if not stored.startswith(PREFIX):
            raise SigningKeyError(
                f"{self.purpose} is not sealed under the signing key: run the "
                "signer once with --reseal"
            )
        key_id, _, text = stored[len(PREFIX) :].partition(":")
        if key_id not in _KEYS:
            raise SigningKeyError(f"{self.purpose}: no signing key {key_id!r} here")
        box = base64.b64decode(text)
        try:
            return ChaCha20Poly1305(_KEYS[key_id]).decrypt(
                box[:12], box[12:], self._bound(key_id)
            )
        except InvalidTag:
            raise SigningKeyError(f"{self.purpose} does not open") from None

    def _checked(self, db: Session, raw: bytes) -> Ed25519PrivateKey:
        key = Ed25519PrivateKey.from_private_bytes(raw)
        said = str(resolve(db, self.public, tenant_id=None))
        if base64.b64decode(said) != public_bytes(key):
            raise SigningKeyError(f"the public key of {self.purpose} is not this key's")
        return key

    def _put(self, db: Session, spec: SettingSpec[str], value: str) -> None:
        upsert_by_key(db, spec.domain, spec.key, value, tenant_id=None)

    def ensure(self, db: Session) -> bool:
        """Make the key if there is none. Never over one that is there: others
        already trust it. One sealed under a rotated signing key is sealed
        under the active one."""
        stored = str(resolve(db, self.private, tenant_id=None) or "")
        if stored:
            if stored.startswith(PREFIX):
                self.reseal(db)
            return False
        made = Ed25519PrivateKey.generate()
        raw = made.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
        self._put(db, self.private, self._seal(raw))
        self._put(db, self.public, base64.b64encode(public_bytes(made)).decode())
        return True

    def reseal(self, db: Session) -> bool:
        """Seal the key that is there under the active signing key. The new form
        is opened and compared before it takes the old one's place; the caller
        commits, so a failure leaves the old one. The old app-key form needs the
        worker's private half (``start_check("reseal")``)."""
        stored = str(resolve(db, self.private, tenant_id=None) or "")
        if not stored or (_ACTIVE and stored.startswith(f"{PREFIX}{_ACTIVE[0]}:")):
            return False
        if stored.startswith(PREFIX):
            raw = self._open(stored)
        else:
            raw = base64.b64decode(
                settings_crypto.open_secret(stored, self._old_context())
            )
        self._checked(db, raw)
        sealed = self._seal(raw)
        if self._open(sealed) != raw:
            raise SigningKeyError(f"{self.purpose}: the new seal did not read back")
        self._put(db, self.private, sealed)
        db.flush()
        if self._open(str(resolve(db, self.private, tenant_id=None))) != raw:
            raise SigningKeyError(f"{self.purpose}: the stored seal did not read back")
        return True

    def load(self, db: Session) -> Ed25519PrivateKey:
        """Signer only."""
        return self._checked(
            db, self._open(str(resolve(db, self.private, tenant_id=None)))
        )


def approver_problem(db: Session, approver: str | None) -> str | None:
    """Why ``platform-admin:<id>`` is not someone who may approve, or None."""
    try:
        admin = db.get(
            PlatformAdmin,
            uuid.UUID((approver or "").removeprefix("platform-admin:")),
        )
    except ValueError:
        return "no operator approved it"
    if admin is None or not admin.is_active:
        return "its approver is not an active operator"
    if not platform_second_factor.enrolled(db, admin.id):
        return "its approver has no second step"
    return None


__all__ = [
    "PREFIX",
    "SealedSigningKey",
    "SigningKeyError",
    "approver_problem",
    "install",
    "public_bytes",
]
