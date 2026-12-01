"""Regenerate `target_api_v3_PLACEHOLDER.json` (PLACEHOLDER; see README.md).

Deterministic: Ed25519 seeds are derived from fixed strings. Documentation values only.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from dotmac_deploy_agent.canon import canonical_json
from dotmac_deploy_agent.dispatch import fingerprint_of
from dotmac_deploy_agent.wire import encode_b64url

import tests.unit.deploy_agent_support as support

OUT = Path(__file__).with_name("target_api_v3_PLACEHOLDER.json")


def seeded(label: str) -> Ed25519PrivateKey:
    return Ed25519PrivateKey.from_private_bytes(
        hashlib.sha256(f"placeholder-ab9c:{label}".encode()).digest()
    )


def identity(key: Ed25519PrivateKey, *, purpose: str, key_id: str) -> dict[str, str]:
    raw = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return {
        "schema": "PlatformCpPublicVerificationIdentity.v1",
        "key_id": key_id,
        "algorithm": "ed25519",
        "purpose": purpose,
        "public_key_b64url": encode_b64url(raw),
        "public_key_fingerprint": fingerprint_of(raw),
    }


def build() -> dict[str, object]:
    dispatch_key, auth_key = seeded("dispatch"), seeded("authorization")
    support.DISPATCH_KEY, support.AUTH_KEY = dispatch_key, auth_key
    good = support.make_materials()
    cases: list[dict[str, object]] = [
        {"name": "ok", "expect": "accept", "materials": good}
    ]

    def case(name: str, expect: str, **kw: object) -> None:
        cases.append(
            {"name": name, "expect": expect, "materials": support.make_materials(**kw)}
        )

    case("authorization_absent_v1", "authorization_absent", authorization=False)
    case("auth_id_not_the_dispatchs", "authorization_binding_mismatch",
         statement={"authorization_id": "auth-other"})  # fmt: skip
    case("envelope_digest_not_the_dispatchs", "authorization_binding_mismatch",
         statement={"authorization_envelope_digest": "sha256:" + "9" * 64})  # fmt: skip
    case("plan_digest_differs", "authorization_binding_mismatch",
         authorization_fields={"plan_digest": "sha256:" + "9" * 64})  # fmt: skip
    case("operation_differs", "authorization_binding_mismatch",
         authorization_fields={"operation": "rollback"})  # fmt: skip
    case("expires_inside_the_run_budget", "authorization_expired",
         authorization_fields={"expires_at": "2027-01-06T12:30:00Z"})  # fmt: skip
    case("approval_not_standing", "authorization_invalid",
         authorization_fields={"approval_decision_status": "revoked"})  # fmt: skip
    case("signed_by_another_key", "authorization_signature_invalid",
         authorization_fields={"key": seeded("rogue")})  # fmt: skip

    tampered = copy.deepcopy(good)
    tampered["authorization_envelope"]["statement"]["expires_at"] = (
        "2099-01-01T00:00:00Z"  # type: ignore[index]
    )
    cases.append(
        {
            "name": "statement_changed_after_signing",
            "expect": "authorization_signature_invalid",
            "materials": tampered,
        }
    )
    extra = copy.deepcopy(good)
    extra["authorization_envelope"]["statement"]["extra"] = "x"  # type: ignore[index]
    cases.append(
        {
            "name": "extra_statement_field",
            "expect": "authorization_invalid",
            "materials": extra,
        }
    )

    return {
        "PLACEHOLDER": "NOT Control a19 vectors; see README.md in this directory",
        "schema": "ab9c-placeholder/1",
        "materials_schema": "dotmac.deploy_target_materials/2",
        "now": "2027-01-06T12:00:00Z",
        "identities": {
            "dispatch": identity(
                dispatch_key,
                purpose="deployment_dispatch",
                key_id=support.DISPATCH_KEY_ID,
            ),
            "authorization": identity(
                auth_key, purpose="deployment_authorization", key_id=support.AUTH_KEY_ID
            ),
        },
        "cases": cases,
    }


def main() -> None:
    OUT.write_text(json.dumps(build(), indent=1, sort_keys=True) + "\n")
    _ = canonical_json  # the agent's canonical form is what signs


if __name__ == "__main__":
    main()
