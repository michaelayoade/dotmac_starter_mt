"""Two reference processes over the process surface.

Journal approval (approval steps) and new-employee onboarding (mostly tasks).
Both are declared HERE, as a joining package would declare them: the module
knows nothing about accounting or people.

SQLite, so this proves rules and lifecycle; locking, row security and grants are
in `tests/test_approvals_isolation.py`.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from dataclasses import fields, replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
from dotmac_approvals import Shown, module
from dotmac_approvals.conditions import (
    Condition,
    Fact,
    FactKind,
    InvalidFacts,
    LimitCurrencyMismatch,
    Operator,
)
from dotmac_approvals.contracts import (
    ContentChanged,
    DecisionAction,
    DelegationRefused,
    DuplicateDecision,
    NotEligible,
    NotRequester,
    PermissionRefused,
    PolicyNotFound,
    ReasonRequired,
    SelfApprovalRefused,
)
from dotmac_approvals.delegations import create_delegation
from dotmac_approvals.models import (
    ApprovalDecision,
    ApprovalDelegation,
    ApprovalPolicy,
    ApprovalRequest,
    ApprovalWithdrawal,
    ProcessDefinition,
    ProcessRun,
    ProcessRunStep,
    ProcessSetting,
)
from dotmac_approvals.process_contracts import (
    PROCESS_SETTING_TEXT,
    Basis,
    Definition,
    InvalidDefinition,
    Path,
    ProcessDeclaration,
    ProcessSettings,
    RunNotFound,
    RunRefused,
    RunState,
    RunView,
    Step,
    StepKind,
    StepState,
    Who,
    WhoKind,
)
from dotmac_approvals.processes import (
    blocked_steps,
    cancel_run,
    complete_task,
    get_run,
    manage_cancel_run,
    publish_definition,
    reassign_step,
    record_vote,
    run_fact,
    save_draft,
    set_settings,
    start_run,
    take_clearance,
    waiting_for,
)
from dotmac_approvals.service import get_tenant_request, list_tenant_requests
from dotmac_kernel import display, source_applications
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.models import AccessHold
from dotmac_kernel.money import Currency, Money, currency
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session

TENANT = uuid.uuid4()
ADMIN, ADA, BOLA, FIONA, FEMI, DAYO, ITEM, HANA, FLEET = (
    uuid.uuid4() for _ in range(9)
)
DIGEST = "sha256:" + "a" * 64
EDITED = "sha256:" + "b" * 64
APPROVE_JOURNAL = "accounting.journals.approve"
APPROVE_HIRE = "people.employees.approve"
APPROVE_CLAIM = "expenses.claims.approve"
TODAY = datetime.now(UTC).date()


def _naira(amount: str) -> Money:
    return Money.of(amount, currency("NGN"))


def _over(limit: str) -> Condition:
    return Condition("amount", Operator.GREATER_THAN, _naira(limit))


def _role(name: str) -> Who:
    return Who(WhoKind.ROLE, name)


def _approval(label: str, *who: Who, how_many: int = 1) -> Step:
    return Step(StepKind.APPROVAL, label, who, how_many=how_many)


def _task(label: str, *who: Who) -> Step:
    return Step(StepKind.TASK, label, who, due_in_days=2)


JOURNAL = ProcessDeclaration(
    code="accounting.journal",
    subject_type="accounting.journal",
    facts=(Fact("amount", FactKind.AMOUNT), Fact("manual", FactKind.YES_NO)),
    own_people=("preparer", "submitter"),
    commands=("accounting.journals.post",),
    act_permission=APPROVE_JOURNAL,
    default_definition=Definition(
        otherwise=(_approval("Finance review", _role("finance")),)
    ),
)

_IT = _task("IT confirms the laptop", _role("it"))
_HR = _task("HR confirms the contract", _role("hr"))
_FLEET = _task("Fleet confirms the vehicle", _role("fleet"))
_SIGN_OFF = _approval("HR lead sign-off", _role("hr"))

ONBOARDING = ProcessDeclaration(
    code="people.onboarding",
    subject_type="people.employee",
    facts=(Fact("needs_vehicle", FactKind.YES_NO),),
    own_people=("employee",),
    commands=("people.employees.activate",),
    act_permission=APPROVE_HIRE,
    default_definition=Definition(
        paths=(
            Path(
                when=(Condition("needs_vehicle", Operator.EQUALS, True),),
                steps=(_IT, _HR, _FLEET, _SIGN_OFF),
            ),
        ),
        otherwise=(_IT, _HR, _SIGN_OFF),
    ),
)

_MANAGER = _approval("Line manager", Who(WhoKind.LINE_MANAGER))
_FINANCE = _approval("Finance", _role("finance"))
_DIRECTOR = _approval("Director", _role("director"))

EXPENSE = ProcessDeclaration(
    code="expenses.claim",
    subject_type="expenses.claim",
    facts=(Fact("amount", FactKind.AMOUNT),),
    own_people=("claimant",),
    commands=("expenses.claims.approve",),
    act_permission=APPROVE_CLAIM,
    default_definition=Definition(
        paths=(
            Path((_over("500000"),), (_MANAGER, _FINANCE, _DIRECTOR)),
            Path((_over("100000"),), (_MANAGER, _FINANCE)),
        ),
        otherwise=(_MANAGER,),
    ),
)

DECLARATIONS = {d.code: d for d in (JOURNAL, ONBOARDING, EXPENSE)}


class Organisation:
    """The assembly's people port."""

    def __init__(self) -> None:
        self.roles: dict[str, set[uuid.UUID]] = {
            "finance": {FIONA, FEMI},
            "director": {DAYO},
            "it": {ITEM},
            "hr": {HANA},
            "fleet": {FLEET},
        }
        approvers = {
            APPROVE_JOURNAL: {FIONA, FEMI, DAYO},
            APPROVE_HIRE: {HANA},
            APPROVE_CLAIM: {FIONA, FEMI, DAYO},
        }
        self.permissions: dict[str, set[uuid.UUID]] = {
            **approvers,
            "approvals.process.manage_settings": {ADMIN},
            "approvals.process.publish": {ADMIN},
            "approvals.run.manage": {ADMIN},
        }
        self.managers: dict[uuid.UUID, uuid.UUID] = {}
        #: roles that hold no right to approve
        self.lacking: set[str] = set()

    def holds(self, person_id: uuid.UUID, permission: str) -> bool:
        return person_id in self.permissions.get(permission, set())

    def holders(self, permission: str) -> frozenset[uuid.UUID]:
        return frozenset(self.permissions.get(permission, set()))

    def person_exists(self, person_id: uuid.UUID) -> bool:
        return person_id in {
            ADMIN,
            ADA,
            BOLA,
            FIONA,
            FEMI,
            DAYO,
            ITEM,
            HANA,
            FLEET,
        }

    def role_holds(self, role: str, permission: str) -> bool:
        return role not in self.lacking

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


