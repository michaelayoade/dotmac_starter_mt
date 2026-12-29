"""HPKE (RFC 9180), base mode, single shot, ONE suite. Private to the kernel.

Suite: DHKEM(X25519, HKDF-SHA256), HKDF-SHA256, ChaCha20-Poly1305.

Every primitive is from `cryptography`; only the RFC's labelled composition is
written here, because the pinned `cryptography` (45) ships no HPKE. It is
checked against the RFC's published vector (appendix A.2.1,
`tests/unit/test_hpke_vectors.py`), so it is that standard or the test fails.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:  # the runtime import is lazy, as in `settings_crypto`
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

_KEM_SUITE = b"KEM\x00\x20"
_SUITE = b"HPKE\x00\x20\x00\x01\x00\x03"
_ENC_BYTES = 32


class HpkeError(ValueError):
    """The box does not open with this key, info and additional data."""


def _extract(suite: bytes, salt: bytes, label: bytes, ikm: bytes) -> bytes:
    from cryptography.hazmat.primitives import hashes, hmac

    mac = hmac.HMAC(salt or bytes(32), hashes.SHA256())
    mac.update(b"HPKE-v1" + suite + label + ikm)
    return mac.finalize()


def _expand(suite: bytes, prk: bytes, label: bytes, info: bytes, size: int) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDFExpand

    labelled = size.to_bytes(2, "big") + b"HPKE-v1" + suite + label + info
    return HKDFExpand(hashes.SHA256(), size, labelled).derive(prk)


def _schedule(dh: bytes, kem_context: bytes, info: bytes) -> tuple[bytes, bytes]:
    """(key, nonce) for message number 0 of a base-mode context."""
    prk = _extract(_KEM_SUITE, b"", b"eae_prk", dh)
    shared = _expand(_KEM_SUITE, prk, b"shared_secret", kem_context, 32)
    context = (
        b"\x00"
        + _extract(_SUITE, b"", b"psk_id_hash", b"")
        + _extract(_SUITE, b"", b"info_hash", info)
    )
    secret = _extract(_SUITE, shared, b"secret", b"")
    return (
        _expand(_SUITE, secret, b"key", context, 32),
        _expand(_SUITE, secret, b"base_nonce", context, 12),
    )


def public_bytes(private: X25519PrivateKey) -> bytes:
    from cryptography.hazmat.primitives import serialization

    return private.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )


def seal(
    recipient_public: bytes,
    *,
    info: bytes,
    aad: bytes,
    plaintext: bytes,
    ephemeral: X25519PrivateKey | None = None,
) -> bytes:
    """`enc || ciphertext`. `ephemeral` exists for the RFC vector test only."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import (
        X25519PrivateKey,
        X25519PublicKey,
    )
    from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

    sender = ephemeral or X25519PrivateKey.generate()
    enc = public_bytes(sender)
    dh = sender.exchange(X25519PublicKey.from_public_bytes(recipient_public))
    key, nonce = _schedule(dh, enc + recipient_public, info)
    return enc + ChaCha20Poly1305(key).encrypt(nonce, plaintext, aad)


def open_(private: bytes, box: bytes, *, info: bytes, aad: bytes) -> bytes:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives.asymmetric.x25519 import (
        X25519PrivateKey,
        X25519PublicKey,
    )
    from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

    recipient = X25519PrivateKey.from_private_bytes(private)
    enc, sealed = box[:_ENC_BYTES], box[_ENC_BYTES:]
    try:
        dh = recipient.exchange(X25519PublicKey.from_public_bytes(enc))
        key, nonce = _schedule(dh, enc + public_bytes(recipient), info)
        return ChaCha20Poly1305(key).decrypt(nonce, sealed, aad)
    except (InvalidTag, ValueError):
        raise HpkeError("the sealed value does not open") from None
