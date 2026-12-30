"""Approval lifecycle on two explicitly named plane surfaces (ADR-0026 § 5).

There is no `platform=` flag and no nullable tenant anywhere in this API. The
tenant functions take a `tenant_id` and cannot be called without one; the
platform functions have no such parameter and cannot be given one. A caller
therefore states which security context it is in as part of naming the
operation, and a mistake is a `TypeError` at the call site rather than a row in
the wrong plane.

The two surfaces share their RULES — every check lives in `policy`, which
imports no persistence — and duplicate only their row loading, because the
models genuinely differ. That is the intended shape: one behaviour, two declared
persistence planes.

**Transaction authority stays with the host.** Every function here `add`s and
`flush`es and never commits, rolls back, or creates a session (hard rule 8).
Ported deliberately AGAINST the source: ERP's service called `db.commit()` in
`submit_for_approval`, `approve`, `reject` and `cancel_request`, which makes a
caller unable to compose an approval with its own state change atomically — the
exact property a consuming domain needs when it records "approved" alongside
whatever it does next.

**This module never performs the subject's approved transition.** It returns
events; the subject's owner runs its own guarded transition (§ 6). Withdrawal
mutation is private: `outbox.py` owns the public command and atomically enqueues
its revocation event. Other lifecycle events retain the generic adapter.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import ColumnElement, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_approvals import policy as rules
from dotmac_approvals.contracts import (
    EVENT_FOR_STATE,
    ActionRefusal,
    Actor,
    ApprovalError,
    ApprovalEvent,
    ApprovalHoldRefusal,
    ApprovalLevel,
    ApprovalNotHeld,
    ApprovalState,
    ContentChanged,
    DecisionAction,
    DecisionView,
    Evaluation,
    HeldPlatformApproval,
    HeldTenantApproval,
    NotRequester,
    PolicyNotFound,
    PolicyRevision,
    PolicyVersionExists,
    PolicyView,
    ReasonRequired,
    RecordedDecision,
    RequestAction,
    RequestDetail,
    RequestFilter,
    RequestNotPending,
    RequestPage,
    RequestView,
    WithdrawalEvidence,
    WithdrawalReferenceConflict,
    WithdrawalRefused,
    validate_digest,
)
from dotmac_approvals.delegations import active_delegators, delegation_is_recorded
from dotmac_approvals.models import (
    ApprovalDecision,
    ApprovalPolicy,
    ApprovalRequest,
    ApprovalWithdrawal,
    PlatformApprovalDecision,
    PlatformApprovalPolicy,
    PlatformApprovalRequest,
    PlatformApprovalWithdrawal,
)


@dataclass(frozen=True, slots=True)
class ApprovalOutcome:
    """What a lifecycle call produced.

    `events` is a tuple rather than a single event because a decision can both
    record and complete: the caller gets exactly what happened, and decides how
    to deliver it.
    """

    request_id: UUID
    evaluation: Evaluation
    events: tuple[ApprovalEvent, ...]

    @property
    def state(self) -> ApprovalState:
        return self.evaluation.state


def database_now(db: Session) -> datetime:
    """The database's clock. A request's `completed_at` is compared by the
    database with moments it takes itself, so both come from one clock."""
    if db.get_bind().dialect.name != "postgresql":
        return datetime.now(UTC)
    now: datetime = db.scalars(select(func.clock_timestamp())).one()
    return now


def policy_document_digest(revision: PolicyRevision) -> str:
    """The digest of a policy revision's canonical document.

    Canonical means sorted keys and no insignificant whitespace, so the same
    policy hashes the same however it was constructed — which is what makes it
    usable as cutover evidence that an imported revision is the one it replaced.
    """
    canonical = json.dumps(
        revision.as_document(), sort_keys=True, separators=(",", ":")
    )
    return f"sha256:{hashlib.sha256(canonical.encode('utf-8')).hexdigest()}"


def _revision_of(
    levels: object, code: str, version: int, self_approval: bool
) -> PolicyRevision:
    document = {
        "policy_code": code,
        "version": version,
        "allow_self_approval": self_approval,
        "levels": levels,
    }
    return PolicyRevision.from_document(document)


def _recorded(
    decisions: Sequence[ApprovalDecision] | Sequence[PlatformApprovalDecision],
) -> tuple[RecordedDecision, ...]:
    return tuple(
        RecordedDecision(
            level=decision.level,
            actor_id=decision.actor_id,
            action=DecisionAction(decision.action),
            delegated_from=decision.delegated_from,
        )
        for decision in decisions
    )


def _event(
    *,
    state: ApprovalState,
    request_id: UUID,
    subject_type: str,
    subject_id: str,
    policy_code: str,
    policy_version: int,
    content_digest: str,
) -> ApprovalEvent:
    return ApprovalEvent(
        event_type=EVENT_FOR_STATE[state],
        subject_type=subject_type,
        subject_id=subject_id,
        request_id=request_id,
        policy_code=policy_code,
        policy_version=policy_version,
        content_digest=content_digest,
        state=state,
    )


# ── Tenant plane ────────────────────────────────────────────────────────────


def publish_tenant_policy_version(
    db: Session, *, tenant_id: UUID, revision: PolicyRevision
) -> ApprovalPolicy:
    """Publish an immutable tenant policy revision.

    Raises `PolicyVersionExists` rather than updating: a published revision is
    the thing existing requests were opened against, so rewriting it would
    reinterpret decisions already made.
    """
    existing = db.execute(
        select(ApprovalPolicy).where(
            ApprovalPolicy.tenant_id == tenant_id,
            ApprovalPolicy.policy_code == revision.policy_code,
            ApprovalPolicy.version == revision.version,
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise PolicyVersionExists(
            f"{revision.policy_code} v{revision.version} already exists for this "
            "tenant — policy revisions are immutable"
        )
    row = ApprovalPolicy(
        tenant_id=tenant_id,
        policy_code=revision.policy_code,
        version=revision.version,
        levels=[level.as_document() for level in revision.levels],
        allow_self_approval=revision.allow_self_approval,
        document_digest=policy_document_digest(revision),
    )
    db.add(row)
    db.flush()
    return row


def _tenant_policy(
    db: Session, tenant_id: UUID, code: str, version: int
) -> PolicyRevision:
    row = db.execute(
        select(ApprovalPolicy).where(
            ApprovalPolicy.tenant_id == tenant_id,
            ApprovalPolicy.policy_code == code,
            ApprovalPolicy.version == version,
        )
    ).scalar_one_or_none()
    if row is None:
        # Fail CLOSED — never "no policy, therefore no approval required".
        raise PolicyNotFound(f"no tenant policy {code} v{version}")
    return _revision_of(
        row.levels, row.policy_code, row.version, row.allow_self_approval
    )


def _policy_ref(
    request: ApprovalRequest | PlatformApprovalRequest,
) -> tuple[str, int]:
    """A policy-based request names a policy; a process-run request does not,
    and no policy-based call may act on or describe it."""
    if request.policy_code is None or request.policy_version is None:
        raise PolicyNotFound(
            f"approval request {request.id} belongs to a process run; use the "
            "process commands"
        )
    return request.policy_code, request.policy_version


def _tenant_request(
    db: Session, tenant_id: UUID, request_id: UUID, *, lock: bool = False
) -> ApprovalRequest:
    query = select(ApprovalRequest).where(
        ApprovalRequest.tenant_id == tenant_id,
        ApprovalRequest.id == request_id,
    )
    if lock:
        # Every state change locks the row FIRST, then reads the votes, so two
        # final votes are serialised and the second one counts the first.
        query = query.with_for_update().execution_options(populate_existing=True)
    row = db.execute(query).scalar_one_or_none()
    if row is None:
        raise PolicyNotFound(f"no tenant approval request {request_id}")
    _policy_ref(row)
    return row


def _tenant_decisions(
    db: Session, tenant_id: UUID, request_id: UUID
) -> tuple[ApprovalDecision, ...]:
    return tuple(
        db.execute(
            select(ApprovalDecision)
            .where(
                ApprovalDecision.tenant_id == tenant_id,
                ApprovalDecision.request_id == request_id,
            )
            .order_by(ApprovalDecision.decided_at, ApprovalDecision.id)
        )
        .scalars()
        .all()
    )


def request_tenant_approval(
    db: Session,
    *,
    tenant_id: UUID,
    policy_code: str,
    policy_version: int,
    subject_type: str,
    subject_id: str,
    content_digest: str,
    requested_by: UUID,
    idempotency_key: str,
) -> ApprovalOutcome:
    """Open a tenant approval request against an exact policy revision.

    Idempotent by `idempotency_key`: the same key with the same content returns
    the existing request, and the same key with DIFFERENT content is a conflict
    rather than a silent second opinion.
    """
    validate_digest(content_digest)
    revision = _tenant_policy(db, tenant_id, policy_code, policy_version)

    existing = db.execute(
        select(ApprovalRequest).where(
            ApprovalRequest.tenant_id == tenant_id,
            ApprovalRequest.idempotency_key == idempotency_key,
        )
    ).scalar_one_or_none()
    if existing is not None:
        if (
            existing.content_digest != content_digest
            or existing.policy_code != policy_code
            or existing.policy_version != policy_version
            or existing.subject_type != subject_type
            or existing.subject_id != subject_id
            or existing.requested_by != requested_by
        ):
            raise ContentChanged(
                f"idempotency key {idempotency_key!r} was used for different "
                "content, subject, requester or policy revision"
            )
        return _tenant_outcome(db, tenant_id, existing, revision, events=())

    row = ApprovalRequest(
        tenant_id=tenant_id,
        policy_code=policy_code,
        policy_version=policy_version,
        subject_type=subject_type,
        subject_id=subject_id,
        content_digest=content_digest,
        requested_by=requested_by,
        state=str(ApprovalState.PENDING),
        current_level=1,
        idempotency_key=idempotency_key,
    )
    db.add(row)
    db.flush()
    event = _event(
        state=ApprovalState.PENDING,
        request_id=row.id,
        subject_type=subject_type,
        subject_id=subject_id,
        policy_code=policy_code,
        policy_version=policy_version,
        content_digest=content_digest,
    )
    return _tenant_outcome(db, tenant_id, row, revision, events=(event,))


def record_tenant_decision(
    db: Session,
    *,
    tenant_id: UUID,
    request_id: UUID,
    actor: Actor,
    action: DecisionAction,
    content_digest: str,
    comment: str | None = None,
    delegated_from: UUID | None = None,
) -> ApprovalOutcome:
    """Record one immutable tenant decision and re-evaluate the request.

    `content_digest` is required, not optional: an approver approves CONTENT.
    If the subject changed since the request opened, the caller's digest no
    longer matches and the decision is refused — which is how a content change
    invalidates a prior approval rather than silently inheriting it.
    """
    try:
        action = DecisionAction(action)  # plain text must not slip past `is`
    except ValueError as error:
        raise ApprovalError(f"{action!r} is not a decision") from error
    if action not in (DecisionAction.APPROVE, DecisionAction.REJECT):
        raise ApprovalError(f"{action} is not a policy request decision")
    request = _tenant_request(db, tenant_id, request_id, lock=True)
    if request.state != str(ApprovalState.PENDING):
        raise RequestNotPending(f"request {request_id} is {request.state}, not pending")
    if request.content_digest != content_digest:
        raise ContentChanged(
            f"request {request_id} was opened for {request.content_digest}, but "
            f"the decision presents {content_digest} — the content changed, so "
            "the prior approval no longer applies"
        )

    revision = _tenant_policy(db, tenant_id, *_policy_ref(request))
    decisions = _recorded(_tenant_decisions(db, tenant_id, request_id))

    recorded = delegated_from is not None and delegation_is_recorded(
        db,
        tenant_id=tenant_id,
        from_person=delegated_from,
        to_person=actor.actor_id,
    )
    principal = rules.check_delegation(
        revision.level(request.current_level),
        actor=actor,
        delegated_from=delegated_from,
        requested_by=request.requested_by,
        delegation_recorded=recorded,
    )
    own_approval = action is DecisionAction.APPROVE and request.requested_by in (
        actor.actor_id,
        principal.actor_id,
    )

    if action is DecisionAction.APPROVE:
        rules.authorise_approval(
            revision,
            current_level=request.current_level,
            actor=actor,
            requested_by=request.requested_by,
            decisions=decisions,
            principal=principal,
        )
        if own_approval and not (comment or "").strip():
            raise ReasonRequired("approving your own request needs a reason")
    else:
        # A rejection needs eligibility for the level, but neither quorum nor a
        # self-approval check: refusing your own request is always permitted.
        level = revision.level(request.current_level)
        rules.check_not_duplicate(
            level,
            actor=actor,
            decisions=decisions,
            delegated_from=delegated_from,
        )
        rules.check_eligibility(level, principal)
        rules.check_mfa(level, actor)

    db.add(
        ApprovalDecision(
            tenant_id=tenant_id,
            request_id=request_id,
            level=request.current_level,
            actor_id=actor.actor_id,
            action=str(action),
            comment=comment,
            delegated_from=delegated_from,
            own_approval=own_approval,
            mfa_verified=actor.mfa_verified,
            decided_at=datetime.now(UTC),
        )
    )
    db.flush()

    if action is DecisionAction.REJECT:
        request.state = str(ApprovalState.REJECTED)
        request.completed_at = database_now(db)
        request.note = comment
        db.flush()
        return _tenant_outcome(
            db, tenant_id, request, revision, events=(_state_event(request),)
        )

    updated = _recorded(_tenant_decisions(db, tenant_id, request_id))
    evaluation = rules.evaluate(
        revision,
        state=ApprovalState.PENDING,
        current_level=request.current_level,
        decisions=updated,
    )
    request.current_level = evaluation.current_level
    if evaluation.state is ApprovalState.APPROVED:
        request.state = str(ApprovalState.APPROVED)
        request.completed_at = database_now(db)
        db.flush()
        return _tenant_outcome(
            db, tenant_id, request, revision, events=(_state_event(request),)
        )
    db.flush()
    return _tenant_outcome(db, tenant_id, request, revision, events=())


def cancel_tenant_request(
    db: Session,
    *,
    tenant_id: UUID,
    request_id: UUID,
    cancelled_by: UUID,
    reason: str,
) -> ApprovalOutcome:
    """Cancel a pending tenant request. Requester-only, ported from ERP."""
    request = _tenant_request(db, tenant_id, request_id, lock=True)
    if request.state != str(ApprovalState.PENDING):
        raise RequestNotPending(f"request {request_id} is {request.state}, not pending")
    if request.requested_by != cancelled_by:
        raise NotRequester("only the original requester may cancel this request")
    request.state = str(ApprovalState.CANCELLED)
    request.completed_at = database_now(db)
    request.note = reason
    db.flush()
    revision = _tenant_policy(db, tenant_id, *_policy_ref(request))
    return _tenant_outcome(
        db, tenant_id, request, revision, events=(_state_event(request),)
    )


def evaluate_tenant_approval(
    db: Session, *, tenant_id: UUID, request_id: UUID
) -> Evaluation:
    """Is this tenant request approved, and is that still valid?"""
    request = _tenant_request(db, tenant_id, request_id)
    revision = _tenant_policy(db, tenant_id, *_policy_ref(request))
    return rules.evaluate(
        revision,
        state=ApprovalState(request.state),
        current_level=request.current_level,
        decisions=_recorded(_tenant_decisions(db, tenant_id, request_id)),
    )


def _tenant_outcome(
    db: Session,
    tenant_id: UUID,
    request: ApprovalRequest,
    revision: PolicyRevision,
    *,
    events: tuple[ApprovalEvent, ...],
) -> ApprovalOutcome:
    evaluation = rules.evaluate(
        revision,
        state=ApprovalState(request.state),
        current_level=request.current_level,
        decisions=_recorded(_tenant_decisions(db, tenant_id, request.id)),
    )
    return ApprovalOutcome(request.id, evaluation, events)


def _state_event(request: ApprovalRequest | PlatformApprovalRequest) -> ApprovalEvent:
    policy_code, policy_version = _policy_ref(request)
    return _event(
        state=ApprovalState(request.state),
        request_id=request.id,
        subject_type=request.subject_type,
        subject_id=request.subject_id,
        policy_code=policy_code,
        policy_version=policy_version,
        content_digest=request.content_digest,
    )


def _utc(value: datetime) -> datetime:
    """SQLite drops timezone metadata; the module's timestamps are UTC."""
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _withdrawal_evidence(
    row: ApprovalWithdrawal | PlatformApprovalWithdrawal,
) -> WithdrawalEvidence:
    return WithdrawalEvidence(
        withdrawal_id=row.id,
        approved_at=_utc(row.approved_at),
        actor_id=row.actor_id,
        authority_ref=row.authority_ref,
        reason=row.reason,
        effective_at=_utc(row.effective_at),
        external_ref=row.external_ref,
    )