def _in_zone(monkeypatch: pytest.MonkeyPatch, zone: str) -> None:
    monkeypatch.setattr(
        display,
        "load_display",
        lambda db, tenant_id: SimpleNamespace(timezone=ZoneInfo(zone)),
    )


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    monkeypatch.setattr(source_applications, "_host_application", "starter")
    _in_zone(monkeypatch, "UTC")
    install_audit_actions(AuditActionRegistry.from_manifests([module]))
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_approvals": None}},
    )
    for model in (
        ApprovalPolicy,
        ProcessDefinition,
        ApprovalRequest,
        ApprovalDecision,
        ApprovalWithdrawal,
        AccessHold,  # a stand-in under a hold does not count
        ApprovalDelegation,
        ProcessSetting,
        ProcessRun,
        ProcessRunStep,
        AuditEvent,
    ):
        model.__table__.create(engine)
    with Session(engine) as session:
        yield session


@pytest.fixture
def org() -> Organisation:
    return Organisation()


def _journal(
    db: Session,
    org: Organisation,
    *,
    subject: str = "j1",
    amount: str = "1000",
    submitted_by: uuid.UUID = BOLA,
    preparer: uuid.UUID = BOLA,
    digest: str = DIGEST,
    key: str | None = None,
) -> RunView:
    return start_run(
        db,
        tenant_id=TENANT,
        declaration=JOURNAL,
        subject_id=subject,
        content_digest=digest,
        command="accounting.journals.post",
        submitted_by=submitted_by,
        own_people={"preparer": preparer},
        facts={"amount": _naira(amount)},
        idempotency_key=key or str(uuid.uuid4()),
        people=org,
    )


def _onboarding(db: Session, org: Organisation, *, vehicle: bool) -> RunView:
    return start_run(
        db,
        tenant_id=TENANT,
        declaration=ONBOARDING,
        subject_id="employee-1",
        content_digest=DIGEST,
        command="people.employees.activate",
        submitted_by=ADMIN,
        own_people={"employee": ADA},
        facts={"needs_vehicle": vehicle},
        idempotency_key="employee-1",
        people=org,
    )


def _vote(
    db: Session,
    org: Organisation,
    run: RunView,
    actor: uuid.UUID,
    *,
    vote: DecisionAction = DecisionAction.APPROVE,
    reason: str | None = None,
    on_behalf_of: uuid.UUID | None = None,
    digest: str = DIGEST,
) -> RunView:
    return record_vote(
        db,
        tenant_id=TENANT,
        declaration=DECLARATIONS[run.process_code],
        subject_id=run.subject_id,
        shown=Shown(
            run.id,
            digest,
            get_run(db, tenant_id=TENANT, run_id=run.id).current_position or 0,
        ),
        actor_id=actor,
        vote=vote,
        people=org,
        reason=reason,
        on_behalf_of=on_behalf_of,
    )


def _done(db: Session, org: Organisation, run: RunView, who: uuid.UUID) -> RunView:
    assert run.current_position is not None
    return complete_task(
        db,
        tenant_id=TENANT,
        subject_id=run.subject_id,
        shown=run.shown,
        position=run.current_position,
        completed_by=who,
        people=org,
    )


def _publish(
    db: Session,
    org: Organisation,
    definition: Definition,
    declaration: ProcessDeclaration = JOURNAL,
):
    save_draft(
        db,
        tenant_id=TENANT,
        declaration=declaration,
        definition=definition,
        saved_by=ADMIN,
        people=org,
    )
    return publish_definition(
        db,
        tenant_id=TENANT,
        declaration=declaration,
        published_by=ADMIN,
        people=org,
    )


def _settings(
    db: Session,
    org: Organisation,
    *,
    required: bool = True,
    own: bool = False,
    repeat: bool = True,
    declaration: ProcessDeclaration = JOURNAL,
):
    return set_settings(
        db,
        tenant_id=TENANT,
        declaration=declaration,
        settings=ProcessSettings(required, own, repeat),
        changed_by=ADMIN,
        people=org,
    )


