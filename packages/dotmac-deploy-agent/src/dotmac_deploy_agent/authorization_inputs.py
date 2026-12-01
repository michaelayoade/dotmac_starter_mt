"""AB9-A: receive, verify and write Foundation's `--authorization` pair.

Foundation's `deploy --execute` reads ONE file holding exactly
`{"authorization_material": <AuthorizationEnvelopeV2>, "dispatch_material":
<DispatchEnvelopeV1>}`. Nothing wrote it on the agent path. Control a19's target-API
materials (`dotmac.deploy_target_materials/2`) now carry the rollout's authorization
envelope beside the signed dispatch; this module is the agent's side of that contract.

`prepare` (before any lease, transfer, mint or `executed.record`) proves, from
public, signed values only:

* the envelope is the closed `AuthorizationEnvelopeV2` shape, purpose
  `deployment_authorization`, Ed25519 under the enrolment-pinned
  `AUTHORIZATION_VERIFICATION_IDENTITY` (the same file the bindings are given);
* `sha256(canonical(envelope))` is the `authorization_envelope_digest` the
  Control-signed dispatch statement names, and the authorization ids, signer and
  Control version in that statement are the envelope's;
* every term the dispatch repeats (plan, descriptor, execution plan, target, release,
  rollout, operation, sequence, images) equals the authorization's, and the plan
  digest equals the snapshot's;
* the approval still stands, the dispatch falls inside the authorization's lifetime,
  and the authorization outlives `now` plus the run budget.

`install` (after `params.env`, before `executed.record`) writes the pair atomically,
0400, at the one `--authorization` path of the root-owned `foundation_argv`. It is
removed after the run. Foundation's `authorize_v3` and the CP attester re-verify
everything; this is the earlier, cheaper refusal.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Final, cast

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from .canon import DIGEST, canonical_json, digest
from .config import AgentConfig
from .dispatch import read_identity
from .files import ensure_private_dir, require_private_dir, write_private
from .foundation_argv import foundation_inputs
from .materials import Materials
from .refusal import Refusal
from .wire import decode_b64url

PURPOSE: Final = "deployment_authorization"
SCHEMA: Final = "dotmac.deployment-authorization"
VERSION: Final = 2
SKEW: Final = timedelta(seconds=60)
STANDING: Final = frozenset({"granted", "approval_exempt"})
STATEMENT_KEYS: Final = frozenset(
    {
        "schema", "version", "purpose", "authorization_id", "execution_sequence",
        "rollout_ref", "plan_id", "target_id", "target_ref", "product_code",
        "environment", "operation", "release_ref", "authorized_images",
        "plan_digest", "descriptor_digest", "execution_plan_digest",
        "approval_policy_code", "approval_policy_version", "approval_decision_ref",
        "approval_decision_status", "approved_at", "issued_at", "expires_at",
        "control_version", "key_id", "algorithm", "public_key_fingerprint",
    }
)  # fmt: skip
#: authorization statement field -> dispatch statement field it must equal.
_JOIN_TO_DISPATCH: Final = (
    ("authorization_id", "authorization_id"),
    ("plan_id", "authorization_plan_id"),
    ("control_version", "authorization_control_version"),
    ("key_id", "authorization_key_id"),
    ("public_key_fingerprint", "authorization_public_key_fingerprint"),
)
_SAME_IN_BOTH: Final = (
    "execution_sequence", "rollout_ref", "target_id", "target_ref", "product_code",
    "environment", "operation", "release_ref", "authorized_images", "plan_digest",
    "descriptor_digest", "execution_plan_digest",
)  # fmt: skip


@dataclass(frozen=True)
class AuthorizationPair:
    """The verified pair, in memory. Nothing here is a secret (both are public,
    signed documents)."""

    document: bytes
    envelope_digest: str
    authorization_id: str
    expires_at: datetime

    def as_details(self) -> dict[str, object]:
        return {
            "authorization_id": self.authorization_id,
            "authorization_envelope_digest": self.envelope_digest,
        }


def _instant(value: object) -> datetime:
    if not isinstance(value, str):
        raise Refusal("authorization_invalid")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise Refusal("authorization_invalid") from None
    if parsed.tzinfo is None:
        raise Refusal("authorization_invalid")
    return parsed.astimezone(UTC)


def prepare(
    config: AgentConfig,
    materials: Materials,
    *,
    store_now: datetime,
    root_uid: int = 0,
) -> AuthorizationPair:
    """Verify the authorization the materials carried. Writes nothing."""
    envelope = materials.authorization_envelope
    if envelope is None:
        raise Refusal("authorization_absent")
    if set(envelope) != {"statement", "signature"}:
        raise Refusal("authorization_invalid")
    statement = envelope["statement"]
    if not isinstance(statement, dict) or set(statement) != STATEMENT_KEYS:
        raise Refusal("authorization_invalid")
    if (
        statement["schema"] != SCHEMA
        or statement["version"] != VERSION
        or type(statement["version"]) is not int
        or statement["purpose"] != PURPOSE
    ):
        raise Refusal("authorization_invalid")
    signature = decode_b64url(envelope["signature"], length=64)
    if signature is None:
        raise Refusal("authorization_signature_invalid")
    identity = read_identity(
        Path(dict(config.bindings_env)["AUTHORIZATION_VERIFICATION_IDENTITY"]),
        owner_uid=root_uid,
        purpose=PURPOSE,
        code="authorization_invalid",
    )
    # Control's `key_reuse` vector: the authorization key and the dispatch key are
    # different keys (equal public keys are refused).
    dispatch_identity = read_identity(
        config.dispatch_identity_path, owner_uid=root_uid, code="authorization_invalid"
    )
    if dispatch_identity.public_key == identity.public_key:
        raise Refusal("authorization_invalid", "key_reuse")
    if (
        statement["key_id"] != identity.key_id
        or statement["algorithm"] != "ed25519"
        or statement["public_key_fingerprint"] != identity.fingerprint
    ):
        raise Refusal("authorization_signature_invalid")
    try:
        Ed25519PublicKey.from_public_bytes(identity.public_key).verify(
            signature, canonical_json(statement)
        )
    except (InvalidSignature, ValueError):
        raise Refusal("authorization_signature_invalid") from None

    # The signed dispatch names exactly this authorization.
    dispatch = materials.statement
    envelope_digest = digest(canonical_json(envelope))
    if (
        not DIGEST.fullmatch(envelope_digest)
        or dispatch.get("authorization_envelope_digest") != envelope_digest
    ):
        raise Refusal("authorization_binding_mismatch")
    for auth_key, dispatch_key in _JOIN_TO_DISPATCH:
        if statement[auth_key] != dispatch.get(dispatch_key):
            raise Refusal("authorization_binding_mismatch")
    for key in _SAME_IN_BOTH:
        if statement[key] != dispatch.get(key):
            raise Refusal("authorization_binding_mismatch")
    if (
        statement["plan_digest"] != materials.plan_digest
        or statement["operation"] != materials.operation
        or statement["target_ref"] != config.target_ref
        or statement["product_code"] != config.product
        or statement["environment"] != config.environment
    ):
        raise Refusal("authorization_binding_mismatch")

    if statement["approval_decision_status"] not in STANDING:
        raise Refusal("authorization_invalid")
    issued, expires = (
        _instant(statement["issued_at"]),
        _instant(statement["expires_at"]),
    )
    dispatched = _instant(dispatch.get("issued_at"))
    if expires <= issued or not issued <= dispatched < expires:
        raise Refusal("authorization_binding_mismatch")
    if issued > store_now + SKEW:
        raise Refusal("authorization_invalid")
    budget = timedelta(seconds=config.foundation_timeout_seconds)
    if expires <= store_now + budget:
        raise Refusal("authorization_expired")

    pair = {
        "authorization_material": envelope,
        "dispatch_material": materials.dispatch_envelope,
    }
    document = json.dumps(pair, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return AuthorizationPair(
        document=document,
        envelope_digest=envelope_digest,
        authorization_id=cast("str", statement["authorization_id"]),
        expires_at=expires,
    )


def authorization_path(config: AgentConfig) -> Path:
    return foundation_inputs(config).authorization


def check_target(config: AgentConfig) -> None:
    """Read-only: the `--authorization` parent must be absent-and-creatable or a
    private directory of ours, never a symlink. Called before any lease."""
    path = authorization_path(config)
    if path.parent.exists() or path.parent.is_symlink():
        require_private_dir(path.parent)


def install(config: AgentConfig, pair: AuthorizationPair) -> Path:
    """Write the pair atomically, 0400, at the argv-named path."""
    path = authorization_path(config)
    ensure_private_dir(path.parent)
    write_private(path, pair.document, 0o400)
    return path
