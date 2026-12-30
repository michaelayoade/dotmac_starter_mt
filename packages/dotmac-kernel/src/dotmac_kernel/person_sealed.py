"""A secret the WEB process must open, bound to one person and one purpose.

For a second-step code secret and the like; provider credentials use
`settings_crypto.seal_secret`, which web cannot open.

    stored = seal_person_secret(secret, purpose="second_factor.totp",
                                plane="tenant", subject_id=person,
                                organisation_id=org)
    open_person_secret(stored, ...the same four...)

Any different value of the four refuses. ChaCha20-Poly1305 under a key derived
from the app's settings key, which web holds; a broken-into web process can
therefore open these. There is no fallback without an app key.

The owning table names its column `sealed_value`, attaches the `app_key_guard`
trigger in its migration, and registers an `app_keys.SealedStore` whose rewrite
calls `reseal_person_secret`; `dotmac-app-key retire` then counts its rows.
"""

from __future__ import annotations

import base64
import json
import os
from uuid import UUID

from dotmac_kernel import settings_crypto

_MARK = "p1."


class PersonSecretError(RuntimeError):
    """Cannot be written or opened. Never a default instead."""


def _place(
    key_id: str,
    purpose: str,
    plane: str,
    subject_id: UUID,
    organisation_id: UUID | None,
) -> bytes:
    if not purpose or not plane:
        raise PersonSecretError("purpose and plane are required")
    return json.dumps(
        [
            "person",
            key_id,
            purpose,
            plane,
            str(UUID(str(subject_id))),
            None if organisation_id is None else str(UUID(str(organisation_id))),
        ]
    ).encode()


def seal_person_secret(
    plaintext: str,
    *,
    purpose: str,
    plane: str,
    subject_id: UUID,
    organisation_id: UUID | None,
) -> str:
    """`organisation_id=None` only for a subject that belongs to none."""
    from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

    active = next((k for k in settings_crypto._app_keys if k.active), None)
    if active is None:
        raise PersonSecretError("cannot store a secret: no app key is installed")
    if not plaintext:
        raise PersonSecretError("cannot seal an empty value")
    nonce = os.urandom(12)
    box = ChaCha20Poly1305(
        settings_crypto._subkey(active.settings_key, "person-secret")
    ).encrypt(
        nonce,
        plaintext.encode(),
        _place(active.key_id, purpose, plane, subject_id, organisation_id),
    )
    body = base64.urlsafe_b64encode(nonce + box).decode()
    return f"{settings_crypto.SEALED_PREFIX}{active.key_id}:{_MARK}{body}"


def open_person_secret(
    value: str,
    *,
    purpose: str,
    plane: str,
    subject_id: UUID,
    organisation_id: UUID | None,
) -> str:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

    key_id = settings_crypto.sealed_key_id(value)
    key = next((k for k in settings_crypto._app_keys if k.key_id == key_id), None)
    body = value.rsplit(":", 1)[-1]
    if key is None or not body.startswith(_MARK):
        raise PersonSecretError("not a person secret under an installed app key")
    place = _place(key.key_id, purpose, plane, subject_id, organisation_id)
    try:
        raw = base64.urlsafe_b64decode(body[len(_MARK) :])
        return (
            ChaCha20Poly1305(settings_crypto._subkey(key.settings_key, "person-secret"))
            .decrypt(raw[:12], raw[12:], place)
            .decode()
        )
    except (InvalidTag, ValueError):
        raise PersonSecretError(
            "the value does not open for this person, plane and purpose"
        ) from None


def reseal_person_secret(
    value: str,
    *,
    purpose: str,
    plane: str,
    subject_id: UUID,
    organisation_id: UUID | None,
) -> str:
    """The same secret under the active key, for a table's `rewrite`."""
    who = {
        "purpose": purpose,
        "plane": plane,
        "subject_id": subject_id,
        "organisation_id": organisation_id,
    }
    return seal_person_secret(open_person_secret(value, **who), **who)  # type: ignore[arg-type]


__all__ = [
    "PersonSecretError",
    "open_person_secret",
    "reseal_person_secret",
    "seal_person_secret",
]