def _clear(db: Session, run: RunView, *, key: str = "act-1", digest: str = DIGEST):
    return take_clearance(
        db,
        tenant_id=TENANT,
        declaration=DECLARATIONS[run.process_code],
        run_id=run.id,
        subject_id=run.subject_id,
        content_digest=digest,
        command=run.command,
        acted_by=BOLA,
        act_key=key,
    )


def _actions(db: Session) -> list[str]:
    return list(db.scalars(select(AuditEvent.action)))


LARGE = Definition(
    paths=(
        Path(
            when=(_over("5000000"),),
            steps=(
                _approval("Finance manager", Who(WhoKind.PERSON, str(FIONA))),
                _approval("Director", _role("director")),
            ),
        ),
    ),
    otherwise=(_approval("Any finance reviewer", _role("finance")),),
)


# ── Journal ─────────────────────────────────────────────────────────────────


def test_approval_is_on_by_default_and_the_default_definition_works(
    db: Session, org: Organisation
) -> None:
    run = _journal(db, org)
    assert run.state is RunState.OPEN
    with pytest.raises(RunRefused):
        _clear(db, run)
    run = _vote(db, org, run, FIONA)
    assert (run.state, run.basis) == (RunState.COMPLETED, Basis.APPROVED)
    clearance = _clear(db, run)
    assert not clearance.already_acted
    assert _clear(db, run).already_acted
    with pytest.raises(RunRefused):
        _clear(db, run, key="second")
    assert _actions(db).count("approvals.action_taken") == 1


def test_a_large_journal_needs_two_people_in_order(
    db: Session, org: Organisation
) -> None:
    _publish(db, org, LARGE)
    run = _journal(db, org, amount="8000000")
    with pytest.raises(NotEligible):
        _vote(db, org, run, DAYO)
    run = _vote(db, org, run, FIONA)
    assert (run.state, run.current_position) == (RunState.OPEN, 2)
    assert _vote(db, org, run, DAYO).basis is Basis.APPROVED


def test_edited_content_is_not_covered(db: Session, org: Organisation) -> None:
    run = _journal(db, org)
    with pytest.raises(ContentChanged):
        _vote(db, org, run, FIONA, digest=EDITED)
    run = _vote(db, org, run, FIONA)
    with pytest.raises(ContentChanged):
        _clear(db, run, digest=EDITED)


def test_one_person_cannot_vote_twice_on_a_step(db: Session, org: Organisation) -> None:
    _publish(
        db,
        org,
        Definition(otherwise=(_approval("Two", _role("finance"), how_many=2),)),
    )
    run = _journal(db, org)
    run = _vote(db, org, run, FIONA)
    with pytest.raises(DuplicateDecision):
        _vote(db, org, run, FIONA)
    assert _vote(db, org, run, FEMI).state is RunState.COMPLETED


def test_an_approver_must_hold_the_act_permission(
    db: Session, org: Organisation
) -> None:
    run = _journal(db, org)
    org.permissions[APPROVE_JOURNAL].discard(FIONA)
    with pytest.raises(NotEligible):
        _vote(db, org, run, FIONA)


def test_own_approval_is_allowed_unless_a_second_person_is_required(
    db: Session, org: Organisation
) -> None:
    own = _journal(db, org, subject="c", preparer=FIONA)
    with pytest.raises(ReasonRequired):
        _vote(db, org, own, FIONA)
    assert _vote(db, org, own, FIONA, reason="sole").state is RunState.COMPLETED
    assert "approvals.own_approval" in _actions(db)
    _settings(db, org, own=False)
    refused = _journal(db, org, subject="a", preparer=FIONA)
    with pytest.raises(SelfApprovalRefused):
        _vote(db, org, refused, FIONA, reason="sole")
    _settings(db, org, own=True)
    # Items already started keep the setting they started with.
    with pytest.raises(SelfApprovalRefused):
        _vote(db, org, refused, FIONA, reason="sole")
    run = _journal(db, org, subject="b", preparer=FIONA)
    with pytest.raises(ReasonRequired):
        _vote(db, org, run, FIONA)
    assert _vote(db, org, run, FIONA, reason="sole").state is RunState.COMPLETED
    assert "approvals.own_approval" in _actions(db)


def test_switching_approval_off_records_not_needed(
    db: Session, org: Organisation
) -> None:
    _settings(db, org, required=False)
    run = _journal(db, org)
    assert (run.state, run.basis) == (RunState.COMPLETED, Basis.NOT_NEEDED)
    assert run.steps[0].state is StepState.SKIPPED
    assert _clear(db, run).basis is Basis.NOT_NEEDED


def test_only_a_permitted_person_changes_settings_or_publishes(
    db: Session, org: Organisation
) -> None:
    with pytest.raises(PermissionRefused):
        set_settings(
            db,
            tenant_id=TENANT,
            declaration=JOURNAL,
            settings=ProcessSettings(False, False),
            changed_by=BOLA,
            people=org,
        )
    with pytest.raises(PermissionRefused):
        save_draft(
            db,
            tenant_id=TENANT,
            declaration=JOURNAL,
            definition=LARGE,
            saved_by=BOLA,
            people=org,
        )


def _only(step: Step) -> Definition:
    return Definition(otherwise=(step,))


def _when(condition: Condition) -> Definition:
    step = _approval("A", _role("finance"))
    return Definition(paths=(Path((condition,), (step,)),), otherwise=(step,))


