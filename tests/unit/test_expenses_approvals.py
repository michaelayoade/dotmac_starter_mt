"""Expense claims decided through `dotmac-approvals`.

SQLite, so this proves the rules; numbering, row security, grants and the lock
order are in `tests/test_expenses_approval_postgres.py`.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal

import dotmac_expenses
import pytest
from dotmac_approvals import (
    ApprovalError,
    Condition,
    ContentChanged,
    DecisionAction,
    Definition,
    DuplicateDecision,
    InvalidDefinition,
    Operator,
    OverAuthorityLimit,
    Path,
    ProcessSettings,
    RunRefused,
    RunState,
    SelfApprovalRefused,
    Shown,
    Step,
    StepKind,
    Who,
    WhoKind,
    get_run,
    manage_cancel_run,
    publish_definition,
    record_vote,
    save_draft,
    set_authority_limit,
    set_settings,
    waiting_for,
)
from dotmac_approvals import LimitPeriod as AuthorityPeriod
from dotmac_approvals import module as approvals
from dotmac_approvals.models import (
    ApprovalDecision,
    ApprovalDelegation,
    ApprovalPolicy,
    ApprovalRequest,
    ApprovalWithdrawal,
    AuthorityLimit,
    ProcessDefinition,
    ProcessRun,
    ProcessRunStep,
    ProcessSetting,
)
from dotmac_expenses import (
    CLAIM_PROCESS,
    CLAIM_SERIES,
    PROCESSES,
    AddPolicyRule,
    ApprovedLineAmount,
    ClaimLineDraft,
    ClaimStatus,
    CreateCategory,
    CreateClaim,
    CreatePolicyRevision,
    InvalidCommand,
    InvalidLifecycle,
    LimitAction,
    LimitPeriod,
    NotPermitted,
    PolicyContext,
    PolicyTarget,
    ReviseClaim,
    add_policy_rule,
    approval,
    cancel_claim,
    cancel_claim_approval,
    complete_claim_task,
    create_category,
    create_claim,
    create_policy_revision,
    leaver_returns,
    publish_policy,
    reconcile_claim,
    reimbursement_eligibility,
    resubmit_claim,
    revise_claim,
    second,
    submit_claim_for_approval,
    vote_on_claim,
)
from dotmac_expenses.models import (
    TENANT_TABLES,
    ExpenseClaim,
    ExpensePolicyEvaluation,
    metadata_table,
)
from dotmac_files.models import TenantStoredFile
from dotmac_kernel import display, source_applications
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.idempotency_models import IdempotencyRecord
from dotmac_kernel.models import AccessHold, Party, PartyPerson, PartyType, Tenant
from dotmac_kernel.money import Money, currency
from dotmac_kernel.page_addresses import page_of
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_numbering import ensure_series
from dotmac_numbering import service as numbering_service
from dotmac_numbering.models import (
    AllocationReceipt,
    NumberSeries,
    SeriesCounter,
    SeriesFormat,
)
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import Session

from tests.expense_flow import (
    install_expense_commands,
    sign_in,
    without_row_locks,
)

TENANT = uuid.uuid4()
ADA, BOLA, FIONA, DAYO, ADMIN = (uuid.uuid4() for _ in range(5))
SCOPE = TenantScope(TENANT)
NOW = datetime(2026, 12, 22, 9, 0, tzinfo=UTC)
CONTEXT = PolicyContext()


class Organisation:
    def __init__(self) -> None:
        self.roles = {"finance": {FIONA}}
        self.permissions = {
            "approvals.authority_limit.manage": {ADMIN},
            "expenses.claims.approve": {ADA, BOLA, FIONA, DAYO},
            "approvals.process.manage_settings": {ADMIN},
            "approvals.process.publish": {ADMIN},
        }
        self.managers = {ADA: BOLA}

    def holds(self, person_id: uuid.UUID, permission: str) -> bool:
        return person_id in self.permissions.get(permission, set())

    def holders(self, permission: str) -> frozenset[uuid.UUID]:
        return frozenset(self.permissions.get(permission, set()))

    def person_exists(self, person_id: uuid.UUID) -> bool:
        return person_id in {ADA, BOLA, FIONA, DAYO, ADMIN}

    def role_holds(self, role: str, permission: str) -> bool:
        return True

    def role_members(self, role: str) -> frozenset[uuid.UUID] | None:
        members = self.roles.get(role)
        return None if members is None else frozenset(members)

    def line_above(self, person_id: uuid.UUID) -> tuple[uuid.UUID, ...]:
        line: list[uuid.UUID] = []
        one = self.managers.get(person_id)
        while one is not None and one not in line:
            line.append(one)
            one = self.managers.get(one)
        return tuple(line)


@pytest.fixture(autouse=True)
def _one_approver(monkeypatch: pytest.MonkeyPatch) -> None:
    """These say what one step does; two are test_expense_secondary_approver."""
    monkeypatch.setattr(second, "needed", stand_in(second.needed, lambda *_: False))


@pytest.fixture
def org() -> Organisation:
    return Organisation()


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    monkeypatch.setattr(source_applications, "_host_application", "starter")
    monkeypatch.setattr(
        display, "load_display", lambda db, tenant_id: type("D", (), {"timezone": UTC})
    )
    install_audit_actions(AuditActionRegistry.from_manifests([approvals]))
    install_expense_commands(monkeypatch)
    without_row_locks(monkeypatch)
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={
            "schema_translate_map": {
                "mod_approvals": None,
                "mod_expenses": None,
                "mod_files": None,
                "mod_numbering": None,
            }
        },
    )

    # pysqlite needs BEGIN issued by us for savepoints to roll back.
    @event.listens_for(engine, "connect")
    def _no_implicit_begin(connection, record) -> None:
        connection.isolation_level = None

    @event.listens_for(engine, "begin")
    def _begin(connection) -> None:
        connection.exec_driver_sql("BEGIN")

    for model in (
        Tenant,
        Party,
        PartyPerson,
        AuditEvent,
        NumberSeries,
        IdempotencyRecord,
        SeriesCounter,
        AllocationReceipt,
        SeriesFormat,
        TenantStoredFile,
        ApprovalPolicy,
        ProcessDefinition,
        ApprovalRequest,
        ApprovalDecision,
        ApprovalWithdrawal,
        AccessHold,  # a stand-in under a hold does not count
        ApprovalDelegation,
        ProcessSetting,
        AuthorityLimit,
        ProcessRun,
        ProcessRunStep,
    ):
        model.__table__.create(engine)
    for name in TENANT_TABLES:
        metadata_table(name).create(engine)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="alpha", name="Alpha"))
        session.add(
            Party(
                id=ADA,
                tenant_id=TENANT,
                party_type=PartyType.person,
                display_name="Ada",
            )
        )
        session.flush()
        session.add(PartyPerson(party_id=ADA, first_name="Ada", last_name="L"))
        session.flush()
        sign_in(session, TENANT)
        yield session
    engine.dispose()


def _claim(db: Session, amount: str = "100.00") -> ExpenseClaim:
    category = create_category(
        db,
        scope=SCOPE,
        command=CreateCategory(code=f"c{uuid.uuid4().hex[:6]}", name="Fuel"),
    )
    return create_claim(
        db,
        scope=SCOPE,
        command=CreateClaim(
            reference=f"CLM-{uuid.uuid4().hex[:8]}",
            claimant_party_id=ADA,
            purpose="Fuel",
            claim_date=date(2026, 12, 22),
            currency_code="NGN",
            lines=(
                ClaimLineDraft(
                    category_id=category.id,
                    description="Diesel",
                    claimed_amount=Decimal(amount),
                    expense_date=date(2026, 12, 20),
                ),
            ),
        ),
        actor_reference="person:ada",
        recorded_at=NOW,
    )


def _limit(db: Session, amount: str, action: LimitAction) -> None:
    policy = create_policy_revision(
        db,
        scope=SCOPE,
        command=CreatePolicyRevision(
            code=f"p{uuid.uuid4().hex[:6]}",
            name="Claims",
            version=1,
            currency_code="NGN",
            effective_from=date(2026, 1, 1),
        ),
    )
    add_policy_rule(
        db,
        scope=SCOPE,
        command=AddPolicyRule(
            policy_id=policy.id,
            code="weekly",
            name="Weekly",
            target=PolicyTarget.CLAIM,
            period=LimitPeriod.WEEK,
            action=action,
            limit_amount=Decimal(amount),
        ),
    )
    publish_policy(db, scope=SCOPE, policy_id=policy.id, published_at=NOW)


def _submit(db: Session, org: Organisation, claim: ExpenseClaim, **kwargs):
    arguments = {"actor_party_id": ADA, **kwargs}
    return submit_claim_for_approval(
        db,
        scope=SCOPE,
        claim_id=claim.id,
        context=CONTEXT,
        actor_reference="person:ada",
        submitted_at=NOW,
        people=org,
        **arguments,
    )


def _shown(db: Session, claim: ExpenseClaim) -> Shown:
    return get_run(db, tenant_id=TENANT, run_id=claim.approval_run_id).shown


def _vote(
    db: Session,
    org: Organisation,
    claim: ExpenseClaim,
    actor: uuid.UUID,
    vote: DecisionAction = DecisionAction.APPROVE,
    shown: Shown | None = None,
    **kwargs,
):
    return vote_on_claim(
        db,
        scope=SCOPE,
        claim_id=claim.id,
        shown=shown or _shown(db, claim),
        vote=vote,
        context=CONTEXT,
        actor_party_id=actor,
        actor_reference=f"person:{actor}",
        decided_at=NOW,
        people=org,
        **kwargs,
    )


def _publish(db: Session, org: Organisation, definition: Definition) -> None:
    save_draft(
        db,
        tenant_id=TENANT,
        declaration=CLAIM_PROCESS,
        definition=definition,
        saved_by=ADMIN,
        people=org,
    )
    publish_definition(
        db,
        tenant_id=TENANT,
        declaration=CLAIM_PROCESS,
        published_by=ADMIN,
        people=org,
    )


def _settings(db: Session, org: Organisation, settings: ProcessSettings) -> None:
    set_settings(
        db,
        tenant_id=TENANT,
        declaration=CLAIM_PROCESS,
        settings=settings,
        changed_by=ADMIN,
        people=org,
    )


def test_a_series_ensured_twice_is_not_reconfigured(db: Session) -> None:
    first = ensure_series(db, scope=SCOPE, configuration=CLAIM_SERIES)
    again = ensure_series(
        db, scope=SCOPE, configuration=replace(CLAIM_SERIES, prefix="OTHER")
    )
    assert again.id == first.id and again.prefix == "EXP"


def test_a_series_created_meanwhile_is_kept(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    theirs = ensure_series(
        db, scope=SCOPE, configuration=replace(CLAIM_SERIES, prefix="THEIRS")
    )
    seen: list[None] = []
    real = numbering_service._find_series

    def missed_once(*args, **kwargs):
        seen.append(None)
        return None if len(seen) == 1 else real(*args, **kwargs)

    monkeypatch.setattr(numbering_service, "_find_series", missed_once)
    kept = ensure_series(db, scope=SCOPE, configuration=CLAIM_SERIES)
    assert kept.id == theirs.id and kept.prefix == "THEIRS"


def _count(db: Session, model: type) -> int:
    return db.scalar(select(func.count()).select_from(model)) or 0


def _step(who: Who, label: str = "Approve") -> Step:
    return Step(StepKind.APPROVAL, label, (who,))


_MANAGER = _step(Who(WhoKind.LINE_MANAGER), "Manager")
_FINANCE = _step(Who(WhoKind.ROLE, "finance"), "Finance")


def test_submitting_starts_the_process_and_the_last_vote_approves(
    db: Session, org: Organisation
) -> None:
    claim = _claim(db)
    outcome = _submit(db, org, claim)
    assert outcome.status == "submitted"
    run = get_run(db, tenant_id=TENANT, run_id=claim.approval_run_id)
    assert run.state is RunState.OPEN

    run = _vote(db, org, claim, BOLA)

    assert run.state is RunState.COMPLETED and run.acted_at is not None
    assert claim.status == ClaimStatus.APPROVED
    assert claim.decision_reference == f"approvals:{run.id}"
    assert claim.total_approved_amount == Decimal("100.00")


def test_an_authority_limit_stops_a_vote_on_a_claim_it_does_not_cover(
    db: Session, org: Organisation
) -> None:
    claim = _claim(db)
    _submit(db, org, claim)
    # Lowered after submission: at submission it would be refused outright.
    set_authority_limit(
        db,
        tenant_id=TENANT,
        declaration=CLAIM_PROCESS,
        holder=Who(WhoKind.PERSON, str(BOLA)),
        period=AuthorityPeriod.ITEM,
        amount=Money.of(Decimal("50.00"), currency("NGN")),
        set_by=ADMIN,
        people=org,
    )

    with pytest.raises(OverAuthorityLimit):
        _vote(db, org, claim, BOLA)

    assert claim.status == ClaimStatus.SUBMITTED
    assert _count(db, ApprovalDecision) == 0


def test_what_one_approver_lowers_the_next_sees_and_cannot_raise(
    db: Session, org: Organisation
) -> None:
    _publish(db, org, Definition(otherwise=(_MANAGER, _FINANCE)))
    claim = _claim(db)
    _submit(db, org, claim)
    line = claim.lines[0].id

    def lower(amount: str, reason: str = ""):
        return (ApprovedLineAmount(line, Decimal(amount), reason),)

    with pytest.raises(InvalidCommand, match="why"):
        _vote(db, org, claim, BOLA, approved_lines=lower("40"))
    assert _count(db, ApprovalDecision) == 0

    _vote(db, org, claim, BOLA, approved_lines=lower("40", "Private part"))
    assert claim.status == ClaimStatus.SUBMITTED
    assert claim.lines[0].approved_amount == Decimal("40.00")
    with pytest.raises(InvalidCommand, match="not more than"):
        _vote(db, org, claim, FIONA, approved_lines=lower("41", "All of it"))
    _vote(db, org, claim, FIONA)
    assert claim.total_approved_amount == Decimal("40.00")
    assert claim.lines[0].lowered_reason == "Private part"


def test_only_the_claimant_submits(db: Session, org: Organisation) -> None:
    claim = _claim(db)
    with pytest.raises(NotPermitted):
        _submit(db, org, claim, actor_party_id=BOLA)
    assert claim.status == ClaimStatus.DRAFT and _count(db, ProcessRun) == 0


def test_by_default_nobody_decides_their_own_claim(
    db: Session, org: Organisation
) -> None:
    _publish(db, org, Definition(otherwise=(_step(Who(WhoKind.PERSON, str(ADA))),)))
    claim = _claim(db)
    _submit(db, org, claim)
    for vote in (DecisionAction.APPROVE, DecisionAction.REJECT):
        with pytest.raises(SelfApprovalRefused):
            _vote(db, org, claim, ADA, vote, reason="mine")
    assert _count(db, ApprovalDecision) == 0


def test_own_approval_is_the_process_setting(db: Session, org: Organisation) -> None:
    _publish(db, org, Definition(otherwise=(_step(Who(WhoKind.PERSON, str(ADA))),)))
    _settings(db, org, ProcessSettings(allow_own_approval=True))
    claim = _claim(db)
    _submit(db, org, claim)
    _vote(db, org, claim, ADA, reason="sole director")
    assert claim.status == ClaimStatus.APPROVED


def test_a_limit_tightened_after_submission_stops_the_vote_and_saves_nothing(
    db: Session, org: Organisation
) -> None:
    claim = _claim(db)
    _submit(db, org, claim)
    _limit(db, "50.00", LimitAction.BLOCK)
    db.commit()
    evaluations = _count(db, ExpensePolicyEvaluation)

    with pytest.raises(InvalidLifecycle, match="over a limit"):
        _vote(db, org, claim, BOLA)
    db.commit()  # even a caller that carries on saves no part of the vote

    assert _count(db, ApprovalDecision) == 0
    assert _count(db, ExpensePolicyEvaluation) == evaluations
    assert claim.status == ClaimStatus.SUBMITTED
    run = get_run(db, tenant_id=TENANT, run_id=claim.approval_run_id)
    assert run.state is RunState.OPEN
    _vote(db, org, claim, BOLA, DecisionAction.REJECT, reason="over the limit")
    assert claim.status == ClaimStatus.REJECTED


def test_limits_are_checked_at_a_vote_that_is_not_the_last(
    db: Session, org: Organisation
) -> None:
    _publish(db, org, Definition(otherwise=(_MANAGER, _FINANCE)))
    claim = _claim(db)
    _submit(db, org, claim)
    _limit(db, "50.00", LimitAction.BLOCK)
    with pytest.raises(InvalidLifecycle, match="over a limit"):
        _vote(db, org, claim, BOLA)
    assert _count(db, ApprovalDecision) == 0


def test_a_claim_over_a_blocking_limit_starts_nothing(
    db: Session, org: Organisation
) -> None:
    _limit(db, "50.00", LimitAction.BLOCK)
    claim = _claim(db)
    assert _submit(db, org, claim).blocked
    assert claim.approval_run_id is None and _count(db, ProcessRun) == 0


def test_content_that_changed_after_submission_is_not_approved(
    db: Session, org: Organisation
) -> None:
    claim = _claim(db)
    _submit(db, org, claim)
    claim.purpose = "Something else"
    db.flush()
    with pytest.raises(InvalidLifecycle, match="changed"):
        _vote(db, org, claim, BOLA)
    assert _count(db, ApprovalDecision) == 0


def test_approval_switched_off_approves_at_submission(
    db: Session, org: Organisation
) -> None:
    _settings(db, org, ProcessSettings(approval_required=False))
    claim = _claim(db)
    assert _submit(db, org, claim).status == "approved"
    assert claim.decision_reason == "no approval needed"
    assert reimbursement_eligibility(db, scope=SCOPE, claim_id=claim.id).eligible


def test_a_path_marked_no_approval_needed_approves_at_submission(
    db: Session, org: Organisation
) -> None:
    _publish(db, org, Definition(otherwise=(), otherwise_no_approval=True))
    claim = _claim(db)
    assert _submit(db, org, claim).status == "approved"


def test_a_limit_that_requires_approval_is_not_skipped(
    db: Session, org: Organisation
) -> None:
    _settings(db, org, ProcessSettings(approval_required=False))
    _limit(db, "50.00", LimitAction.REQUIRE_APPROVAL)
    claim = _claim(db)
    with pytest.raises(InvalidLifecycle) as refusal:
        _submit(db, org, claim)
    for named in ("rule 'WEEKLY'", "'require approval'", "'approval required' is off"):
        assert named in str(refusal.value)
    assert claim.status == ClaimStatus.DRAFT and _count(db, ProcessRun) == 0


def test_a_limit_conflicting_with_a_marked_path_names_the_path(
    db: Session, org: Organisation
) -> None:
    _publish(db, org, Definition(otherwise=(), otherwise_no_approval=True))
    _limit(db, "50.00", LimitAction.REQUIRE_APPROVAL)
    with pytest.raises(InvalidLifecycle, match="marks this claim's path"):
        _submit(db, org, _claim(db))


@pytest.mark.parametrize("repeat", [True, False])
def test_one_person_approving_two_steps_is_a_setting(
    db: Session, org: Organisation, repeat: bool
) -> None:
    org.roles["finance"] = {FIONA, BOLA}
    _publish(db, org, Definition(otherwise=(_MANAGER, _FINANCE)))
    _settings(db, org, ProcessSettings(allow_repeat_approver=repeat))
    claim = _claim(db)
    _submit(db, org, claim)
    _vote(db, org, claim, BOLA)
    if repeat:
        _vote(db, org, claim, BOLA)
        assert claim.status == ClaimStatus.APPROVED
    else:
        with pytest.raises(DuplicateDecision):
            _vote(db, org, claim, BOLA)


def test_the_claimant_may_name_the_approver(db: Session, org: Organisation) -> None:
    claim = _claim(db)
    _submit(db, org, claim, chosen_people={"approver": DAYO})
    run = get_run(db, tenant_id=TENANT, run_id=claim.approval_run_id)
    assert [who.ref for who in run.steps[0].assignees] == [str(DAYO)]
    _vote(db, org, claim, DAYO)
    assert claim.status == ClaimStatus.APPROVED


@pytest.mark.parametrize(
    ("chosen", "refusal"), [(ADA, SelfApprovalRefused), (ADMIN, RunRefused)]
)
def test_a_chosen_approver_must_be_able_to_approve(
    db: Session, org: Organisation, chosen: uuid.UUID, refusal: type[Exception]
) -> None:
    claim = _claim(db)
    with pytest.raises(refusal):
        _submit(db, org, claim, chosen_people={"approver": chosen})
    assert claim.status == ClaimStatus.DRAFT and _count(db, ProcessRun) == 0


def test_a_choice_the_definition_would_ignore_is_refused(
    db: Session, org: Organisation
) -> None:
    _publish(db, org, Definition(otherwise=(_MANAGER,)))
    claim = _claim(db)
    with pytest.raises(RunRefused, match="chosen"):
        _submit(db, org, claim, chosen_people={"approver": DAYO})


def test_a_definition_may_only_ask_for_a_declared_choice(
    db: Session, org: Organisation
) -> None:
    with pytest.raises(InvalidDefinition, match="does not let"):
        _publish(db, org, Definition(otherwise=(_step(Who(WhoKind.CHOSEN, "boss")),)))


def test_the_published_definition_can_route_by_amount(
    db: Session, org: Organisation
) -> None:
    over = Condition("amount", Operator.GREATER_THAN, Money.of("500", currency("NGN")))
    _publish(
        db,
        org,
        Definition(paths=(Path((over,), (_FINANCE,)),), otherwise=(_MANAGER,)),
    )
    claim = _claim(db, "900.00")
    _submit(db, org, claim)
    _vote(db, org, claim, FIONA)
    assert claim.status == ClaimStatus.APPROVED


def test_there_is_one_way_to_decide_a_claim(db: Session, org: Organisation) -> None:
    for name in ("submit_claim", "apply_claim_decision"):
        assert name not in dotmac_expenses.__all__
        assert not hasattr(dotmac_expenses, name)
    claim = _claim(db)
    _submit(db, org, claim)
    with pytest.raises(InvalidLifecycle, match="approval process"):
        cancel_claim(
            db,
            scope=SCOPE,
            claim_id=claim.id,
            actor_reference="app",
            cancelled_at=NOW,
        )
    assert claim.status == ClaimStatus.SUBMITTED


def test_a_vote_cast_outside_expenses_approves_nothing(
    db: Session, org: Organisation
) -> None:
    claim = _claim(db)
    _submit(db, org, claim)
    run = get_run(db, tenant_id=TENANT, run_id=claim.approval_run_id)
    record_vote(
        db,
        tenant_id=TENANT,
        declaration=CLAIM_PROCESS,
        subject_id=run.subject_id,
        shown=run.shown,
        actor_id=BOLA,
        vote=DecisionAction.APPROVE,
        people=org,
    )
    assert claim.status == ClaimStatus.SUBMITTED


def test_the_claimant_withdraws_the_claim_and_its_run(
    db: Session, org: Organisation
) -> None:
    claim = _claim(db)
    _submit(db, org, claim)
    arguments = {
        "scope": SCOPE,
        "claim_id": claim.id,
        "actor_reference": "person:ada",
        "cancelled_at": NOW,
        "reason": "wrong receipt",
    }
    with pytest.raises(NotPermitted):
        cancel_claim_approval(db, actor_party_id=BOLA, **arguments)
    cancel_claim_approval(db, actor_party_id=ADA, **arguments)
    assert claim.status == ClaimStatus.CANCELLED
    run = get_run(db, tenant_id=TENANT, run_id=claim.approval_run_id)
    assert run.state is RunState.CANCELLED


def test_a_rejected_claim_can_be_submitted_again(
    db: Session, org: Organisation
) -> None:
    claim = _claim(db)
    _submit(db, org, claim)
    first = claim.approval_run_id
    _vote(db, org, claim, BOLA, DecisionAction.REJECT, reason="no receipt")
    assert claim.status == ClaimStatus.REJECTED
    resubmit_claim(
        db,
        scope=SCOPE,
        claim_id=claim.id,
        actor_reference="person:ada",
        recorded_at=NOW,
    )
    assert claim.approval_run_id is None
    _submit(db, org, claim)
    assert claim.approval_run_id not in (None, first)


def test_a_claim_sent_back_is_a_draft_again_and_starts_anew(
    db: Session, org: Organisation
) -> None:
    claim = _claim(db)
    _submit(db, org, claim)
    first = claim.approval_run_id
    run = _vote(db, org, claim, BOLA, DecisionAction.SEND_BACK, reason="redo")
    assert run.state == RunState.SENT_BACK
    assert claim.status == ClaimStatus.DRAFT
    assert claim.approval_run_id is None
    assert claim.decided_at is None
    _submit(db, org, claim)
    assert claim.status == ClaimStatus.SUBMITTED
    assert claim.approval_run_id not in (None, first)


def test_a_leavers_returned_claim_is_handed_in_by_who_keeps_it(
    db: Session, org: Organisation, monkeypatch: pytest.MonkeyPatch
) -> None:
    claim = _claim(db)
    _submit(db, org, claim)
    vote_on_claim(
        db,
        scope=SCOPE,
        claim_id=claim.id,
        shown=_shown(db, claim),
        vote=DecisionAction.SEND_BACK,
        context=CONTEXT,
        actor_party_id=BOLA,
        actor_reference=f"person:{BOLA}",
        decided_at=NOW.replace(hour=10),
        people=org,
        reason="redo",
    )
    with pytest.raises(NotPermitted):
        _submit(db, org, claim, actor_party_id=FIONA)
    # ADA has left; FIONA holds the right over another's claim
    monkeypatch.setattr(
        leaver_returns, "has_left", stand_in(leaver_returns.has_left, lambda *_: True)
    )
    asked: list[str] = []
    monkeypatch.setattr(
        approval,
        "authorize_party",
        stand_in(
            approval.authorize_party, lambda *_, code, **__: asked.append(code) is None
        ),
    )
    _submit(db, org, claim, actor_party_id=FIONA)
    assert asked == [leaver_returns.KEEPER_RIGHT]
    assert claim.status == ClaimStatus.SUBMITTED
    assert claim.explained_by_party_id == FIONA


def test_a_leavers_new_draft_is_handed_in_by_nobody_else(
    db: Session, org: Organisation, monkeypatch: pytest.MonkeyPatch
) -> None:
    claim = _claim(db)
    monkeypatch.setattr(
        leaver_returns, "has_left", stand_in(leaver_returns.has_left, lambda *_: True)
    )
    monkeypatch.setattr(
        approval,
        "authorize_party",
        stand_in(approval.authorize_party, lambda *_, **__: True),
    )
    with pytest.raises(NotPermitted):
        _submit(db, org, claim, actor_party_id=FIONA)


def test_a_last_task_applies_the_approval(db: Session, org: Organisation) -> None:
    task = Step(StepKind.TASK, "File the receipts", (Who(WhoKind.ROLE, "finance"),))
    _publish(
        db,
        org,
        replace(CLAIM_PROCESS.default_definition, otherwise=(_MANAGER, task), paths=()),
    )
    claim = _claim(db)
    _submit(db, org, claim)
    _vote(db, org, claim, BOLA)
    assert claim.status == ClaimStatus.SUBMITTED
    complete_claim_task(
        db,
        scope=SCOPE,
        claim_id=claim.id,
        shown=_shown(db, claim),
        position=2,
        context=CONTEXT,
        actor_party_id=FIONA,
        actor_reference="person:fiona",
        completed_at=NOW,
        people=org,
    )
    assert claim.status == ClaimStatus.APPROVED


# ── Review findings, 22 December 2026 ───────────────────────────────────────


def _rewrite(db: Session, claim: ExpenseClaim, amount: str) -> None:
    line = claim.lines[0]
    revise_claim(
        db,
        scope=SCOPE,
        claim_id=claim.id,
        command=ReviseClaim(
            purpose=claim.purpose,
            claim_date=claim.claim_date,
            lines=(
                ClaimLineDraft(
                    category_id=line.category_id,
                    description=line.description,
                    claimed_amount=Decimal(amount),
                    expense_date=line.expense_date,
                ),
            ),
        ),
    )


def test_an_approval_of_what_was_on_screen_does_not_approve_a_later_claim(
    db: Session, org: Organisation
) -> None:
    _publish(db, org, Definition(otherwise=(_step(Who(WhoKind.ROLE, "finance")),)))
    org.roles["finance"] = {BOLA, FIONA}
    claim = _claim(db)
    _submit(db, org, claim)
    on_screen = _shown(db, claim)
    _vote(db, org, claim, FIONA, DecisionAction.REJECT, reason="no receipt")
    resubmit_claim(
        db, scope=SCOPE, claim_id=claim.id, actor_reference="ada", recorded_at=NOW
    )
    _rewrite(db, claim, "9000.00")
    _submit(db, org, claim)

    with pytest.raises(ContentChanged, match="look again"):
        _vote(db, org, claim, BOLA, shown=on_screen)

    assert claim.status == ClaimStatus.SUBMITTED


def test_what_was_shown_for_one_claim_decides_no_other(
    db: Session, org: Organisation
) -> None:
    first, second = _claim(db), _claim(db)
    _submit(db, org, first)
    _submit(db, org, second)

    with pytest.raises(ContentChanged):
        _vote(db, org, second, BOLA, shown=_shown(db, first))


def _reconcile(db: Session, org: Organisation, claim: ExpenseClaim, actor=BOLA):
    return reconcile_claim(
        db,
        scope=SCOPE,
        claim_id=claim.id,
        context=CONTEXT,
        actor_party_id=actor,
        actor_reference=f"person:{actor}",
        at=NOW,
        people=org,
    )


def test_a_claim_whose_run_was_cancelled_returns_to_draft(
    db: Session, org: Organisation
) -> None:
    org.permissions["approvals.run.manage"] = {ADMIN}
    claim = _claim(db)
    _submit(db, org, claim)
    with pytest.raises(InvalidLifecycle, match="still waiting"):
        _reconcile(db, org, claim)
    manage_cancel_run(
        db,
        tenant_id=TENANT,
        run_id=claim.approval_run_id,
        cancelled_by=ADMIN,
        reason="wrong approver",
        people=org,
    )

    _reconcile(db, org, claim, ADMIN)

    assert claim.status == ClaimStatus.DRAFT and claim.approval_run_id is None
    _submit(db, org, claim)


@pytest.mark.parametrize(
    ("vote", "status"),
    [
        (DecisionAction.APPROVE, ClaimStatus.APPROVED),
        (DecisionAction.REJECT, ClaimStatus.REJECTED),
    ],
)
def test_a_vote_cast_directly_in_approvals_is_applied_by_reconciling(
    db: Session, org: Organisation, vote: DecisionAction, status: ClaimStatus
) -> None:
    claim = _claim(db)
    _submit(db, org, claim)
    record_vote(
        db,
        tenant_id=TENANT,
        declaration=CLAIM_PROCESS,
        subject_id=str(claim.id),
        shown=_shown(db, claim),
        actor_id=BOLA,
        vote=vote,
        people=org,
        reason="seen",
    )
    assert claim.status == ClaimStatus.SUBMITTED

    _reconcile(db, org, claim)

    assert claim.status == status


def test_spending_limits_count_one_currency(db: Session, org: Organisation) -> None:
    _limit(db, "150", LimitAction.BLOCK)
    other = _claim(db, "100.00")
    other.currency_code = "USD"
    db.flush()
    _submit(db, org, other)

    assert not _submit(db, org, _claim(db, "100.00")).blocked


# ── Expense requests, and claims made from them ─────────────────────────────


def _revise_lines(
    db: Session, claim: ExpenseClaim, *lines: tuple[uuid.UUID, str]
) -> None:
    revise_claim(
        db,
        scope=SCOPE,
        claim_id=claim.id,
        command=ReviseClaim(
            purpose=claim.purpose,
            claim_date=claim.claim_date,
            lines=tuple(
                ClaimLineDraft(
                    category_id=category,
                    description="Fare",
                    claimed_amount=Decimal(amount),
                    expense_date=date(2026, 12, 22),
                )
                for category, amount in lines
            ),
        ),
    )


def test_waiting_for_me_lists_a_claim(db: Session, org: Organisation) -> None:
    claim = _claim(db)
    _submit(db, org, claim)

    items = waiting_for(
        db,
        tenant_id=TENANT,
        person_id=BOLA,
        declarations={declaration.code: declaration for declaration in PROCESSES},
        people=org,
    )

    listed = {(i.title, i.link, i.amount.amount if i.amount else None) for i in items}
    assert listed == {
        (
            claim.reference,
            page_of(str(claim.id), link="/expenses/claims/{subject_id}"),
            Decimal("100.00"),
        ),
    }
    assert all(i.age_days >= 0 and i.submitted_at for i in items)


def test_a_resent_approval_never_approves_the_next_step(
    db: Session, org: Organisation
) -> None:
    both = Who(WhoKind.PERSON, str(BOLA))
    _publish(db, org, Definition(otherwise=(_step(both, "Manager"), _step(both))))
    claim = _claim(db)
    _submit(db, org, claim)
    seen = _shown(db, claim)
    _vote(db, org, claim, BOLA, shown=seen)

    with pytest.raises(ContentChanged, match="look again"):
        _vote(db, org, claim, BOLA, shown=seen)

    assert claim.status == ClaimStatus.SUBMITTED
    _vote(db, org, claim, BOLA)
    assert claim.status == ClaimStatus.APPROVED


@pytest.mark.parametrize("manager", ["self", "without permission"])
def test_a_manager_who_cannot_approve_is_refused_or_stood_in_for(
    db: Session, org: Organisation, manager: str
) -> None:
    org.managers = {ADA: ADA if manager == "self" else BOLA}
    if manager == "without permission":
        org.permissions["expenses.claims.approve"] = {ADA, FIONA}
    claim = _claim(db)

    reason = "own manager" if manager == "self" else "may not approve"
    _submit(db, org, claim)
    # taken, and waits: nobody is asked and the step says why
    (step,) = get_run(db, tenant_id=TENANT, run_id=claim.approval_run_id).steps
    assert claim.status == ClaimStatus.SUBMITTED
    assert step.assignees == ()
    assert reason in (step.note or "")
    with pytest.raises(ApprovalError):
        _vote(db, org, claim, FIONA)

    _settings(db, org, ProcessSettings(fallback_approver=FIONA))
    second_claim = _claim(db)
    _submit(db, org, second_claim)
    _vote(db, org, second_claim, FIONA)
    assert second_claim.status == ClaimStatus.APPROVED