def _withdrawal_event(
    request: ApprovalRequest | PlatformApprovalRequest,
    row: ApprovalWithdrawal | PlatformApprovalWithdrawal,
) -> ApprovalEvent:
    policy_code, policy_version = _policy_ref(request)
    return ApprovalEvent(
        event_type=EVENT_FOR_STATE[ApprovalState.WITHDRAWN],
        subject_type=request.subject_type,
        subject_id=request.subject_id,
        request_id=request.id,
        policy_code=policy_code,
        policy_version=policy_version,
        content_digest=request.content_digest,
        state=ApprovalState.WITHDRAWN,
        withdrawal=_withdrawal_evidence(row),
    )


def _validate_withdrawal_fields(
    *, authority_ref: str, reason: str, external_ref: str
) -> None:
    for name, value in (
        ("authority_ref", authority_ref),
        ("reason", reason),
        ("external_ref", external_ref),
    ):
        if not value or not value.strip():
            raise WithdrawalRefused(f"{name} must be non-empty")
    if len(authority_ref) > 200 or len(external_ref) > 200:
        raise WithdrawalRefused("withdrawal references must fit 200 characters")


def _check_withdrawal_replay(
    request: ApprovalRequest | PlatformApprovalRequest,
    row: ApprovalWithdrawal | PlatformApprovalWithdrawal | None,
    *,
    actor: Actor,
    authority_ref: str,
    reason: str,
    external_ref: str,
) -> bool:
    if row is None:
        return False
    if (
        row.request_id != request.id
        or row.external_ref != external_ref
        or row.actor_id != actor.actor_id
        or row.authority_ref != authority_ref
        or row.reason != reason
    ):
        raise WithdrawalReferenceConflict("withdrawal reference or evidence differs")
    return True