@pytest.mark.parametrize(
    "definition",
    [
        _when(Condition("colour", Operator.EQUALS, "red")),
        _when(Condition("amount", Operator.GREATER_THAN, 5)),
        _when(Condition("manual", Operator.GREATER_THAN, True)),
        Definition(
            paths=(
                Path((_over("10"),), (_FINANCE,)),
                Path(
                    (
                        Condition(
                            "amount",
                            Operator.GREATER_THAN,
                            Money.of("5", currency("USD")),
                        ),
                    ),
                    (_FINANCE,),
                ),
            ),
            otherwise=(_FINANCE,),
        ),
        _only(_approval("A", _role("nobody"))),
        _only(_approval("A", Who(WhoKind.PERSON, str(uuid.uuid4())))),
        _only(_approval("A", _role("director"), how_many=2)),
        _only(_approval("A", _role("it"))),  # nobody there may approve
        Definition(otherwise=()),
        _only(_task("T", _role("finance"))),
    ],
)
def test_publish_refuses_what_cannot_work(
    db: Session, org: Organisation, definition: Definition
) -> None:
    with pytest.raises(InvalidDefinition):
        _publish(db, org, definition)


def test_publish_notes_that_only_the_publisher_can_approve(
    db: Session, org: Organisation
) -> None:
    org.permissions[APPROVE_JOURNAL].add(ADMIN)
    published = _publish(
        db, org, _only(_approval("A", Who(WhoKind.PERSON, str(ADMIN))))
    )
    assert published.version == 1
    assert "Only you" in published.notes[0]


def test_requiring_approval_needs_a_published_approval_step(
    db: Session, org: Organisation
) -> None:
    _settings(db, org, required=False)
    _publish(db, org, Definition(otherwise=()))
    with pytest.raises(InvalidDefinition):
        _settings(db, org, required=True)


def test_an_item_keeps_the_version_it_started_on(
    db: Session, org: Organisation
) -> None:
    first = _journal(db, org, subject="a")
    published = _publish(db, org, LARGE)
    second = _journal(db, org, subject="b", amount="8000000")
    assert (first.definition_version, second.definition_version) == (
        1,
        published.version,
    )
    assert len(get_run(db, tenant_id=TENANT, run_id=first.id).steps) == 1
    assert len(second.steps) == 2


def test_a_missing_fact_refuses_the_submission(db: Session, org: Organisation) -> None:
    _publish(db, org, LARGE)
    with pytest.raises(InvalidFacts):
        start_run(
            db,
            tenant_id=TENANT,
            declaration=JOURNAL,
            subject_id="j",
            content_digest=DIGEST,
            command="accounting.journals.post",
            submitted_by=BOLA,
            own_people={"preparer": BOLA},
            facts={},
            idempotency_key="k",
            people=org,
        )


def test_a_submission_is_idempotent_and_one_per_item(
    db: Session, org: Organisation
) -> None:
    first = _journal(db, org, key="k")
    assert _journal(db, org, key="k").id == first.id
    with pytest.raises(ContentChanged):
        _journal(db, org, key="k", digest=EDITED)
    with pytest.raises(RunRefused):
        _journal(db, org)


@pytest.mark.parametrize(
    ("vote", "state"),
    [
        (DecisionAction.REJECT, RunState.REJECTED),
        (DecisionAction.SEND_BACK, RunState.SENT_BACK),
    ],
)
def test_reject_and_send_back_need_a_reason_and_allow_resubmission(
    db: Session, org: Organisation, vote: DecisionAction, state: RunState
) -> None:
    run = _journal(db, org)
    with pytest.raises(ReasonRequired):
        _vote(db, org, run, FIONA, vote=vote)
    assert _vote(db, org, run, FIONA, vote=vote, reason="wrong").state is state
    with pytest.raises(ContentChanged, match="look again"):
        _vote(db, org, run, FEMI)
    assert _journal(db, org, digest=EDITED).state is RunState.OPEN


def test_cancel_by_submitter_or_a_permitted_person(
    db: Session, org: Organisation
) -> None:
    run = _journal(db, org, subject="a")
    with pytest.raises(NotRequester):
        cancel_run(db, tenant_id=TENANT, run_id=run.id, cancelled_by=FIONA, reason="no")
    cancelled = cancel_run(
        db, tenant_id=TENANT, run_id=run.id, cancelled_by=BOLA, reason="mistake"
    )
    assert cancelled.state is RunState.CANCELLED
    other = _journal(db, org, subject="b")
    with pytest.raises(PermissionRefused):
        manage_cancel_run(
            db,
            tenant_id=TENANT,
            run_id=other.id,
            cancelled_by=FIONA,
            reason="no",
            people=org,
        )
    assert (
        manage_cancel_run(
            db,
            tenant_id=TENANT,
            run_id=other.id,
            cancelled_by=ADMIN,
            reason="stale",
            people=org,
        ).state
        is RunState.CANCELLED
    )


def test_a_step_nobody_can_take_is_blocked_then_reassigned(
    db: Session, org: Organisation
) -> None:
    org.roles["finance"] = set()
    run = _journal(db, org)
    (blocked,) = blocked_steps(
        db, tenant_id=TENANT, viewed_by=ADMIN, declarations=DECLARATIONS, people=org
    )
    assert (blocked.run_id, blocked.available, blocked.needed) == (run.id, 0, 1)
    assert run.state is RunState.OPEN
    run = reassign_step(
        db,
        tenant_id=TENANT,
        declaration=JOURNAL,
        run_id=run.id,
        position=1,
        assignees=(Who(WhoKind.PERSON, str(DAYO)),),
        reassigned_by=ADMIN,
        reason="finance is away",
        people=org,
    )
    assert _vote(db, org, run, DAYO).state is RunState.COMPLETED


