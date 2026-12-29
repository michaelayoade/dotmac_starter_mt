"""`dotmac_kernel._hpke` is RFC 9180, shown by the RFC's own vector (A.2.1:
DHKEM(X25519, HKDF-SHA256), HKDF-SHA256, ChaCha20Poly1305, base mode, seq 0).
These keys are PUBLISHED test values and protect nothing."""

from __future__ import annotations

import pytest
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from dotmac_kernel import _hpke

INFO = bytes.fromhex("4f6465206f6e2061204772656369616e2055726e")
PT = bytes.fromhex("4265617574792069732074727574682c20747275746820626561757479")
AAD = bytes.fromhex("436f756e742d30")
SK_E = bytes.fromhex("f4ec9b33b792c372c1d2c2063507b684ef925b8c75a42dbcbf57d63ccd381600")
SK_R = bytes.fromhex("8057991eef8f1f1af18f4a9491d16a1ce333f695d4db8e38da75975c4478e0fb")
PK_R = bytes.fromhex("4310ee97d88cc1f088a5576c77ab0cf5c3ac797f3d95139c6c84b5429c59662a")
ENC = bytes.fromhex("1afa08d3dec047a643885163f1180476fa7ddb54c6a8029ea33f95796bf2ac4a")
CT = bytes.fromhex(
    "1c5250d8034ec2b784ba2cfd69dbdb8af406cfe3ff938e131f0def8c8b60b4db"
    "21993c62ce81883d2dd1b51a28"
)


def test_seal_reproduces_the_published_ciphertext() -> None:
    sender = X25519PrivateKey.from_private_bytes(SK_E)
    box = _hpke.seal(PK_R, info=INFO, aad=AAD, plaintext=PT, ephemeral=sender)
    assert box == ENC + CT


def test_open_reads_the_published_ciphertext() -> None:
    assert _hpke.open_(SK_R, ENC + CT, info=INFO, aad=AAD) == PT


@pytest.mark.parametrize(
    ("box", "info", "aad"),
    [
        (ENC + CT, INFO, b"Count-1"),
        (ENC + CT, b"other", AAD),
        (ENC + CT[:-1] + bytes([CT[-1] ^ 1]), INFO, AAD),
        (ENC[:16], INFO, AAD),
        (bytes(32) + CT, INFO, AAD),  # a low-order sender point
    ],
)
def test_open_refuses_anything_else(box: bytes, info: bytes, aad: bytes) -> None:
    with pytest.raises(_hpke.HpkeError):
        _hpke.open_(SK_R, box, info=info, aad=aad)