def _withdrawal_unique_conflict(exc: IntegrityError) -> bool:
    """Distinguish expected reference races from unrelated DB corruption."""
    constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", "")
    if constraint in {
        "uq_approval_withdrawals_external_ref",
        "uq_approval_withdrawals_request",
        "uq_platform_approval_withdrawals_external_ref",
        "uq_platform_approval_withdrawals_request",
    }:
        return True
    return "UNIQUE constraint failed" in str(exc.orig) and "withdrawals" in str(
        exc.orig
    )


def _withdraw_tenant_approval(
    db: Session,
    *,
    tenant_id: UUID,
    request_id: UUID,
    actor: Actor,
    authority_ref: str,
    reason: str,
    external_ref: str,
) -> ApprovalOutcome:
    """Withdraw a completed tenant approval once, recording immutable evidence.

    The caller owns authorization. This service obtains its effective time from
    its UTC clock; callers cannot backdate or schedule a withdrawal. The request
    lock serializes competing writers on PostgreSQL. This is a private mutation
    helper: the public outbox command enqueues its event in the same transaction.
    """
    _validate_withdrawal_fields(
        authority_ref=authority_ref, reason=reason, external_ref=external_ref
    )
    request = db.execute(
        select(ApprovalRequest)
        .where(ApprovalRequest.tenant_id == tenant_id, ApprovalRequest.id == request_id)
        .with_for_update()
    ).scalar_one_or_none()
    if request is None:
        raise PolicyNotFound(f"no tenant approval request {request_id}")
    _policy_ref(request)
    by_ref = db.execute(
        select(ApprovalWithdrawal).where(
            ApprovalWithdrawal.tenant_id == tenant_id,
            ApprovalWithdrawal.external_ref == external_ref,
        )
    ).scalar_one_or_none()
    by_request = db.execute(
        select(ApprovalWithdrawal).where(
            ApprovalWithdrawal.tenant_id == tenant_id,
            ApprovalWithdrawal.request_id == request_id,
        )
    ).scalar_one_or_none()
    if by_ref is not None and by_ref.request_id != request_id:
        raise WithdrawalReferenceConflict(
            "withdrawal reference belongs to another request"
        )
    existing = by_request or by_ref
    if _check_withdrawal_replay(
        request,
        existing,
        actor=actor,
        authority_ref=authority_ref,
        reason=reason,
        external_ref=external_ref,
    ):
        if request.state != str(ApprovalState.WITHDRAWN):
            raise WithdrawalRefused("withdrawal row and request standing disagree")
        revision = _tenant_policy(db, tenant_id, *_policy_ref(request))
        return _tenant_outcome(db, tenant_id, request, revision, events=())
    if request.state != str(ApprovalState.APPROVED) or request.completed_at is None:
        raise WithdrawalRefused("only a completed approval may be withdrawn")
    revision = _tenant_policy(db, tenant_id, *_policy_ref(request))
    decisions = _recorded(_tenant_decisions(db, tenant_id, request_id))
    if not rules.evaluate(
        revision,
        state=ApprovalState.APPROVED,
        current_level=request.current_level,
        decisions=decisions,
    ).is_approved:
        raise WithdrawalRefused("request has no complete approval decision")
    try:
        with conflict_savepoint(db):
            if db.get_bind().dialect.name == "postgresql":
                db.execute(
                    text(
                        "SELECT mod_approvals.record_tenant_withdrawal("
                        ":tenant_id, :request_id, :withdrawal_id, "
                        ":actor_id, "
                        ":authority_ref, :reason, :external_ref)"
                    ),
                    {
                        "tenant_id": tenant_id,
                        "request_id": request_id,
                        "withdrawal_id": uuid4(),
                        "actor_id": actor.actor_id,
                        "authority_ref": authority_ref,
                        "reason": reason,
                        "external_ref": external_ref,
                    },
                )
                db.refresh(request)
                row = db.execute(
                    select(ApprovalWithdrawal).where(
                        ApprovalWithdrawal.tenant_id == tenant_id,
                        ApprovalWithdrawal.request_id == request_id,
                    )
                ).scalar_one()
            else:
                row = ApprovalWithdrawal(
                    tenant_id=tenant_id,
                    request_id=request_id,
                    actor_id=actor.actor_id,
                    authority_ref=authority_ref,
                    reason=reason,
                    external_ref=external_ref,
                    effective_at=datetime.now(UTC),
                    approved_at=request.completed_at,
                )
                db.add(row)
                request.state = str(ApprovalState.WITHDRAWN)
                db.flush()
    except IntegrityError as exc:
        if _withdrawal_unique_conflict(exc):
            raise WithdrawalReferenceConflict(
                "withdrawal reference or request was concurrently consumed"
            ) from exc
        raise
    return _tenant_outcome(
        db, tenant_id, request, revision, events=(_withdrawal_event(request, row),)
    )