def test_a_recorded_delegate_votes_on_a_run(db: Session, org: Organisation) -> None:
    run = _journal(db, org)
    with pytest.raises(DelegationRefused):
        _vote(db, org, run, ADA, on_behalf_of=FIONA)
    create_delegation(
        db,
        tenant_id=TENANT,
        created_by=FIONA,
        from_person=FIONA,
        to_person=ADA,
        starts_on=TODAY,
        ends_on=TODAY,
        permissions=org,
    )
    (item,) = waiting_for(
        db, tenant_id=TENANT, person_id=ADA, declarations=DECLARATIONS, people=org
    )
    assert item.on_behalf_of == FIONA
    assert _vote(db, org, run, ADA, on_behalf_of=FIONA).state is RunState.COMPLETED


def test_a_delegate_does_not_decide_their_own_item(
    db: Session, org: Organisation
) -> None:
    create_delegation(
        db,
        tenant_id=TENANT,
        created_by=FIONA,
        from_person=FIONA,
        to_person=ADA,
        starts_on=TODAY,
        ends_on=TODAY,
        permissions=org,
    )
    run = _journal(db, org, preparer=ADA, submitted_by=ADA)
    with pytest.raises(DelegationRefused):
        _vote(db, org, run, ADA, on_behalf_of=FIONA, reason="sole")


def test_waiting_for_me_hides_own_and_other_peoples_items(
    db: Session, org: Organisation
) -> None:
    _settings(db, org, own=False)
    _journal(db, org, preparer=FIONA)

    def waiting(person: uuid.UUID) -> int:
        return len(
            waiting_for(
                db,
                tenant_id=TENANT,
                person_id=person,
                declarations=DECLARATIONS,
                people=org,
            )
        )

    assert (waiting(FIONA), waiting(FEMI), waiting(BOLA)) == (0, 1, 0)


def test_process_requests_stay_off_the_policy_surface(
    db: Session, org: Organisation
) -> None:
    _journal(db, org)
    (request_id,) = db.scalars(select(ApprovalRequest.id)).all()
    assert list_tenant_requests(db, tenant_id=TENANT).total == 0
    with pytest.raises(PolicyNotFound):
        get_tenant_request(db, tenant_id=TENANT, request_id=request_id)


def test_another_tenant_cannot_address_a_run(db: Session, org: Organisation) -> None:
    run = _journal(db, org)
    with pytest.raises(RunNotFound):
        get_run(db, tenant_id=uuid.uuid4(), run_id=run.id)


def test_a_fact_of_a_run_that_isnt_there_is_refused(
    db: Session, org: Organisation
) -> None:
    run = _journal(db, org)
    assert run_fact(db, tenant_id=TENANT, run_id=run.id, name="unknown") is None
    for company, run_id in ((TENANT, uuid.uuid4()), (uuid.uuid4(), run.id)):
        with pytest.raises(RunNotFound):
            run_fact(db, tenant_id=company, run_id=run_id, name="amount")


# ── Onboarding ──────────────────────────────────────────────────────────────


def test_onboarding_runs_its_tasks_in_order_then_signs_off(
    db: Session, org: Organisation
) -> None:
    run = _onboarding(db, org, vehicle=True)
    assert [s.label for s in run.steps][2] == "Fleet confirms the vehicle"
    assert run.steps[0].due_on is not None
    with pytest.raises(RunRefused):
        _vote(db, org, run, HANA)  # a task is not voted on
    with pytest.raises(NotEligible):
        _done(db, org, run, HANA)
    run = _done(db, org, run, ITEM)
    run = _done(db, org, run, HANA)
    run = _done(db, org, run, FLEET)
    run = _vote(db, org, run, HANA)
    assert (run.state, run.basis) == (RunState.COMPLETED, Basis.APPROVED)
    assert _actions(db).count("approvals.task_completed") == 3


def test_onboarding_without_a_vehicle_skips_fleet(
    db: Session, org: Organisation
) -> None:
    run = _onboarding(db, org, vehicle=False)
    assert [s.kind for s in run.steps] == [
        StepKind.TASK,
        StepKind.TASK,
        StepKind.APPROVAL,
    ]


def test_onboarding_with_approval_off_is_tasks_only(
    db: Session, org: Organisation
) -> None:
    _settings(db, org, required=False, declaration=ONBOARDING)
    default = ONBOARDING.default_definition
    _publish(
        db,
        org,
        replace(default, paths=(), otherwise=(_IT, _HR)),
        ONBOARDING,
    )
    run = _onboarding(db, org, vehicle=False)
    run = _done(db, org, run, ITEM)
    run = _done(db, org, run, HANA)
    assert (run.state, run.basis) == (RunState.COMPLETED, Basis.NOT_NEEDED)


# ── Expense claims: two amount tiers ────────────────────────────────────────


def _claim(db: Session, org: Organisation, amount: Money) -> RunView:
    org.managers[BOLA] = FEMI
    return start_run(
        db,
        tenant_id=TENANT,
        declaration=EXPENSE,
        subject_id="claim-1",
        content_digest=DIGEST,
        command="expenses.claims.approve",
        submitted_by=BOLA,
        own_people={"claimant": BOLA},
        facts={"amount": amount},
        idempotency_key="claim-1",
        people=org,
    )


