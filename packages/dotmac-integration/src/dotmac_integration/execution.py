"""Execution machinery — inbox, outbox, checkpoints, and one idempotency owner.

Ported from `dotmac_sub`'s integration platform. Each mechanism has exactly ONE
owner here, and a connector plugin may never keep a parallel ledger: a plugin
that tracks its own delivery attempts turns "did this send?" into a question
with two answers and no tiebreak.

## At-most-once execution is the KERNEL's, not this module's

ADR-0014 and hard rule 21 give at-most-once execution exactly one owner:
`dotmac_kernel.idempotency`. This module therefore ADAPTS it — via
`execute_once_platform`, the tenant-free contract, which is the right one
because every row here is platform-plane.

Building a second ledger beside it is the specific failure ADR-0014 records, and
it would be easy to do by accident: `delivery_attempts.idempotency_key` looks
like one. It is not. That column deduplicates ENQUEUE — the same logical effect
queued twice is one row. Whether the effect RUNS at most once is a different
question, answered by the kernel.

## The two dedup/collision distinctions

`receive_verified` treats a repeated `provider_event_id` as a duplicate **only
when the payload digest matches**. A repeat with different content is a provider
identity collision and raises, because silently deduping it discards real data
on the assumption the provider is well behaved. Ported deliberately from Sub,
which got this right.

`enqueue_delivery` applies the same rule to a product's idempotency key. A
replay is the same event type, capability binding and payload digest; changing
any of those is a different effect and raises. The unique insert is savepoint-
contained so the expected concurrent loser never leaks a driver's bound
parameters or poisons the caller's transaction.

## Leases, not optimism, for delivery

A delivery is claimed with `leased_until` before it is attempted. Two
dispatchers without that both call the provider, and no downstream idempotency
fully repairs a provider that has already seen two requests.

Checkpoints use the opposite mechanism — an optimistic `version` — because there
the risk is not a double call but a silently skipped window.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any, Literal, cast
from uuid import UUID

from dotmac_integration.planes import (
    PLATFORM,
    Checkpoint,
    Delivery,
    Receipt,
    bindings,
    checkpoints,
    deliveries,
    owner,
    receipts,
    scope_of,
)
from dotmac_integration.policy import DEFAULT_POLICY, ExecutionPolicy
from dotmac_integration.retry import Outcome, next_state, retry_delay_seconds
from dotmac_integration.secret_refs import validate_config_revision
from dotmac_integration.spi import canonical_digest

if TYPE_CHECKING:  # pragma: no cover - typing only
    from dotmac_integration.capability_registry import CapabilityRegistry

__all__ = [
    "CheckpointConflict",
    "DeliveryEnqueueRaced",
    "DeliveryIdempotencyConflict",
    "ExecutionError",
    "LostClaim",
    "ProviderEventIdentityCollision",
    "ReceiptVerificationOrigin",
    "ReceiptVerificationOriginConflict",
    "receipt_verification_origin",
    "advance_checkpoint",
    "LEASE_EXPIRED_ERROR_CODE",
    "ambiguate_expired_delivery_leases",
    "claim_delivery",
    "claim_receipt",
    "enqueue_delivery",
    "payload_digest",
    "receive_verified",
    "record_delivery_outcome",
    "record_receipt_outcome",
]


class ExecutionError(RuntimeError):
    """A receipt or delivery cannot move the way the caller asked."""


class ProviderEventIdentityCollision(ExecutionError):
    """One `provider_event_id`, two different payloads.

    Not a duplicate. A provider reusing an event id for different content is a
    provider defect, and deduping it would discard the second payload silently.
    """


class ReceiptVerificationOriginConflict(ExecutionError):
    """An event identity was retried with different or unknown original context."""


@dataclass(frozen=True, slots=True)
class ReceiptVerificationOrigin:
    """Original engine verification context; never merchant or cash proof.

    No payload, configuration, secret reference or material belongs here.
    A null config revision faithfully records a prepared no-config context.
    """

    installation_id: UUID
    capability_binding_id: UUID
    connector_key: str
    manifest_digest: str
    config_revision_id: UUID | None
    verification_mode: Literal["ingress", "poll"]
    config_digest: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.installation_id, UUID) or not isinstance(
            self.capability_binding_id, UUID
        ):
            raise ValueError("receipt origin requires installation and binding UUIDs")
        if self.config_revision_id is not None and not isinstance(
            self.config_revision_id, UUID
        ):
            raise ValueError("receipt origin config revision must be a UUID or null")
        if (self.config_revision_id is None) != (self.config_digest is None):
            raise ValueError("receipt origin config revision and digest must be paired")
        if self.config_digest is not None and (
            not isinstance(self.config_digest, str)
            or len(self.config_digest) != 64
            or any(char not in "0123456789abcdef" for char in self.config_digest)
        ):
            raise ValueError("receipt origin config digest must be lowercase SHA-256")
        if (
            not isinstance(self.connector_key, str)
            or not self.connector_key.strip()
            or self.connector_key != self.connector_key.strip()
            or len(self.connector_key) > 120
        ):
            raise ValueError("receipt origin connector key is invalid")
        if (
            not isinstance(self.manifest_digest, str)
            or len(self.manifest_digest) != 64
            or any(char not in "0123456789abcdef" for char in self.manifest_digest)
        ):
            raise ValueError("receipt origin manifest digest must be lowercase SHA-256")
        if self.verification_mode not in ("ingress", "poll"):
            raise ValueError("receipt origin mode must be ingress or poll")


def _prepared_config_digest(
    revision: Any,
    *,
    installation_id: UUID,
    config: dict[str, object],
    secret_refs: dict[str, str],
    network_targets: object = None,
) -> str:
    """Validate the exact revision whose detached values will reach the handler.

    The returned stored digest must describe these actual values, not a later
    current-config lookup. References are hashed; secret material is never read.
    """
    if revision.installation_id != installation_id:
        raise ExecutionError("prepared configuration belongs to another installation")
    try:
        validate_config_revision(config, dict(secret_refs))
    except ValueError:
        raise ExecutionError("prepared configuration references are invalid") from None
    material = {
        "config": config,
        "secret_refs": secret_refs,
        "schema_version": revision.schema_version,
    }
    if network_targets is not None:
        material["network_targets"] = network_targets
    actual = payload_digest(material)
    if revision.config_digest != actual:
        raise ExecutionError("prepared configuration digest disagrees with its values")
    return actual


def _require_prepared_config_snapshot(prepared: Any) -> None:
    """Refuse mutable handler inputs that no longer match captured reference bytes."""
    if prepared.config_digest is None:
        if (
            prepared.config_revision_id is not None
            and prepared.config_schema_version is None
        ):
            # Published positional constructors had no digest/schema. They may
            # still invoke, but ReceiptVerificationOrigin refuses their UUID-only
            # context if anyone tries to record it as original provenance.
            return
        if (
            prepared.config
            or prepared.secret_refs
            or prepared.config_schema_version is not None
        ):
            raise ValueError("prepared no-config context changed")
        return
    if not isinstance(prepared.config_revision_id, UUID) or not isinstance(
        prepared.config_schema_version, str
    ):
        raise ValueError("prepared configuration identity or schema is unavailable")
    try:
        validate_config_revision(prepared.config, prepared.secret_refs)
    except ValueError:
        raise ValueError("prepared configuration references are invalid") from None
    captured = {
        "config": prepared.config,
        "secret_refs": prepared.secret_refs,
        "schema_version": prepared.config_schema_version,
    }
    if (targets := getattr(prepared, "network_targets", None)) is not None:
        captured["network_targets"] = targets
    actual = payload_digest(captured)
    if actual != prepared.config_digest:
        raise ValueError("prepared configuration inputs changed after capture")


def receipt_verification_origin(
    receipt: Receipt,
) -> ReceiptVerificationOrigin | None:
    """Internal typed read of recorded context; legacy unknown stays unknown.

    Reads only the receipt. Current bindings/configuration can never supply
    missing historical evidence, even after an installation rotates.
    """
    if receipt.verification_connector_key is None:
        if any(
            value is not None
            for value in (
                receipt.verification_manifest_digest,
                receipt.verification_config_revision_id,
                receipt.verification_config_digest,
                receipt.verification_mode,
            )
        ):
            raise ExecutionError("receipt verification origin is incomplete")
        return None
    if (
        receipt.verification_manifest_digest is None
        or receipt.verification_mode not in ("ingress", "poll")
    ):
        raise ExecutionError("receipt verification origin is incomplete")
    return ReceiptVerificationOrigin(
        installation_id=receipt.installation_id,
        capability_binding_id=receipt.capability_binding_id,
        connector_key=receipt.verification_connector_key,
        manifest_digest=receipt.verification_manifest_digest,
        config_revision_id=receipt.verification_config_revision_id,
        config_digest=receipt.verification_config_digest,
        verification_mode=cast(Literal["ingress", "poll"], receipt.verification_mode),
    )


class DeliveryIdempotencyConflict(ExecutionError):
    """One delivery key was reused for a different logical effect."""


class DeliveryEnqueueRaced(ExecutionError):
    """A concurrent enqueue won but is not visible in this transaction."""


class CheckpointConflict(ExecutionError):
    """Another worker advanced this cursor first."""


class LostClaim(ExecutionError):
    """The lease expired and another worker took over before settle.

    ONE class for both planes. It began in `dispatch` for the outbox and moved
    here when the inbox grew the same lease discipline, because two classes
    sharing this name would make `except LostClaim` catch a delivery's lost
    claim but not a receipt's — decided by nothing more than which module the
    caller happened to import from. `dispatch.LostClaim` still resolves, so no
    existing import changed.

    Typed and raised rather than returned as a falsy value: a worker that
    silently failed to settle looks exactly like one that succeeded.
    """


def payload_digest(payload: Any) -> str:
    """Stable SHA-256 over a payload.

    `sort_keys` so two structurally equal payloads digest equally regardless of
    key order — without it, a provider that reorders JSON turns every redelivery
    into an identity collision.

    The implementation moved to :func:`dotmac_integration.spi.canonical_digest`
    when ADR-0024 § 10.2 needed the same rule for a capability contract's
    schemas. This name stays because every caller and every stored
    `payload_digest` column means exactly what it meant before; what would not
    survive is TWO implementations, which is what that function's docstring
    argues at length.
    """
    return canonical_digest(payload)


# ── Inbox ───────────────────────────────────────────────────────────────────


def _same_polled_record(
    stored: ReceiptVerificationOrigin | None,
    given: ReceiptVerificationOrigin | None,
) -> bool:
    """Whether a record read again may be the one already received (D-1192).

    A polled list is read again after the connection's settings or connector
    have changed. With the same installation, binding, connector and content it
    is the same record; the first context stays stored. Unknown context and a
    callback need the original one.
    """
    if stored == given:
        return True
    if (
        stored is None
        or given is None
        or stored.verification_mode != "poll"
        or given.verification_mode != "poll"
    ):
        return False
    if (
        stored.installation_id != given.installation_id
        or stored.capability_binding_id != given.capability_binding_id
        or stored.connector_key != given.connector_key
    ):
        return False
    # One revision cannot have had two contents.
    return (
        stored.config_revision_id != given.config_revision_id
        or stored.config_digest == given.config_digest
    )


def receive_verified(
    db: Any,
    *,
    installation_id: UUID,
    capability_binding_id: UUID,
    provider_event_id: str,
    event_type: str,
    payload: Any,
    headers: dict[str, object] | None = None,
    verification_origin: ReceiptVerificationOrigin | None = None,
    tenant_id: UUID = PLATFORM,
    digest_of: object = None,
) -> tuple[Receipt, bool]:
    """Record a verified inbound event. Returns `(receipt, is_new)`.

    "Verified" is the caller's assertion that authenticity was already checked —
    this function records, it does not authenticate. Signature verification
    belongs to the connector that knows the provider's scheme.

    The engine supplies ``verification_origin`` from its detached prepared
    context. Omission preserves the old trusted-receiver API as explicitly
    unrecorded provenance; it never resolves today's configuration. A replay
    requires the same original context, including unknown versus recorded,
    except a polled record read again (:func:`_same_polled_record`).
    """
    from sqlalchemy import select

    if verification_origin is not None:
        if not isinstance(verification_origin, ReceiptVerificationOrigin):
            raise ReceiptVerificationOriginConflict("receipt origin is invalid")
        try:
            ReceiptVerificationOrigin.__post_init__(verification_origin)
        except (AttributeError, TypeError, ValueError) as exc:
            raise ReceiptVerificationOriginConflict(
                "receipt origin is invalid"
            ) from exc
    if verification_origin is not None and (
        verification_origin.installation_id != installation_id
        or verification_origin.capability_binding_id != capability_binding_id
    ):
        raise ReceiptVerificationOriginConflict("receipt origin address differs")
    event_id = provider_event_id.strip()
    if not event_id:
        raise ExecutionError("provider_event_id is required to deduplicate")
    # ``digest_of``: what of the payload tells a repeat from another record,
    # where a list leaves fields aside (``flows.Kept``)
    digest = payload_digest(payload if digest_of is None else digest_of)
    held = receipts(tenant_id)

    with db.no_autoflush:
        stored = db.execute(
            select(
                held.id,
                held.installation_id,
                held.capability_binding_id,
                held.payload_digest,
                held.verification_connector_key,
                held.verification_manifest_digest,
                held.verification_config_revision_id,
                held.verification_config_digest,
                held.verification_mode,
            ).where(
                held.capability_binding_id == capability_binding_id,
                held.provider_event_id == event_id,
            )
        ).one_or_none()
        existing = db.get(held, stored.id) if stored is not None else None

    if existing is not None:
        if stored.payload_digest != digest:
            raise ProviderEventIdentityCollision(
                f"provider event {event_id!r} was already received with a "
                "different payload. This is a provider identity collision, not "
                "a redelivery — refusing to discard the new content"
            )
        stored_origin = receipt_verification_origin(stored)
        if (
            stored.installation_id != installation_id
            or not _same_polled_record(stored_origin, verification_origin)
            or existing.id != stored.id
            or existing.installation_id != stored.installation_id
            or existing.capability_binding_id != stored.capability_binding_id
            or existing.payload_digest != stored.payload_digest
            or receipt_verification_origin(existing) != stored_origin
        ):
            raise ReceiptVerificationOriginConflict(
                "provider event has a different original verification context"
            )
        return existing, False

    receipt = held(
        **owner(tenant_id),
        installation_id=installation_id,
        capability_binding_id=capability_binding_id,
        provider_event_id=event_id,
        event_type=event_type,
        payload_digest=digest,
        payload_json=payload if isinstance(payload, dict) else {"value": payload},
        headers_json=headers,
        verification_connector_key=(
            verification_origin.connector_key if verification_origin else None
        ),
        verification_manifest_digest=(
            verification_origin.manifest_digest if verification_origin else None
        ),
        verification_config_revision_id=(
            verification_origin.config_revision_id if verification_origin else None
        ),
        verification_config_digest=(
            verification_origin.config_digest if verification_origin else None
        ),
        verification_mode=(
            verification_origin.verification_mode if verification_origin else None
        ),
        state="verified",
        delivery_snapshot_json={"schema_version": 1, "state": "unstarted"},
    )
    db.add(receipt)
    db.flush()
    return receipt, True


def claim_receipt(receipt: Receipt) -> bool:
    """Take a receipt for processing. False when there is nothing to do.

    Note what is NOT here: Sub's generic claim path branched on
    `error_code == "crm_customer_name_rejected"`, one product's business rule
    inside the shared engine. A connector that needs an error to be terminal
    reports `OutcomeStatus.TERMINAL`, which is the generic way to say it.
    """
    if receipt.state == "processed":
        return False
    if receipt.state == "dead_letter":
        raise ExecutionError(
            "a dead-letter receipt requires an authorized replay, not a claim"
        )
    receipt.state = "processing"
    receipt.attempt_count += 1
    receipt.error_code = None
    receipt.error_detail = None
    return True


def record_receipt_outcome(
    receipt: Receipt,
    outcome: Outcome,
    *,
    consequence: dict[str, object] | None = None,
    policy: ExecutionPolicy = DEFAULT_POLICY,
) -> Receipt:
    state = next_state(outcome, attempt_count=receipt.attempt_count, policy=policy)
    receipt.state = "processed" if state == "delivered" else state
    receipt.error_code = outcome.error_code
    receipt.error_detail = outcome.error_detail
    if receipt.state == "processed":
        receipt.processed_at = datetime.now(UTC)
        #: What it CAUSED, so a later replay is comparable rather than guessed.
        receipt.consequence_json = consequence or {}
    return receipt


# ── Outbox ──────────────────────────────────────────────────────────────────


def _require_valid_command(
    db: Any,
    *,
    capability_binding_id: UUID | None,
    payload: Any,
    registry: CapabilityRegistry | None,
    tenant_id: UUID,
) -> None:
    """ADR-0024 § 10.4.1 — the command gate, BEFORE the row exists.

    Placed before the insert deliberately, and not merely early in it. A
    delivery row is a queued EFFECT: once written it is picked up by a
    dispatcher, counted in the outbox, retried on a curve and eventually
    dead-lettered. An invalid command that gets a row has already become
    operational work — somebody has to find it, classify it and clear it — and
    it reaches a provider before anybody does. Refusing here means the caller
    that built the bad payload gets the error, synchronously, with nothing
    persisted.

    ## Why the capability comes from the BINDING and not from a parameter

    A parameter would be a second place the capability of a delivery is stated,
    and `dispatch.prepare` already reads it from `binding.capability_id`. Two
    statements can disagree, and the one that would win is the one nobody
    validated against.

    ## Why an unbound delivery is not refused here

    A delivery with no `capability_binding_id` names no capability, so there is
    no published contract it could violate. It is also already dead:
    `dispatch.prepare` refuses it with "names no capability binding; there is
    nothing to route it to". Refusing it a second time here, with a message
    about schemas, would explain the wrong problem.
    """
    if capability_binding_id is None:
        return
    from dotmac_integration.capability_registry import capability_registry

    binding = db.get(bindings(tenant_id), capability_binding_id)
    if binding is None:
        # Not this gate's refusal to make. The FK — or `dispatch.prepare` —
        # owns "that binding does not exist", and inventing a second answer
        # here would report a missing binding as a payload problem.
        return
    declared = registry if registry is not None else capability_registry()
    declared.get(binding.capability_id).require_command(payload)


def enqueue_delivery(
    db: Any,
    *,
    installation_id: UUID,
    event_type: str,
    idempotency_key: str,
    payload: Any,
    capability_binding_id: UUID | None = None,
    registry: CapabilityRegistry | None = None,
    tenant_id: UUID = PLATFORM,
    command: Any = None,
) -> tuple[Delivery, bool]:
    """Queue an outbound delivery. Returns `(delivery, is_new)`.

    Enqueue-time deduplication only. A replay must carry the same event,
    binding and payload identity; a key is not permission to discard changed
    content. Whether the effect RUNS at most once is the kernel's question —
    see this module's docstring.

    `registry` is the declared capability vocabulary. Omitted, the installed one
    is used, and a runtime that installed none refuses — `capability_registry()`
    already draws that line, and this is exactly the caller it drew it for: an
    assembly that dispatches without declaring what its payloads mean.

    ``command``: what will be sent, when ``payload`` only refers to it (a
    message's id); it is what the contract is checked against.
    """
    from sqlalchemy import select

    key = idempotency_key.strip()
    if not key:
        raise ExecutionError("idempotency_key is required to deduplicate enqueue")
    _require_valid_command(
        db,
        capability_binding_id=capability_binding_id,
        payload=payload if command is None else command,
        registry=registry,
        tenant_id=tenant_id,
    )
    digest = payload_digest(payload)
    held = deliveries(tenant_id)

    def replay(existing: Delivery) -> tuple[Delivery, bool]:
        if (
            existing.event_type != event_type
            or existing.payload_digest != digest
            or existing.capability_binding_id != capability_binding_id
        ):
            raise DeliveryIdempotencyConflict(
                "delivery idempotency key already names a different effect"
            )
        return existing, False

    existing = db.execute(
        select(held).where(
            held.installation_id == installation_id,
            held.idempotency_key == key,
        )
    ).scalar_one_or_none()
    if existing is not None:
        return replay(existing)

    delivery = held(
        **owner(tenant_id),
        installation_id=installation_id,
        capability_binding_id=capability_binding_id,
        event_type=event_type,
        idempotency_key=key,
        payload_digest=digest,
        payload_json=payload if isinstance(payload, dict) else {"value": payload},
        state="pending",
        next_attempt_at=datetime.now(UTC),
    )
    from dotmac_kernel.db import conflict_savepoint
    from sqlalchemy.exc import IntegrityError

    try:
        with conflict_savepoint(db):
            db.add(delivery)
            db.flush()
    except IntegrityError as exc:
        if "fk_tenant_deliveries_binding" in str(getattr(exc, "orig", exc)):
            # `from None`: the driver's text carries the payload.
            raise ExecutionError(
                "the capability binding is not one of this organisation's"
            ) from None
        constraint = (
            "uq_delivery_attempts_installation_key"
            if tenant_id == PLATFORM
            else "uq_tenant_deliveries_installation_key"
        )
        if constraint not in str(getattr(exc, "orig", exc)):
            raise
        winner = db.execute(
            select(held).where(
                held.installation_id == installation_id,
                held.idempotency_key == key,
            )
        ).scalar_one_or_none()
        if winner is None:
            # REPEATABLE READ may retain the pre-race snapshot after the
            # savepoint rolls back. The caller must retry in a fresh unit of
            # work; importantly, no driver exception containing payload-bound
            # parameters crosses the module boundary.
            raise DeliveryEnqueueRaced(
                "a concurrent delivery enqueue won; retry the same command"
            ) from None
        return replay(winner)
    return delivery, True


#: `error_code` written when a DELIVERY attempt's lease expired while
#: `in_flight`. The worker may have crashed AFTER the provider was invoked, so
#: the outcome is unknown: the row goes to the ambiguous terminal state and is
#: never auto-retried.
LEASE_EXPIRED_ERROR_CODE = "lease_expired_outcome_unknown"


def ambiguate_expired_delivery_leases(
    db: Any,
    *,
    now: datetime,
    delivery_id: Any | None = None,
    via: str = "sweep",
    actor_admin_id: UUID | None = None,
    tenant_id: UUID = PLATFORM,
) -> list[Any]:
    """Move expired `in_flight` DELIVERY rows to `reconciliation_required`.

    A delivery's connector call is NOT idempotent by contract: a crash after
    the provider accepted the request leaves `in_flight` with a lease that
    later expires, and treating that as "never ran" resends the effect. So the
    only safe answer is the ambiguous terminal state; an operator may requeue
    it, acknowledging a possible duplicate
    (`operations.replay_delivery(..., acknowledge_possible_duplicate=True)`),
    or reconcile it against provider evidence.

    Rows are locked ``FOR UPDATE SKIP LOCKED`` first so concurrent sweepers and
    claimers neither block nor double-handle a row, and the UPDATE repeats the
    predicate so the database, not this process, decides. Returns the ids moved.
    """
    from sqlalchemy import select, update

    held = deliveries(tenant_id)
    expired = (
        held.state == "in_flight",
        held.leased_until.is_not(None),
        held.leased_until < now,
    )
    query = select(held.id).where(*expired)
    if delivery_id is not None:
        query = query.where(held.id == delivery_id)
    ids = list(
        db.execute(query.order_by(held.id).with_for_update(skip_locked=True))
        .scalars()
        .all()
    )
    moved: list[Any] = []
    for row_id in ids:
        result = db.execute(
            update(held)
            .where(held.id == row_id, *expired)
            .values(
                state="reconciliation_required",
                terminal_at=now,
                leased_until=None,
                next_attempt_at=None,
                error_code=LEASE_EXPIRED_ERROR_CODE,
                error_detail=(
                    "lease expired while in flight; the provider outcome is "
                    "unknown and the attempt is not retried automatically"
                ),
            )
            .execution_options(synchronize_session=False)
        )
        if result.rowcount == 1:
            moved.append(row_id)
            # The UPDATE bypasses the session; keep any loaded instance honest.
            db.get(held, row_id, populate_existing=True)
    if moved:
        # ONE audit event for every path that makes this transition (the sweep
        # and the claim), so the claim-path ambiguation is never silent.
        from dotmac_integration import operations

        operations.record_operation(
            db,
            action="leases.released",
            entity_type="delivery_attempt",
            actor_admin_id=actor_admin_id,
            details={
                "count": len(moved),
                "delivery_ids": [str(i) for i in moved],
                "state": "reconciliation_required",
                "via": via,
            },
            tenant_id=tenant_id,
        )
    return moved


def claim_delivery(
    db: Any,
    delivery: Delivery,
    *,
    policy: ExecutionPolicy = DEFAULT_POLICY,
    now: datetime | None = None,
) -> bool:
    """Lease a delivery for one attempt. False when another worker holds it.

    Only `pending` and `retryable` rows are claimable. An `in_flight` row whose
    lease expired is NOT re-claimed: the previous worker may have invoked the
    provider before it died, so the row is moved to `reconciliation_required`
    and this call returns False (never a second invoke).

    The row is locked ``FOR UPDATE SKIP LOCKED`` and its state re-verified
    under that lock before the claim is written, and the UPDATE repeats the
    predicate: the check and the write are one decision made by the database,
    so two dispatchers reading the same row cannot both believe they won.
    `rowcount == 1` is the claim; the loser sees 0.
    """
    from sqlalchemy import or_, select, update

    from dotmac_integration.retention import REDACTION_MARKER

    moment = now or datetime.now(UTC)
    tenant_id = scope_of(delivery)
    held = deliveries(tenant_id)
    # An expired lease is an ambiguous outcome, handled BEFORE the claim so a
    # stranded row can never be taken as if it were fresh work.
    if ambiguate_expired_delivery_leases(
        db, now=moment, delivery_id=delivery.id, via="claim", tenant_id=tenant_id
    ):
        db.refresh(delivery)
        return False

    claimable = (
        held.id == delivery.id,
        held.state.in_(("pending", "retryable")),
        held.leased_until.is_(None),
        # A retention tombstone is not a payload. Redaction now covers the
        # replayable terminal states, so a replay racing the purge could leave
        # a `pending` tombstone; the DATABASE refuses to dispatch it here.
        held.payload_json[REDACTION_MARKER].as_string().is_(None),
        # BACKOFF. Without this the public dispatch seam claims a delivery
        # the engine deliberately scheduled for later, and a failing
        # provider is hammered instead of backed off — the retry curve
        # exists and nothing honours it.
        or_(
            held.next_attempt_at.is_(None),
            held.next_attempt_at <= moment,
        ),
    )
    # Lock, then re-verify the state under the lock. SKIP LOCKED: a row another
    # transaction is already claiming is simply not ours.
    locked = db.execute(
        select(held.id).where(*claimable).with_for_update(skip_locked=True)
    ).scalar_one_or_none()
    if locked is None:
        return False
    result = db.execute(
        update(held)
        .where(*claimable)
        .values(
            state="in_flight",
            attempt_count=held.attempt_count + 1,
            leased_until=moment + timedelta(seconds=policy.lease_seconds),
        )
        # The DATABASE evaluates the predicate, not the session. Letting
        # SQLAlchemy re-evaluate it in Python to synchronise loaded objects
        # would defeat the point of an atomic claim — and it is what decides
        # the race, so it must be decided in one place.
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        return False
    db.refresh(delivery)
    return True


def record_delivery_outcome(
    delivery: Delivery,
    outcome: Outcome,
    *,
    policy: ExecutionPolicy = DEFAULT_POLICY,
    now: datetime | None = None,
) -> Delivery:
    """Apply an attempt's result, releasing the lease either way."""
    moment = now or datetime.now(UTC)
    delivery.leased_until = None
    delivery.state = next_state(
        outcome, attempt_count=delivery.attempt_count, policy=policy
    )
    delivery.error_code = outcome.error_code
    delivery.error_detail = outcome.error_detail
    delivery.provider_reference = outcome.provider_reference
    delivery.provider_status_code = outcome.provider_status_code

    if delivery.state in ("delivered", "dead_letter", "reconciliation_required"):
        delivery.terminal_at = moment
    if delivery.state == "delivered":
        delivery.delivered_at = moment
        delivery.next_attempt_at = None
        delivery.error_code = None
        delivery.error_detail = None
    elif delivery.state == "retryable":
        delay = retry_delay_seconds(delivery.attempt_count, outcome, policy=policy)
        delivery.next_attempt_at = moment + timedelta(seconds=delay)
    else:
        # dead_letter / reconciliation_required: nothing is due, and leaving a
        # `next_attempt_at` would make a dispatcher pick it up forever.
        delivery.next_attempt_at = None
    return delivery


# ── Checkpoints ─────────────────────────────────────────────────────────────


def advance_checkpoint(
    db: Any,
    *,
    checkpoint: Checkpoint,
    cursor: dict[str, object],
    expected_version: int,
    now: datetime | None = None,
) -> Checkpoint:
    """Move a polling cursor, refusing a stale write.

    A CONDITIONAL UPDATE on `version`, not a Python comparison. Comparing in
    memory and then writing leaves a window in which both workers passed the
    check, and the slower write wins — losing the range between the two cursors
    permanently, with nothing to show it happened.
    """
    from sqlalchemy import update

    moment = now or datetime.now(UTC)
    held = checkpoints(scope_of(checkpoint))
    result = db.execute(
        update(held)
        .where(
            held.id == checkpoint.id,
            held.version == expected_version,
        )
        .values(cursor_json=cursor, version=expected_version + 1, advanced_at=moment)
    )
    if result.rowcount != 1:
        raise CheckpointConflict(
            f"checkpoint {checkpoint.job_key!r} is not at version "
            f"{expected_version}; another worker advanced it. Re-read and retry "
            "rather than overwriting"
        )
    db.refresh(checkpoint)
    return checkpoint