def _withdraw_platform_approval(
    db: Session,
    *,
    request_id: UUID,
    actor: Actor,
    authority_ref: str,
    reason: str,
    external_ref: str,
) -> ApprovalOutcome:
    """Withdraw a completed platform approval under the same lifecycle rules."""
    _validate_withdrawal_fields(
        authority_ref=authority_ref, reason=reason, external_ref=external_ref
    )
    request = db.execute(
        select(PlatformApprovalRequest)
        .where(PlatformApprovalRequest.id == request_id)
        .with_for_update()
    ).scalar_one_or_none()
    if request is None:
        raise PolicyNotFound(f"no platform approval request {request_id}")
    by_ref = db.execute(
        select(PlatformApprovalWithdrawal).where(
            PlatformApprovalWithdrawal.external_ref == external_ref
        )
    ).scalar_one_or_none()
    by_request = db.execute(
        select(PlatformApprovalWithdrawal).where(
            PlatformApprovalWithdrawal.request_id == request_id
        )
    ).scalar_one_or_none()
    if by_ref is not None and by_ref.request_id != request_id:
        raise WithdrawalReferenceConflict(
            "withdrawal reference belongs to another request"
        )
    existing = by_request or by_ref
    if _check_withdrawal_replay(
        request,
        existing,
        actor=actor,
        authority_ref=authority_ref,
        reason=reason,
        external_ref=external_ref,
    ):
        if request.state != str(ApprovalState.WITHDRAWN):
            raise WithdrawalRefused("withdrawal row and request standing disagree")
        revision = _platform_policy(db, *_policy_ref(request))
        return _platform_outcome(db, request, revision, events=())
    if request.state != str(ApprovalState.APPROVED) or request.completed_at is None:
        raise WithdrawalRefused("only a completed approval may be withdrawn")
    revision = _platform_policy(db, *_policy_ref(request))
    decisions = _recorded(_platform_decisions(db, request_id))
    if not rules.evaluate(
        revision,
        state=ApprovalState.APPROVED,
        current_level=request.current_level,
        decisions=decisions,
    ).is_approved:
        raise WithdrawalRefused("request has no complete approval decision")
    try:
        with conflict_savepoint(db):
            if db.get_bind().dialect.name == "postgresql":
                db.execute(
                    text(
                        "SELECT mod_approvals.record_platform_withdrawal("
                        ":request_id, :withdrawal_id, :actor_id, "
                        ":authority_ref, "
                        ":reason, :external_ref)"
                    ),
                    {
                        "request_id": request_id,
                        "withdrawal_id": uuid4(),
                        "actor_id": actor.actor_id,
                        "authority_ref": authority_ref,
                        "reason": reason,
                        "external_ref": external_ref,
                    },
                )
                db.refresh(request)
                row = db.execute(
                    select(PlatformApprovalWithdrawal).where(
                        PlatformApprovalWithdrawal.request_id == request_id
                    )
                ).scalar_one()
            else:
                row = PlatformApprovalWithdrawal(
                    request_id=request_id,
                    actor_id=actor.actor_id,
                    authority_ref=authority_ref,
                    reason=reason,
                    external_ref=external_ref,
                    effective_at=datetime.now(UTC),
                    approved_at=request.completed_at,
                )
                db.add(row)
                request.state = str(ApprovalState.WITHDRAWN)
                db.flush()
    except IntegrityError as exc:
        if _withdrawal_unique_conflict(exc):
            raise WithdrawalReferenceConflict(
                "withdrawal reference or request was concurrently consumed"
            ) from exc
        raise
    return _platform_outcome(
        db, request, revision, events=(_withdrawal_event(request, row),)
    )


# ── Platform plane ──────────────────────────────────────────────────────────