@pytest.mark.parametrize(
    ("amount", "labels"),
    [
        ("99999.99", ["Line manager"]),
        ("100000", ["Line manager"]),
        ("100000.01", ["Line manager", "Finance"]),
        ("500000", ["Line manager", "Finance"]),
        ("500000.01", ["Line manager", "Finance", "Director"]),
    ],
)
def test_the_amount_picks_the_path(
    db: Session, org: Organisation, amount: str, labels: list[str]
) -> None:
    run = _claim(db, org, _naira(amount))
    assert [step.label for step in run.steps] == labels


def test_a_claim_over_the_first_limit_needs_manager_then_finance(
    db: Session, org: Organisation
) -> None:
    run = _claim(db, org, _naira("120000"))
    run = _vote(db, org, run, FEMI)
    assert _vote(db, org, run, FIONA).basis is Basis.APPROVED


def test_an_amount_in_another_currency_is_refused(
    db: Session, org: Organisation
) -> None:
    with pytest.raises(LimitCurrencyMismatch, match="USD.*NGN"):
        _claim(db, org, Money.of("10", currency("USD")))


# ── Declaration defaults and organisation days ──────────────────────────────


def test_due_days_are_counted_from_the_organisations_date(
    db: Session, org: Organisation, monkeypatch: pytest.MonkeyPatch
) -> None:
    zone = ZoneInfo("Pacific/Kiritimati")  # 14 hours ahead of UTC
    _in_zone(monkeypatch, "Pacific/Kiritimati")
    before = datetime.now(zone).date()
    run = _onboarding(db, org, vehicle=False)
    after = datetime.now(zone).date()
    assert run.steps[0].due_on in {
        before + timedelta(days=2),
        after + timedelta(days=2),
    }


# ── A module may not ship approval off ──────────────────────────────────────


def test_a_declaration_cannot_ship_with_approval_off() -> None:
    with pytest.raises(InvalidDefinition):
        replace(JOURNAL, default_settings=ProcessSettings(approval_required=False))
    with pytest.raises(InvalidDefinition):
        replace(JOURNAL, default_definition=Definition(otherwise=()))
    with pytest.raises(InvalidDefinition):
        replace(
            JOURNAL,
            default_definition=Definition(otherwise=(), otherwise_no_approval=True),
        )


# ── "No approval needed" ────────────────────────────────────────────────────


def _under(limit: str) -> Condition:
    return Condition("amount", Operator.LESS_THAN, _naira(limit))


def test_a_marked_path_needs_no_approval_while_approval_stays_on(
    db: Session, org: Organisation
) -> None:
    _publish(
        db,
        org,
        Definition(
            paths=(Path((_under("50000"),), (), no_approval_needed=True),),
            otherwise=(_FINANCE,),
        ),
    )
    small = _journal(db, org, subject="a", amount="100")
    assert (small.state, small.basis) == (RunState.COMPLETED, Basis.NOT_NEEDED)
    assert _journal(db, org, subject="b", amount="60000").state is RunState.OPEN
    _settings(db, org, required=True)


@pytest.mark.parametrize(
    "definition",
    [
        Definition(paths=(Path((_under("50000"),), ()),), otherwise=(_FINANCE,)),
        Definition(
            paths=(Path((_under("50000"),), (_FINANCE,), no_approval_needed=True),),
            otherwise=(_FINANCE,),
        ),
    ],
)
def test_a_path_is_not_free_of_approval_by_accident(
    db: Session, org: Organisation, definition: Definition
) -> None:
    with pytest.raises(InvalidDefinition):
        _publish(db, org, definition)


# ── One person on two steps ─────────────────────────────────────────────────


def _two_steps(db: Session, org: Organisation) -> RunView:
    _publish(
        db,
        org,
        Definition(
            otherwise=(
                _approval("First", _role("finance")),
                _approval("Second", _role("finance")),
            )
        ),
    )
    return _journal(db, org)


def _lend(db: Session, org: Organisation, owner: uuid.UUID, to: uuid.UUID) -> None:
    create_delegation(
        db,
        tenant_id=TENANT,
        created_by=owner,
        from_person=owner,
        to_person=to,
        starts_on=TODAY,
        ends_on=TODAY,
        permissions=org,
    )


def test_one_person_may_approve_two_steps_by_default(
    db: Session, org: Organisation
) -> None:
    run = _vote(db, org, _two_steps(db, org), FIONA)
    assert _vote(db, org, run, FIONA).state is RunState.COMPLETED


def test_the_different_person_setting(db: Session, org: Organisation) -> None:
    _settings(db, org, repeat=False)
    run = _vote(db, org, _two_steps(db, org), FIONA)
    with pytest.raises(DuplicateDecision):
        _vote(db, org, run, FIONA)
    assert not waiting_for(
        db, tenant_id=TENANT, person_id=FIONA, declarations=DECLARATIONS, people=org
    )
    assert _vote(db, org, run, FEMI).state is RunState.COMPLETED


@pytest.mark.parametrize(
    ("first", "first_for", "second", "second_for"),
    [
        (DAYO, None, DAYO, FEMI),  # the delegate voted as themselves first
        (ADA, FIONA, FIONA, None),  # the delegator was voted for first
        (FIONA, None, ADA, FIONA),  # the delegator voted first
    ],
)
def test_delegation_does_not_get_round_the_different_person_setting(
    db: Session,
    org: Organisation,
    first: uuid.UUID,
    first_for: uuid.UUID | None,
    second: uuid.UUID,
    second_for: uuid.UUID | None,
) -> None:
    org.roles["finance"] = {FIONA, FEMI, DAYO}
    _settings(db, org, repeat=False)
    _lend(db, org, FIONA, ADA)
    _lend(db, org, FEMI, DAYO)
    run = _vote(db, org, _two_steps(db, org), first, on_behalf_of=first_for)
    with pytest.raises(DuplicateDecision):
        _vote(db, org, run, second, on_behalf_of=second_for)


