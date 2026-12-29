"""Delegation is checked, own approval needs a reason, repeated keys compare all.

SQLite, so this proves the rules and not the row lock or the grants; those are
in `tests/test_approvals_isolation.py`.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from dotmac_approvals import module
from dotmac_approvals.contracts import (
    Actor,
    ApprovalError,
    ApprovalHoldRefusal,
    ApprovalLevel,
    ApprovalNotHeld,
    ApprovalState,
    ApproverKind,
    ContentChanged,
    DecisionAction,
    DelegationRefused,
    DuplicateDecision,
    PermissionRefused,
    PolicyRevision,
    ReasonRequired,
    RequestAction,
    SelfApprovalRefused,
    SoDRule,
    SoDViolation,
)
from dotmac_approvals.delegations import create_delegation, revoke_delegation
from dotmac_approvals.models import (
    ApprovalDecision,
    ApprovalDelegation,
    ApprovalPolicy,
    ApprovalRequest,
    ApprovalWithdrawal,
    PlatformApprovalDecision,
    PlatformApprovalPolicy,
    PlatformApprovalRequest,
)
from dotmac_approvals.service import (
    get_tenant_request,
    hold_tenant_approval,
    platform_decision_history,
    publish_platform_policy_version,
    publish_tenant_policy_version,
    record_platform_decision,
    record_tenant_decision,
    request_platform_approval,
    request_tenant_approval,
    tenant_decision_history,
)
from dotmac_kernel import display, source_applications
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.models import AccessHold
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

TENANT = uuid.uuid4()
REQUESTER = uuid.uuid4()
OWNER = uuid.uuid4()
DELEGATE = uuid.uuid4()
ROLE = uuid.uuid4()
DIGEST = "sha256:" + "a" * 64
TODAY = datetime.now(UTC).date()


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    monkeypatch.setattr(source_applications, "_host_application", "starter")
    monkeypatch.setattr(
        display, "load_display", lambda db, tenant_id: SimpleNamespace(timezone=UTC)
    )
    install_audit_actions(AuditActionRegistry.from_manifests([module]))
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_approvals": None}},
    )
    for model in (
        ApprovalPolicy,
        ApprovalRequest,
        ApprovalDecision,
        ApprovalWithdrawal,
        AccessHold,  # a stand-in under a hold does not count
        ApprovalDelegation,
        PlatformApprovalPolicy,
        PlatformApprovalRequest,
        PlatformApprovalDecision,
        AuditEvent,
    ):
        model.__table__.create(engine)
    with Session(engine) as session:
        yield session


class Permissions:
    def __init__(self, *holders: uuid.UUID) -> None:
        self.holders = set(holders)

    def holds(self, person_id: uuid.UUID, permission: str) -> bool:
        return person_id in self.holders


def _revision(
    *, delegation: bool = True, self_approval: bool = False, quorum: int = 1
) -> PolicyRevision:
    return PolicyRevision(
        policy_code="journal",
        version=1,
        allow_self_approval=self_approval,
        levels=(
            ApprovalLevel(
                sequence=1,
                approver_kind=ApproverKind.USER,
                approver_id=str(OWNER),
                allow_delegation=delegation,
                quorum=quorum,
            ),
        ),
    )


def _open(db: Session, *, requested_by: uuid.UUID = REQUESTER) -> uuid.UUID:
    return request_tenant_approval(
        db,
        tenant_id=TENANT,
        policy_code="journal",
        policy_version=1,
        subject_type="accounting.journal",
        subject_id="j1",
        content_digest=DIGEST,
        requested_by=requested_by,
        idempotency_key="k",
    ).request_id


def _delegate(db: Session, *, days: int = 0, to: uuid.UUID = DELEGATE) -> uuid.UUID:
    return create_delegation(
        db,
        tenant_id=TENANT,
        created_by=OWNER,
        from_person=OWNER,
        to_person=to,
        starts_on=TODAY + timedelta(days=days),
        ends_on=TODAY + timedelta(days=days),
        permissions=Permissions(),
    ).id


def _vote(
    db: Session,
    request_id: uuid.UUID,
    actor: Actor,
    *,
    delegated_from: uuid.UUID | None = None,
    comment: str | None = None,
    action: DecisionAction = DecisionAction.APPROVE,
):
    return record_tenant_decision(
        db,
        tenant_id=TENANT,
        request_id=request_id,
        actor=actor,
        action=action,
        content_digest=DIGEST,
        comment=comment,
        delegated_from=delegated_from,
    )


def _acting(actor_id: uuid.UUID = DELEGATE) -> Actor:
    return Actor(actor_id=actor_id, delegator=Actor(actor_id=OWNER))


def test_a_recorded_delegate_may_vote_and_history_names_both(db: Session) -> None:
    publish_tenant_policy_version(db, tenant_id=TENANT, revision=_revision())
    _delegate(db)
    request_id = _open(db)
    assert _vote(db, request_id, _acting(), delegated_from=OWNER).state is (
        ApprovalState.APPROVED
    )
    (vote,) = tenant_decision_history(db, tenant_id=TENANT, request_id=request_id)
    assert (vote.actor_id, vote.delegated_from) == (DELEGATE, OWNER)


def test_an_unrecorded_delegation_is_refused(db: Session) -> None:
    publish_tenant_policy_version(db, tenant_id=TENANT, revision=_revision())
    with pytest.raises(DelegationRefused):
        _vote(db, _open(db), _acting(), delegated_from=OWNER)


@pytest.mark.parametrize("days", [-1, 1])
def test_an_expired_or_future_delegation_is_refused(db: Session, days: int) -> None:
    publish_tenant_policy_version(db, tenant_id=TENANT, revision=_revision())
    _delegate(db, days=days)
    with pytest.raises(DelegationRefused):
        _vote(db, _open(db), _acting(), delegated_from=OWNER)


def test_a_revoked_delegation_is_refused(db: Session) -> None:
    publish_tenant_policy_version(db, tenant_id=TENANT, revision=_revision())
    delegation = _delegate(db)
    revoke_delegation(
        db,
        tenant_id=TENANT,
        delegation_id=delegation,
        revoked_by=OWNER,
        permissions=Permissions(),
    )
    with pytest.raises(DelegationRefused):
        _vote(db, _open(db), _acting(), delegated_from=OWNER)


def test_a_level_that_forbids_delegation_refuses_it(db: Session) -> None:
    publish_tenant_policy_version(
        db, tenant_id=TENANT, revision=_revision(delegation=False)
    )
    _delegate(db)
    with pytest.raises(DelegationRefused):
        _vote(db, _open(db), _acting(), delegated_from=OWNER)


def test_a_delegate_cannot_approve_their_own_item(db: Session) -> None:
    publish_tenant_policy_version(
        db, tenant_id=TENANT, revision=_revision(self_approval=True)
    )
    _delegate(db)
    with pytest.raises(DelegationRefused):
        _vote(
            db,
            _open(db, requested_by=DELEGATE),
            _acting(),
            delegated_from=OWNER,
            comment="reason",
        )


def test_a_stand_in_may_decide_the_persons_own_request_with_a_reason(
    db: Session,
) -> None:
    publish_tenant_policy_version(
        db, tenant_id=TENANT, revision=_revision(self_approval=True)
    )
    _delegate(db)
    request_id = _open(db, requested_by=OWNER)
    with pytest.raises(ReasonRequired):
        _vote(db, request_id, _acting(), delegated_from=OWNER)
    _vote(db, request_id, _acting(), delegated_from=OWNER, comment="reason")
    (vote,) = tenant_decision_history(db, tenant_id=TENANT, request_id=request_id)
    assert vote.own_approval


def test_a_policy_that_wants_another_person_refuses_the_delegate_too(
    db: Session,
) -> None:
    publish_tenant_policy_version(
        db, tenant_id=TENANT, revision=_revision(self_approval=False)
    )
    _delegate(db)
    with pytest.raises(SelfApprovalRefused):
        _vote(
            db,
            _open(db, requested_by=OWNER),
            _acting(),
            delegated_from=OWNER,
            comment="reason",
        )


def test_delegator_and_delegate_count_once(db: Session) -> None:
    publish_tenant_policy_version(db, tenant_id=TENANT, revision=_revision(quorum=2))
    _delegate(db)
    request_id = _open(db)
    _vote(db, request_id, _acting(), delegated_from=OWNER)
    with pytest.raises(DuplicateDecision):
        _vote(db, request_id, Actor(actor_id=OWNER))


def test_a_delegation_cannot_be_passed_on(db: Session) -> None:
    publish_tenant_policy_version(db, tenant_id=TENANT, revision=_revision())
    _delegate(db)
    third = uuid.uuid4()
    create_delegation(
        db,
        tenant_id=TENANT,
        created_by=DELEGATE,
        from_person=DELEGATE,
        to_person=third,
        starts_on=TODAY,
        ends_on=TODAY,
        permissions=Permissions(),
    )
    with pytest.raises(DelegationRefused):
        _vote(db, _open(db), _acting(third), delegated_from=OWNER)


def test_recording_a_delegation_for_another_needs_permission(db: Session) -> None:
    with pytest.raises(PermissionRefused):
        create_delegation(
            db,
            tenant_id=TENANT,
            created_by=DELEGATE,
            from_person=OWNER,
            to_person=DELEGATE,
            starts_on=TODAY,
            ends_on=TODAY,
            permissions=Permissions(),
        )


def test_the_control_plane_refuses_every_delegated_vote(db: Session) -> None:
    publish_platform_policy_version(db, revision=_revision())
    request_id = request_platform_approval(
        db,
        policy_code="journal",
        policy_version=1,
        subject_type="fleet.plan",
        subject_id="p",
        content_digest=DIGEST,
        requested_by=REQUESTER,
        idempotency_key="p",
    ).request_id
    with pytest.raises(DelegationRefused):
        record_platform_decision(
            db,
            request_id=request_id,
            actor=_acting(),
            action=DecisionAction.APPROVE,
            content_digest=DIGEST,
            delegated_from=OWNER,
        )


@pytest.mark.parametrize("comment", [None, "  "])
def test_own_approval_needs_a_reason_and_is_marked(
    db: Session, comment: str | None
) -> None:
    publish_tenant_policy_version(
        db, tenant_id=TENANT, revision=_revision(self_approval=True)
    )
    request_id = _open(db, requested_by=OWNER)
    with pytest.raises(ReasonRequired):
        _vote(db, request_id, Actor(actor_id=OWNER), comment=comment)
    _vote(db, request_id, Actor(actor_id=OWNER), comment="sole director")
    (vote,) = tenant_decision_history(db, tenant_id=TENANT, request_id=request_id)
    assert vote.own_approval


def test_send_back_is_not_a_policy_decision(db: Session) -> None:
    publish_tenant_policy_version(db, tenant_id=TENANT, revision=_revision())
    with pytest.raises(ApprovalError):
        _vote(db, _open(db), Actor(actor_id=OWNER), action=DecisionAction.SEND_BACK)


@pytest.mark.parametrize("changed", ["subject_id", "requested_by"])
def test_a_repeated_key_compares_subject_and_requester(
    db: Session, changed: str
) -> None:
    publish_tenant_policy_version(db, tenant_id=TENANT, revision=_revision())
    _open(db)
    arguments: dict[str, object] = {
        "subject_id": "j1",
        "requested_by": REQUESTER,
        changed: "other" if changed == "subject_id" else uuid.uuid4(),
    }
    with pytest.raises(ContentChanged):
        request_tenant_approval(
            db,
            tenant_id=TENANT,
            policy_code="journal",
            policy_version=1,
            subject_type="accounting.journal",
            content_digest=DIGEST,
            idempotency_key="k",
            **arguments,  # type: ignore[arg-type]
        )


def test_a_tenant_hold_vouches_only_for_the_approved_content(db: Session) -> None:
    publish_tenant_policy_version(db, tenant_id=TENANT, revision=_revision())
    request_id = _open(db)
    bound = {
        "tenant_id": TENANT,
        "request_id": request_id,
        "subject_type": "accounting.journal",
        "subject_id": "j1",
    }
    with pytest.raises(ApprovalNotHeld) as pending:
        hold_tenant_approval(db, content_digest=DIGEST, **bound)  # type: ignore[arg-type]
    assert pending.value.code is ApprovalHoldRefusal.NOT_APPROVED
    _vote(db, request_id, Actor(actor_id=OWNER))
    held = hold_tenant_approval(db, content_digest=DIGEST, **bound)  # type: ignore[arg-type]
    assert held.approver_ids == (OWNER,)


def test_a_delegate_cannot_take_two_levels_that_need_different_people(
    db: Session,
) -> None:
    publish_tenant_policy_version(
        db,
        tenant_id=TENANT,
        revision=PolicyRevision(
            policy_code="journal",
            version=1,
            levels=(
                ApprovalLevel(
                    sequence=1,
                    approver_kind=ApproverKind.USER,
                    approver_id=str(DELEGATE),
                ),
                ApprovalLevel(
                    sequence=2,
                    approver_kind=ApproverKind.USER,
                    approver_id=str(OWNER),
                    allow_delegation=True,
                    sod_rule=SoDRule.CANNOT_BE_PREVIOUS_APPROVER,
                ),
            ),
        ),
    )
    _delegate(db)
    request_id = _open(db)
    _vote(db, request_id, Actor(actor_id=DELEGATE))
    with pytest.raises(SoDViolation):
        _vote(db, request_id, _acting(), delegated_from=OWNER)


def test_a_delegation_manager_cannot_hand_a_right_to_themselves(db: Session) -> None:
    with pytest.raises(DelegationRefused):
        create_delegation(
            db,
            tenant_id=TENANT,
            created_by=DELEGATE,
            from_person=OWNER,
            to_person=DELEGATE,
            starts_on=TODAY,
            ends_on=TODAY,
            permissions=Permissions(DELEGATE),
        )


def test_a_plain_text_approve_is_checked_like_the_enum(db: Session) -> None:
    publish_tenant_policy_version(db, tenant_id=TENANT, revision=_revision())
    with pytest.raises(SelfApprovalRefused):
        _vote(
            db,
            _open(db, requested_by=OWNER),
            Actor(actor_id=OWNER),
            action="approve",  # type: ignore[arg-type]
        )


def test_a_platform_self_approval_reads_as_own_approval(db: Session) -> None:
    publish_platform_policy_version(db, revision=_revision(self_approval=True))
    request_id = request_platform_approval(
        db,
        policy_code="journal",
        policy_version=1,
        subject_type="fleet.plan",
        subject_id="p",
        content_digest=DIGEST,
        requested_by=OWNER,
        idempotency_key="p",
    ).request_id
    record_platform_decision(
        db,
        request_id=request_id,
        actor=Actor(actor_id=OWNER),
        action=DecisionAction.APPROVE,
        content_digest=DIGEST,
        comment="sole operator",
    )
    (vote,) = platform_decision_history(db, request_id=request_id)
    assert vote.own_approval


@pytest.mark.parametrize("recorded", [True, False])
def test_the_request_screen_counts_a_recorded_delegation(
    db: Session, recorded: bool
) -> None:
    publish_tenant_policy_version(db, tenant_id=TENANT, revision=_revision())
    if recorded:
        _delegate(db)
    detail = get_tenant_request(
        db, tenant_id=TENANT, request_id=_open(db), viewer=_acting()
    )
    assert detail is not None
    both = (RequestAction.APPROVE, RequestAction.REJECT) if recorded else ()
    assert (detail.permitted_actions, detail.delegated_actions) == (both, both)


def test_the_request_screen_offers_no_delegation_on_ones_own_request(
    db: Session,
) -> None:
    publish_tenant_policy_version(db, tenant_id=TENANT, revision=_revision())
    _delegate(db)
    detail = get_tenant_request(
        db,
        tenant_id=TENANT,
        request_id=_open(db, requested_by=DELEGATE),
        viewer=_acting(),
    )
    assert detail is not None
    assert detail.delegated_actions == ()
    assert detail.permitted_actions == (RequestAction.CANCEL,)