def publish_platform_policy_version(
    db: Session, *, revision: PolicyRevision
) -> PlatformApprovalPolicy:
    """Publish an immutable control-plane policy revision."""
    existing = db.execute(
        select(PlatformApprovalPolicy).where(
            PlatformApprovalPolicy.policy_code == revision.policy_code,
            PlatformApprovalPolicy.version == revision.version,
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise PolicyVersionExists(
            f"{revision.policy_code} v{revision.version} already exists — policy "
            "revisions are immutable"
        )
    row = PlatformApprovalPolicy(
        policy_code=revision.policy_code,
        version=revision.version,
        levels=[level.as_document() for level in revision.levels],
        allow_self_approval=revision.allow_self_approval,
        document_digest=policy_document_digest(revision),
    )
    db.add(row)
    db.flush()
    return row


def _platform_policy(db: Session, code: str, version: int) -> PolicyRevision:
    row = db.execute(
        select(PlatformApprovalPolicy).where(
            PlatformApprovalPolicy.policy_code == code,
            PlatformApprovalPolicy.version == version,
        )
    ).scalar_one_or_none()
    if row is None:
        raise PolicyNotFound(f"no platform policy {code} v{version}")
    return _revision_of(
        row.levels, row.policy_code, row.version, row.allow_self_approval
    )


def _platform_request(
    db: Session, request_id: UUID, *, lock: bool = False
) -> PlatformApprovalRequest:
    query = select(PlatformApprovalRequest).where(
        PlatformApprovalRequest.id == request_id
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    row = db.execute(query).scalar_one_or_none()
    if row is None:
        raise PolicyNotFound(f"no platform approval request {request_id}")
    return row


def _platform_decisions(
    db: Session, request_id: UUID
) -> tuple[PlatformApprovalDecision, ...]:
    return tuple(
        db.execute(
            select(PlatformApprovalDecision)
            .where(PlatformApprovalDecision.request_id == request_id)
            .order_by(PlatformApprovalDecision.decided_at, PlatformApprovalDecision.id)
        )
        .scalars()
        .all()
    )


def request_platform_approval(
    db: Session,
    *,
    policy_code: str,
    policy_version: int,
    subject_type: str,
    subject_id: str,
    content_digest: str,
    requested_by: UUID,
    idempotency_key: str,
) -> ApprovalOutcome:
    """Open a control-plane approval request against an exact policy revision."""
    validate_digest(content_digest)
    revision = _platform_policy(db, policy_code, policy_version)

    existing = db.execute(
        select(PlatformApprovalRequest).where(
            PlatformApprovalRequest.idempotency_key == idempotency_key
        )
    ).scalar_one_or_none()
    if existing is not None:
        if (
            existing.content_digest != content_digest
            or existing.policy_code != policy_code
            or existing.policy_version != policy_version
            or existing.subject_type != subject_type
            or existing.subject_id != subject_id
            or existing.requested_by != requested_by
        ):
            raise ContentChanged(
                f"idempotency key {idempotency_key!r} was used for different "
                "content, subject, requester or policy revision"
            )
        return _platform_outcome(db, existing, revision, events=())

    row = PlatformApprovalRequest(
        policy_code=policy_code,
        policy_version=policy_version,
        subject_type=subject_type,
        subject_id=subject_id,
        content_digest=content_digest,
        requested_by=requested_by,
        state=str(ApprovalState.PENDING),
        current_level=1,
        idempotency_key=idempotency_key,
    )
    db.add(row)
    db.flush()
    event = _event(
        state=ApprovalState.PENDING,
        request_id=row.id,
        subject_type=subject_type,
        subject_id=subject_id,
        policy_code=policy_code,
        policy_version=policy_version,
        content_digest=content_digest,
    )
    return _platform_outcome(db, row, revision, events=(event,))


def record_platform_decision(
    db: Session,
    *,
    request_id: UUID,
    actor: Actor,
    action: DecisionAction,
    content_digest: str,
    comment: str | None = None,
    delegated_from: UUID | None = None,
) -> ApprovalOutcome:
    """Record one immutable control-plane decision and re-evaluate."""
    try:
        action = DecisionAction(action)  # plain text must not slip past `is`
    except ValueError as error:
        raise ApprovalError(f"{action!r} is not a decision") from error
    if action not in (DecisionAction.APPROVE, DecisionAction.REJECT):
        raise ApprovalError(f"{action} is not a policy request decision")
    request = _platform_request(db, request_id, lock=True)
    if request.state != str(ApprovalState.PENDING):
        raise RequestNotPending(f"request {request_id} is {request.state}, not pending")
    if request.content_digest != content_digest:
        raise ContentChanged(
            f"request {request_id} was opened for {request.content_digest}, but "
            f"the decision presents {content_digest} — the content changed, so "
            "the prior approval no longer applies"
        )

    revision = _platform_policy(db, *_policy_ref(request))
    decisions = _recorded(_platform_decisions(db, request_id))

    # The control plane holds no delegation records, so any delegated vote is
    # refused there.
    recorded = False
    principal = rules.check_delegation(
        revision.level(request.current_level),
        actor=actor,
        delegated_from=delegated_from,
        requested_by=request.requested_by,
        delegation_recorded=recorded,
    )
    own_approval = action is DecisionAction.APPROVE and request.requested_by in (
        actor.actor_id,
        principal.actor_id,
    )

    if action is DecisionAction.APPROVE:
        rules.authorise_approval(
            revision,
            current_level=request.current_level,
            actor=actor,
            requested_by=request.requested_by,
            decisions=decisions,
            principal=principal,
        )
        if own_approval and not (comment or "").strip():
            raise ReasonRequired("approving your own request needs a reason")
    else:
        # A rejection needs eligibility for the level, but neither quorum nor a
        # self-approval check: refusing your own request is always permitted.
        level = revision.level(request.current_level)
        rules.check_not_duplicate(
            level,
            actor=actor,
            decisions=decisions,
            delegated_from=delegated_from,
        )
        rules.check_eligibility(level, principal)
        rules.check_mfa(level, actor)

    db.add(
        PlatformApprovalDecision(
            request_id=request_id,
            level=request.current_level,
            actor_id=actor.actor_id,
            action=str(action),
            comment=comment,
            delegated_from=delegated_from,
            mfa_verified=actor.mfa_verified,
            decided_at=datetime.now(UTC),
        )
    )
    db.flush()

    if action is DecisionAction.REJECT:
        request.state = str(ApprovalState.REJECTED)
        request.completed_at = database_now(db)
        request.note = comment
        db.flush()
        return _platform_outcome(db, request, revision, events=(_state_event(request),))

    updated = _recorded(_platform_decisions(db, request_id))
    evaluation = rules.evaluate(
        revision,
        state=ApprovalState.PENDING,
        current_level=request.current_level,
        decisions=updated,
    )
    request.current_level = evaluation.current_level
    if evaluation.state is ApprovalState.APPROVED:
        request.state = str(ApprovalState.APPROVED)
        request.completed_at = database_now(db)
        db.flush()
        return _platform_outcome(db, request, revision, events=(_state_event(request),))
    db.flush()
    return _platform_outcome(db, request, revision, events=())


def cancel_platform_request(
    db: Session, *, request_id: UUID, cancelled_by: UUID, reason: str
) -> ApprovalOutcome:
    """Cancel a pending control-plane request. Requester-only."""
    request = _platform_request(db, request_id, lock=True)
    if request.state != str(ApprovalState.PENDING):
        raise RequestNotPending(f"request {request_id} is {request.state}, not pending")
    if request.requested_by != cancelled_by:
        raise NotRequester("only the original requester may cancel this request")
    request.state = str(ApprovalState.CANCELLED)
    request.completed_at = database_now(db)
    request.note = reason
    db.flush()
    revision = _platform_policy(db, *_policy_ref(request))
    return _platform_outcome(db, request, revision, events=(_state_event(request),))


def evaluate_platform_approval(db: Session, *, request_id: UUID) -> Evaluation:
    """Is this control-plane request approved, and is that still valid?"""
    request = _platform_request(db, request_id)
    revision = _platform_policy(db, *_policy_ref(request))
    return rules.evaluate(
        revision,
        state=ApprovalState(request.state),
        current_level=request.current_level,
        decisions=_recorded(_platform_decisions(db, request_id)),
    )


def _platform_outcome(
    db: Session,
    request: PlatformApprovalRequest,
    revision: PolicyRevision,
    *,
    events: tuple[ApprovalEvent, ...],
) -> ApprovalOutcome:
    evaluation = rules.evaluate(
        revision,
        state=ApprovalState(request.state),
        current_level=request.current_level,
        decisions=_recorded(_platform_decisions(db, request.id)),
    )
    return ApprovalOutcome(request.id, evaluation, events)


# ── Reads ───────────────────────────────────────────────────────────────────
#
# The queue and detail contracts a browser surface needs, on the same two
# explicitly named planes as everything else here. No `platform=` flag: a caller
# states which security context it is in by naming the function.
#
# They live in THIS module for the same reason the writes do. The consuming
# assembly owns the operator workflow; this module owns `mod_approvals`. The
# moment a consumer writes its own `select(ApprovalRequest)` it has taken a
# second read authority over a schema it does not own, and every column rename
# becomes a cross-repository break — while the eligibility rules, which are the
# whole point of the module, would quietly acquire a second implementation in a
# template.


def _policy_view(row: ApprovalPolicy | PlatformApprovalPolicy) -> PolicyView:
    revision = _revision_of(
        row.levels, row.policy_code, row.version, row.allow_self_approval
    )
    return PolicyView(
        id=row.id,
        policy_code=row.policy_code,
        version=row.version,
        levels=revision.levels,
        allow_self_approval=row.allow_self_approval,
        document_digest=row.document_digest,
        published_at=row.created_at,
    )


def _request_view(row: ApprovalRequest | PlatformApprovalRequest) -> RequestView:
    policy_code, policy_version = _policy_ref(row)
    return RequestView(
        id=row.id,
        policy_code=policy_code,
        policy_version=policy_version,
        subject_type=row.subject_type,
        subject_id=row.subject_id,
        content_digest=row.content_digest,
        requested_by=row.requested_by,
        state=ApprovalState(row.state),
        current_level=row.current_level,
        idempotency_key=row.idempotency_key,
        note=row.note,
        opened_at=row.created_at,
        completed_at=row.completed_at,
    )


def _decision_view(
    row: ApprovalDecision | PlatformApprovalDecision,
    requested_by: UUID | None = None,
) -> DecisionView:
    return DecisionView(
        id=row.id,
        request_id=row.request_id,
        level=row.level,
        actor_id=row.actor_id,
        action=DecisionAction(row.action),
        comment=row.comment,
        delegated_from=row.delegated_from,
        mfa_verified=row.mfa_verified,
        decided_at=row.decided_at,
        # The platform table stores no mark; it follows from the requester.
        own_approval=row.own_approval
        if isinstance(row, ApprovalDecision)
        else row.action == str(DecisionAction.APPROVE) and row.actor_id == requested_by,
    )


def _filter_conditions(
    model: type[ApprovalRequest] | type[PlatformApprovalRequest],
    criteria: RequestFilter,
) -> list[ColumnElement[bool]]:
    conditions: list[ColumnElement[bool]] = []
    if criteria.state is not None:
        conditions.append(model.state == str(criteria.state))
    if criteria.policy_code is not None:
        conditions.append(model.policy_code == criteria.policy_code)
    if criteria.subject_type is not None:
        conditions.append(model.subject_type == criteria.subject_type)
    if criteria.subject_id is not None:
        conditions.append(model.subject_id == criteria.subject_id)
    if criteria.requested_by is not None:
        conditions.append(model.requested_by == criteria.requested_by)
    return conditions


def _permitted(
    revision: PolicyRevision,
    request: ApprovalRequest | PlatformApprovalRequest,
    decisions: tuple[RecordedDecision, ...],
    viewer: Actor,
    *,
    delegation_recorded: bool = False,
) -> tuple[
    tuple[RequestAction, ...],
    tuple[ActionRefusal, ...],
    tuple[RequestAction, ...],
]:
    """What this viewer may do, decided by the SAME rules the writes enforce.

    Not a parallel judgement: `authorise_approval` and the three rejection
    checks below are the exact calls `record_*_decision` makes, so a screen can
    never offer an action the write path would refuse, and can never hide one it
    would allow. A second implementation in a template would disagree the first
    moment a quorum was reached between the render and the click.
    """
    if request.state != str(ApprovalState.PENDING):
        return (), (), ()

    actions: list[RequestAction] = []
    delegated: list[RequestAction] = []
    refusals: list[ActionRefusal] = []
    level: ApprovalLevel = revision.level(request.current_level)

    def approve(principal: Actor) -> None:
        rules.authorise_approval(
            revision,
            current_level=request.current_level,
            actor=viewer,
            requested_by=request.requested_by,
            decisions=decisions,
            principal=principal,
        )

    def reject(principal: Actor) -> None:
        # A rejection needs eligibility for the level but neither quorum nor a
        # self-approval check: the same asymmetry `record_*_decision` applies,
        # because refusing your own request is always permitted.
        rules.check_not_duplicate(
            level,
            actor=viewer,
            decisions=decisions,
            delegated_from=principal.actor_id,
        )
        rules.check_eligibility(level, principal)
        rules.check_mfa(level, viewer)

    def refusal_for(check: Callable[[Actor], None]) -> ApprovalError | None:
        """None when the viewer may act, in their own right or, failing that,
        for a delegator: then `delegated_from` is noted."""
        try:
            check(viewer)
        except ApprovalError as own:
            if viewer.delegator is None:
                return own
            try:
                check(
                    rules.check_delegation(
                        level,
                        actor=viewer,
                        delegated_from=viewer.delegator.actor_id,
                        requested_by=request.requested_by,
                        delegation_recorded=delegation_recorded,
                    )
                )
            except ApprovalError:
                return own
            delegated.append(
                RequestAction.APPROVE if check is approve else RequestAction.REJECT
            )
        return None

    for action, check in (
        (RequestAction.APPROVE, approve),
        (RequestAction.REJECT, reject),
    ):
        refusal = refusal_for(check)
        if refusal is None:
            actions.append(action)
        else:
            refusals.append(
                ActionRefusal(
                    action=action,
                    code=type(refusal).__name__,
                    detail=str(refusal),
                )
            )

    if request.requested_by == viewer.actor_id:
        actions.append(RequestAction.CANCEL)
    else:
        refusals.append(
            ActionRefusal(
                action=RequestAction.CANCEL,
                code=NotRequester.__name__,
                detail="only the original requester may cancel this request",
            )
        )
    return tuple(actions), tuple(refusals), tuple(delegated)


def list_tenant_requests(
    db: Session, *, tenant_id: UUID, filter: RequestFilter | None = None
) -> RequestPage:
    """One page of tenant requests matching a typed, closed filter.

    Ordering is by `(created_at, id)`, a total order. Not `created_at` alone:
    requests opened in one transaction share a timestamp, and a pager over an
    unstable order shows one row twice and skips another as the queue moves
    under it — which reads as data loss rather than as a sorting bug.
    """
    criteria = filter if filter is not None else RequestFilter()
    conditions = [
        ApprovalRequest.tenant_id == tenant_id,
        # Process-run requests are read through the process surface.
        ApprovalRequest.policy_code.is_not(None),
        *_filter_conditions(ApprovalRequest, criteria),
    ]
    total = db.execute(
        select(func.count()).select_from(ApprovalRequest).where(*conditions)
    ).scalar_one()
    rows = (
        db.execute(
            select(ApprovalRequest)
            .where(*conditions)
            .order_by(ApprovalRequest.created_at, ApprovalRequest.id)
            .offset((criteria.page - 1) * criteria.page_size)
            .limit(criteria.page_size)
        )
        .scalars()
        .all()
    )
    return RequestPage(
        requests=tuple(_request_view(row) for row in rows),
        total=int(total),
        page=criteria.page,
        page_size=criteria.page_size,
    )


def list_platform_requests(
    db: Session, *, filter: RequestFilter | None = None
) -> RequestPage:
    """One page of control-plane requests. Same contract, no tenant."""
    criteria = filter if filter is not None else RequestFilter()
    conditions = _filter_conditions(PlatformApprovalRequest, criteria)
    total = db.execute(
        select(func.count()).select_from(PlatformApprovalRequest).where(*conditions)
    ).scalar_one()
    rows = (
        db.execute(
            select(PlatformApprovalRequest)
            .where(*conditions)
            .order_by(PlatformApprovalRequest.created_at, PlatformApprovalRequest.id)
            .offset((criteria.page - 1) * criteria.page_size)
            .limit(criteria.page_size)
        )
        .scalars()
        .all()
    )
    return RequestPage(
        requests=tuple(_request_view(row) for row in rows),
        total=int(total),
        page=criteria.page,
        page_size=criteria.page_size,
    )


def tenant_decision_history(
    db: Session, *, tenant_id: UUID, request_id: UUID
) -> tuple[DecisionView, ...]:
    """Every decision on one tenant request, oldest first."""
    return tuple(
        _decision_view(row) for row in _tenant_decisions(db, tenant_id, request_id)
    )


def get_tenant_withdrawal(
    db: Session, *, tenant_id: UUID, request_id: UUID
) -> WithdrawalEvidence | None:
    """Read the immutable withdrawal record, if an approval was withdrawn."""
    row = db.execute(
        select(ApprovalWithdrawal).where(
            ApprovalWithdrawal.tenant_id == tenant_id,
            ApprovalWithdrawal.request_id == request_id,
        )
    ).scalar_one_or_none()
    return _withdrawal_evidence(row) if row is not None else None


def platform_decision_history(
    db: Session, *, request_id: UUID
) -> tuple[DecisionView, ...]:
    """Every decision on one control-plane request, oldest first."""
    requester = db.scalar(
        select(PlatformApprovalRequest.requested_by).where(
            PlatformApprovalRequest.id == request_id
        )
    )
    return tuple(
        _decision_view(row, requester) for row in _platform_decisions(db, request_id)
    )


def get_platform_withdrawal(
    db: Session, *, request_id: UUID
) -> WithdrawalEvidence | None:
    """Read the immutable platform withdrawal record, if present."""
    row = db.execute(
        select(PlatformApprovalWithdrawal).where(
            PlatformApprovalWithdrawal.request_id == request_id
        )
    ).scalar_one_or_none()
    return _withdrawal_evidence(row) if row is not None else None


def get_tenant_request(
    db: Session, *, tenant_id: UUID, request_id: UUID, viewer: Actor | None = None
) -> RequestDetail | None:
    """One tenant request, its policy, its history, and this viewer's actions.

    `evaluation` is re-derived from the policy revision and the recorded
    decisions rather than read off the stored `state` column, so the detail
    shows what the rules say and not what a row last happened to be set to.
    """
    row = db.execute(
        select(ApprovalRequest).where(
            ApprovalRequest.tenant_id == tenant_id, ApprovalRequest.id == request_id
        )
    ).scalar_one_or_none()
    if row is None:
        return None
    _policy_ref(row)
    policy_row = db.execute(
        select(ApprovalPolicy).where(
            ApprovalPolicy.tenant_id == tenant_id,
            ApprovalPolicy.policy_code == row.policy_code,
            ApprovalPolicy.version == row.policy_version,
        )
    ).scalar_one_or_none()
    if policy_row is None:
        # Fail CLOSED, exactly as `_tenant_policy` does. A detail screen that
        # rendered a request whose policy revision cannot be found would be
        # showing an approval nobody can evaluate.
        raise PolicyNotFound(
            f"no tenant policy {row.policy_code} v{row.policy_version}"
        )
    decision_rows = _tenant_decisions(db, tenant_id, request_id)
    revision = _revision_of(
        policy_row.levels,
        policy_row.policy_code,
        policy_row.version,
        policy_row.allow_self_approval,
    )
    recorded = _recorded(decision_rows)
    evaluation = rules.evaluate(
        revision,
        state=ApprovalState(row.state),
        current_level=row.current_level,
        decisions=recorded,
    )
    actions: tuple[RequestAction, ...] = ()
    refusals: tuple[ActionRefusal, ...] = ()
    delegated: tuple[RequestAction, ...] = ()
    if viewer is not None:
        actions, refusals, delegated = _permitted(
            revision,
            row,
            recorded,
            viewer,
            # Read without the vote's row lock: a screen changes nothing.
            delegation_recorded=viewer.delegator is not None
            and viewer.delegator.actor_id
            in active_delegators(db, tenant_id=tenant_id, to_person=viewer.actor_id),
        )
    return RequestDetail(
        request=_request_view(row),
        policy=_policy_view(policy_row),
        decisions=tuple(_decision_view(item) for item in decision_rows),
        evaluation=evaluation,
        delegated_actions=delegated,
        permitted_actions=actions,
        refusals=refusals,
        withdrawal=get_tenant_withdrawal(
            db, tenant_id=tenant_id, request_id=request_id
        ),
    )


def hold_platform_approval(
    db: Session,
    *,
    request_id: UUID,
    subject_type: str,
    subject_id: str,
    content_digest: str,
) -> HeldPlatformApproval:
    """Vouch that a platform approval stands, and keep it standing until commit.

    Locks the request row FOR SHARE and validates, under that lock, that it names
    exactly this subject and digest, is APPROVED (not withdrawn), was completed,
    and carries at least one approve decision. The lock is released only when the
    CALLER's transaction ends; this function never commits.

    It is the synchronous barrier for any transition that depends on the
    approval (plan approval, rollout, dispatch in `dotmac-deployment-control`).
    `withdraw_platform_approval` locks the same row FOR UPDATE, so a composing
    caller that holds this, performs its transition, and commits in ONE
    transaction gets exactly two orderings: the withdrawal committed first and
    this refuses (`WITHDRAWN`), or the withdrawal waits until the dependent
    transition has committed and is then delivered as an event. A check made
    without the lock, however late, leaves a window between reading "approved"
    and committing the transition.

    Refuses with `ApprovalNotHeld` carrying an `ApprovalHoldRefusal` code, and
    only with that: a malformed digest is `MALFORMED_DIGEST`, not the generic
    `ContentChanged` the digest validator raises elsewhere, so a composing
    transition can branch on one closed vocabulary.

    The returned `HeldPlatformApproval` is EVIDENCE, not the lock. The lock lives
    only in the caller's open transaction: carrying the value past a commit, or
    into another session, carries no protection at all.
    """
    try:
        validate_digest(content_digest)
    except ContentChanged as malformed:
        raise ApprovalNotHeld(
            ApprovalHoldRefusal.MALFORMED_DIGEST, str(malformed)
        ) from malformed
    row = db.execute(
        select(PlatformApprovalRequest)
        .where(PlatformApprovalRequest.id == request_id)
        .with_for_update(read=True)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if row is None:
        raise ApprovalNotHeld(
            ApprovalHoldRefusal.REQUEST_NOT_FOUND,
            f"no platform approval request {request_id}",
        )
    if row.subject_type != subject_type or row.subject_id != subject_id:
        raise ApprovalNotHeld(
            ApprovalHoldRefusal.SUBJECT_MISMATCH,
            f"platform approval request {request_id} does not name this subject",
        )
    if row.content_digest != content_digest:
        raise ApprovalNotHeld(
            ApprovalHoldRefusal.DIGEST_MISMATCH,
            f"platform approval request {request_id} approved different content",
        )
    if row.state == str(ApprovalState.WITHDRAWN):
        raise ApprovalNotHeld(
            ApprovalHoldRefusal.WITHDRAWN,
            f"platform approval request {request_id} was withdrawn",
        )
    if row.state != str(ApprovalState.APPROVED) or row.completed_at is None:
        raise ApprovalNotHeld(
            ApprovalHoldRefusal.NOT_APPROVED,
            f"platform approval request {request_id} is {row.state}, not approved",
        )
    approvers = tuple(
        db.scalars(
            select(PlatformApprovalDecision.actor_id)
            .where(
                PlatformApprovalDecision.request_id == request_id,
                PlatformApprovalDecision.action == str(DecisionAction.APPROVE),
            )
            .order_by(PlatformApprovalDecision.decided_at, PlatformApprovalDecision.id)
        )
    )
    if not approvers:
        raise ApprovalNotHeld(
            ApprovalHoldRefusal.NO_APPROVE_DECISION,
            f"platform approval request {request_id} is approved without an "
            "approve decision",
        )
    return HeldPlatformApproval(
        request_id=row.id,
        subject_type=row.subject_type,
        subject_id=row.subject_id,
        content_digest=row.content_digest,
        policy_code=_policy_ref(row)[0],
        policy_version=_policy_ref(row)[1],
        decided_at=row.completed_at,
        approver_ids=approvers,
    )


def hold_tenant_approval(
    db: Session,
    *,
    tenant_id: UUID,
    request_id: UUID,
    subject_type: str,
    subject_id: str,
    content_digest: str,
) -> HeldTenantApproval:
    """Vouch that a tenant approval stands, and keep it standing until commit.

    The tenant twin of `hold_platform_approval`: it locks the request FOR SHARE,
    so a withdrawal (which locks FOR UPDATE) either committed first and this
    refuses, or waits for the caller's transaction. Never commits.
    """
    try:
        validate_digest(content_digest)
    except ContentChanged as malformed:
        raise ApprovalNotHeld(
            ApprovalHoldRefusal.MALFORMED_DIGEST, str(malformed)
        ) from malformed
    row = db.execute(
        select(ApprovalRequest)
        .where(
            ApprovalRequest.tenant_id == tenant_id,
            ApprovalRequest.id == request_id,
        )
        .with_for_update(read=True)
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if row is None or row.policy_code is None:
        raise ApprovalNotHeld(
            ApprovalHoldRefusal.REQUEST_NOT_FOUND,
            f"no tenant approval request {request_id}",
        )
    if row.subject_type != subject_type or row.subject_id != subject_id:
        raise ApprovalNotHeld(
            ApprovalHoldRefusal.SUBJECT_MISMATCH,
            f"tenant approval request {request_id} does not name this subject",
        )
    if row.content_digest != content_digest:
        raise ApprovalNotHeld(
            ApprovalHoldRefusal.DIGEST_MISMATCH,
            f"tenant approval request {request_id} approved different content",
        )
    if row.state == str(ApprovalState.WITHDRAWN):
        raise ApprovalNotHeld(
            ApprovalHoldRefusal.WITHDRAWN,
            f"tenant approval request {request_id} was withdrawn",
        )
    if row.state != str(ApprovalState.APPROVED) or row.completed_at is None:
        raise ApprovalNotHeld(
            ApprovalHoldRefusal.NOT_APPROVED,
            f"tenant approval request {request_id} is {row.state}, not approved",
        )
    approvers = tuple(
        decision.actor_id
        for decision in _tenant_decisions(db, tenant_id, request_id)
        if decision.action == str(DecisionAction.APPROVE)
    )
    if not approvers:
        raise ApprovalNotHeld(
            ApprovalHoldRefusal.NO_APPROVE_DECISION,
            f"tenant approval request {request_id} is approved without an "
            "approve decision",
        )
    policy_code, policy_version = _policy_ref(row)
    return HeldTenantApproval(
        tenant_id=tenant_id,
        request_id=row.id,
        subject_type=row.subject_type,
        subject_id=row.subject_id,
        content_digest=row.content_digest,
        policy_code=policy_code,
        policy_version=policy_version,
        decided_at=row.completed_at,
        approver_ids=approvers,
    )


def get_platform_request(
    db: Session, *, request_id: UUID, viewer: Actor | None = None
) -> RequestDetail | None:
    """One control-plane request. Same contract, no tenant."""
    row = db.execute(
        select(PlatformApprovalRequest).where(PlatformApprovalRequest.id == request_id)
    ).scalar_one_or_none()
    if row is None:
        return None
    policy_row = db.execute(
        select(PlatformApprovalPolicy).where(
            PlatformApprovalPolicy.policy_code == row.policy_code,
            PlatformApprovalPolicy.version == row.policy_version,
        )
    ).scalar_one_or_none()
    if policy_row is None:
        raise PolicyNotFound(
            f"no platform policy {row.policy_code} v{row.policy_version}"
        )
    decision_rows = _platform_decisions(db, request_id)
    revision = _revision_of(
        policy_row.levels,
        policy_row.policy_code,
        policy_row.version,
        policy_row.allow_self_approval,
    )
    recorded = _recorded(decision_rows)
    evaluation = rules.evaluate(
        revision,
        state=ApprovalState(row.state),
        current_level=row.current_level,
        decisions=recorded,
    )
    actions: tuple[RequestAction, ...] = ()
    refusals: tuple[ActionRefusal, ...] = ()
    if viewer is not None:
        actions, refusals, _ = _permitted(revision, row, recorded, viewer)
    return RequestDetail(
        request=_request_view(row),
        policy=_policy_view(policy_row),
        decisions=tuple(
            _decision_view(item, row.requested_by) for item in decision_rows
        ),
        evaluation=evaluation,
        permitted_actions=actions,
        refusals=refusals,
        withdrawal=get_platform_withdrawal(db, request_id=request_id),
    )


def get_tenant_policy(
    db: Session, *, tenant_id: UUID, policy_code: str, version: int
) -> PolicyView | None:
    """One published tenant policy revision, or nothing."""
    row = db.execute(
        select(ApprovalPolicy).where(
            ApprovalPolicy.tenant_id == tenant_id,
            ApprovalPolicy.policy_code == policy_code,
            ApprovalPolicy.version == version,
        )
    ).scalar_one_or_none()
    return _policy_view(row) if row is not None else None


def get_platform_policy(
    db: Session, *, policy_code: str, version: int
) -> PolicyView | None:
    """One published control-plane policy revision, or nothing."""
    row = db.execute(
        select(PlatformApprovalPolicy).where(
            PlatformApprovalPolicy.policy_code == policy_code,
            PlatformApprovalPolicy.version == version,
        )
    ).scalar_one_or_none()
    return _policy_view(row) if row is not None else None


def list_tenant_policy_versions(
    db: Session, *, tenant_id: UUID, policy_code: str
) -> tuple[PolicyView, ...]:
    """Every published revision of one tenant policy, oldest version first.

    Ordered by `version`, which a unique constraint already makes total — a
    policy history that reordered itself between two renders would not be a
    history.
    """
    rows = (
        db.execute(
            select(ApprovalPolicy)
            .where(
                ApprovalPolicy.tenant_id == tenant_id,
                ApprovalPolicy.policy_code == policy_code,
            )
            .order_by(ApprovalPolicy.version)
        )
        .scalars()
        .all()
    )
    return tuple(_policy_view(row) for row in rows)


def list_platform_policy_versions(
    db: Session, *, policy_code: str
) -> tuple[PolicyView, ...]:
    """Every published revision of one control-plane policy."""
    rows = (
        db.execute(
            select(PlatformApprovalPolicy)
            .where(PlatformApprovalPolicy.policy_code == policy_code)
            .order_by(PlatformApprovalPolicy.version)
        )
        .scalars()
        .all()
    )
    return tuple(_policy_view(row) for row in rows)


__all__ = [
    "ApprovalOutcome",
    "cancel_platform_request",
    "cancel_tenant_request",
    "evaluate_platform_approval",
    "evaluate_tenant_approval",
    "get_platform_policy",
    "get_platform_request",
    "hold_platform_approval",
    "hold_tenant_approval",
    "get_platform_withdrawal",
    "get_tenant_policy",
    "get_tenant_request",
    "get_tenant_withdrawal",
    "list_platform_policy_versions",
    "list_platform_requests",
    "list_tenant_policy_versions",
    "list_tenant_requests",
    "platform_decision_history",
    "policy_document_digest",
    "publish_platform_policy_version",
    "publish_tenant_policy_version",
    "record_platform_decision",
    "record_tenant_decision",
    "request_platform_approval",
    "request_tenant_approval",
    "tenant_decision_history",
]