def test_publish_counts_the_different_people_needed(
    db: Session, org: Organisation
) -> None:
    org.roles["finance"] = {FIONA}
    _settings(db, org, repeat=False)
    with pytest.raises(InvalidDefinition):
        _two_steps(db, org)


# ── Paths that cannot be reached ────────────────────────────────────────────


def _manual(value: bool) -> Condition:
    return Condition("manual", Operator.EQUALS, value)


@pytest.mark.parametrize(
    "paths",
    [
        ((_over("100000"),), (_over("500000"),)),
        ((_under("500000"),), (_under("100000"),)),
        ((_manual(True),), (_manual(True), _over("10"))),
        (
            (Condition("amount", Operator.ONE_OF, (_naira("1"), _naira("2"))),),
            (Condition("amount", Operator.EQUALS, _naira("2")),),
        ),
        ((_over("10"),), (Condition("amount", Operator.EQUALS, _naira("11")),)),
        ((_over("500"), _under("100")),),
        ((_manual(True), _manual(False)),),
    ],
)
def test_publish_refuses_a_path_that_can_never_be_taken(
    db: Session, org: Organisation, paths: tuple[tuple[Condition, ...], ...]
) -> None:
    definition = Definition(
        paths=tuple(Path(when, (_FINANCE,)) for when in paths), otherwise=(_FINANCE,)
    )
    with pytest.raises(InvalidDefinition):
        _publish(db, org, definition)


def test_publish_accepts_the_narrower_path_first(
    db: Session, org: Organisation
) -> None:
    _publish(
        db,
        org,
        Definition(
            paths=(
                Path((_over("500000"),), (_FINANCE,)),
                Path((_over("100000"),), (_FINANCE,)),
            ),
            otherwise=(_FINANCE,),
        ),
    )


def test_publish_refuses_an_impossible_due_date(db: Session, org: Organisation) -> None:
    step = replace(_FINANCE, due_in_days=10**9)
    with pytest.raises(InvalidDefinition):
        _publish(db, org, _only(step))


# ── Delegated votes and reassignment ────────────────────────────────────────


def test_a_delegated_vote_uses_up_the_delegator_too(
    db: Session, org: Organisation
) -> None:
    _publish(
        db,
        org,
        Definition(otherwise=(_approval("Two", _role("finance"), how_many=2),)),
    )
    _lend(db, org, FIONA, ADA)
    run = _vote(db, org, _journal(db, org), ADA, on_behalf_of=FIONA)
    with pytest.raises(RunRefused):
        reassign_step(
            db,
            tenant_id=TENANT,
            declaration=JOURNAL,
            run_id=run.id,
            position=1,
            assignees=(Who(WhoKind.PERSON, str(FIONA)),),
            reassigned_by=ADMIN,
            reason="only Fiona",
            people=org,
        )
    org.roles["finance"] = {FIONA}
    (blocked,) = blocked_steps(
        db, tenant_id=TENANT, viewed_by=ADMIN, declarations=DECLARATIONS, people=org
    )
    assert (blocked.available, blocked.needed) == (1, 2)


# ── Stored definitions, settings and submissions ────────────────────────────


def test_a_definition_that_no_longer_fits_the_declaration_refuses(
    db: Session, org: Organisation
) -> None:
    _publish(db, org, _when(_manual(True)))
    changed = replace(
        JOURNAL,
        facts=(Fact("amount", FactKind.AMOUNT), Fact("manual", FactKind.TEXT)),
    )
    with pytest.raises(InvalidDefinition):
        start_run(
            db,
            tenant_id=TENANT,
            declaration=changed,
            subject_id="j",
            content_digest=DIGEST,
            command="accounting.journals.post",
            submitted_by=BOLA,
            own_people={"preparer": BOLA},
            facts={"amount": _naira("1"), "manual": "yes"},
            idempotency_key="k",
            people=org,
        )


def test_the_old_setting_is_read_from_the_locked_row(
    db: Session, org: Organisation
) -> None:
    _settings(db, org, own=False)
    held = db.scalars(select(ProcessSetting)).one()
    db.execute(
        update(ProcessSetting)
        .values(allow_own_approval=True)
        .execution_options(synchronize_session=False)
    )  # somebody else, while this session still holds the row
    _settings(db, org, own=False)
    assert held.allow_own_approval is False
    assert db.scalar(select(ProcessSetting.allow_own_approval)) is False
    details = db.scalars(
        select(AuditEvent.details).where(
            AuditEvent.action == "approvals.settings_changed"
        )
    ).all()
    assert any(entry["old_allow_own_approval"] for entry in details)


def test_a_repeated_key_compares_own_people(db: Session, org: Organisation) -> None:
    _journal(db, org, key="k")
    with pytest.raises(ContentChanged):
        _journal(db, org, key="k", preparer=FIONA)


