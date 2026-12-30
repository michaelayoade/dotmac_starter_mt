"""A server's proof, and that the web side holds nothing that signs."""

from __future__ import annotations

import base64

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from dotmac_deployment_control import DeployHost, stored


def test_a_proof_holds_only_for_its_key_and_message() -> None:
    key = Ed25519PrivateKey.generate()
    public = base64.b64encode(
        key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    ).decode()
    proof = base64.b64encode(key.sign(b"message")).decode()
    assert stored.proves(public, b"message", proof)
    assert not stored.proves(public, b"other", proof)
    assert not stored.proves(public, b"message", "not base64")


def test_the_web_side_has_no_way_to_sign() -> None:
    assert not hasattr(DeployHost(), "order_seal")
    assert not hasattr(stored, "new_order_key")