def test_a_clerk_must_say_whose_line_manager_decides(
    db: Session, org: Organisation
) -> None:
    org.managers.update({BOLA: FEMI, ADA: DAYO})

    def start(line_manager_of: uuid.UUID | None) -> RunView:
        return start_run(
            db,
            tenant_id=TENANT,
            declaration=EXPENSE,
            subject_id="claim-2",
            content_digest=DIGEST,
            command="expenses.claims.approve",
            submitted_by=BOLA,
            own_people={"claimant": ADA},
            facts={"amount": _naira("5")},
            idempotency_key="claim-2",
            people=org,
            line_manager_of=line_manager_of,
        )

    with pytest.raises(InvalidFacts):
        start(None)
    assert start(ADA).steps[0].assignees == (Who(WhoKind.PERSON, str(DAYO)),)


def test_the_run_keeps_the_facts_that_chose_its_path(
    db: Session, org: Organisation
) -> None:
    _journal(db, org, amount="42")
    facts = db.scalars(select(ProcessRun.facts)).one()
    assert facts["amount"]["currency"] == "NGN"


# ── An unused approval ──────────────────────────────────────────────────────


@pytest.mark.parametrize("managed", [False, True])
def test_an_unused_approval_blocks_a_new_run_until_cancelled(
    db: Session, org: Organisation, managed: bool
) -> None:
    run = _vote(db, org, _journal(db, org), FIONA)
    with pytest.raises(RunRefused):
        _journal(db, org)
    if managed:
        manage_cancel_run(
            db,
            tenant_id=TENANT,
            run_id=run.id,
            cancelled_by=ADMIN,
            reason="stale",
            people=org,
        )
    else:
        cancel_run(
            db, tenant_id=TENANT, run_id=run.id, cancelled_by=BOLA, reason="stale"
        )
    with pytest.raises(RunRefused):
        _clear(db, run)
    assert _journal(db, org).state is RunState.OPEN


def test_a_used_approval_cannot_be_cancelled(db: Session, org: Organisation) -> None:
    run = _vote(db, org, _journal(db, org), FIONA)
    _clear(db, run)
    with pytest.raises(RunRefused):
        manage_cancel_run(
            db,
            tenant_id=TENANT,
            run_id=run.id,
            cancelled_by=ADMIN,
            reason="late",
            people=org,
        )


# ── Publishing and settings say what they change ────────────────────────────


def test_publishing_names_every_path_marked_as_needing_no_approval(
    db: Session, org: Organisation
) -> None:
    published = _publish(
        db,
        org,
        Definition(
            paths=(
                Path((_under("10"),), (), no_approval_needed=True),
                Path((_under("20"),), (_FINANCE,)),
            ),
            otherwise=(),
            otherwise_no_approval=True,
        ),
    )
    assert published.notes == (
        "Path 1 is marked 'no approval needed'.",
        "Path otherwise is marked 'no approval needed'.",
    )
    details = db.scalars(
        select(AuditEvent.details).where(
            AuditEvent.action == "approvals.definition_published"
        )
    ).one()
    assert details["no_approval_paths"] == ["1", "otherwise"]


def test_limits_must_agree_on_the_whole_currency(
    db: Session, org: Organisation
) -> None:
    whole = Money.of("500", Currency("NGN", 0))
    definition = Definition(
        paths=(
            Path((_under("10"),), (_FINANCE,)),
            Path(
                (Condition("amount", Operator.GREATER_THAN, whole),),
                (_FINANCE,),
            ),
        ),
        otherwise=(_FINANCE,),
    )
    with pytest.raises(InvalidDefinition, match="minor units"):
        _publish(db, org, definition)


def test_a_damaged_stored_amount_is_the_modules_own_error(
    db: Session, org: Organisation
) -> None:
    _publish(db, org, LARGE)
    row = db.scalars(select(ProcessDefinition)).one()
    document = json.loads(json.dumps(row.document))
    document["paths"][0]["when"][0]["value"]["amount"] = "not a number"
    row.document = document
    db.flush()
    with pytest.raises(InvalidDefinition):
        _journal(db, org)


@pytest.mark.parametrize(
    ("steps", "blocked"),
    [
        ((_role("director"), _role("director")), "S2"),
        # Three people for three places, but two places take only Fiona.
        (
            (
                Who(WhoKind.PERSON, str(FIONA)),
                Who(WhoKind.PERSON, str(FIONA)),
                _role("finance"),
            ),
            "S2",
        ),
        ((_role("finance"), _role("finance")), None),
    ],
)
def test_switching_on_different_person_warns_of_a_blocked_step(
    db: Session, org: Organisation, steps: tuple[Who, ...], blocked: str | None
) -> None:
    org.roles["finance"] = {FIONA, FEMI, DAYO}
    _publish(
        db,
        org,
        Definition(
            otherwise=tuple(
                _approval(f"S{n}", who) for n, who in enumerate(steps, start=1)
            )
        ),
    )
    notes = _settings(db, org, repeat=False).notes
    if blocked is None:
        assert notes == ()
    else:
        assert len(notes) == 1
        assert f"path otherwise, step '{blocked}'" in notes[0]
    # Already on: nothing was switched.
    assert _settings(db, org, repeat=False).notes == ()


def test_every_setting_says_what_it_means() -> None:
    assert set(PROCESS_SETTING_TEXT) == {f.name for f in fields(ProcessSettings)}
    meaning = PROCESS_SETTING_TEXT["allow_own_approval"][1]
    assert "Off: nobody can approve, reject or send back their own item" in meaning


def test_a_role_without_the_right_is_not_published_as_approver(db: Session) -> None:
    org = Organisation()
    name = next(iter(org.roles))
    org.lacking.add(name)

    with pytest.raises(InvalidDefinition, match="does not hold"):
        _publish(db, org, Definition(otherwise=(_approval("Approver", _role(name)),)))
