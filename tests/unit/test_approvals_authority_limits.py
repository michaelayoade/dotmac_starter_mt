"""Authority limits, on a process invented here: grants from an animal shelter.

Nothing in approvals knows about any consuming module; what is limited is the
amount fact this declaration names. SQLite, so this proves the rules; the lock
is in `tests/test_approvals_authority_postgres.py`.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from dotmac_approvals import (
    AUTHORITY_LIMIT_TEXT,
    PROCESS_SETTING_TEXT,
    AboveApproved,
    Basis,
    DecisionAction,
    Definition,
    Fact,
    FactKind,
    InvalidDefinition,
    InvalidFacts,
    LimitPeriod,
    OverAuthorityLimit,
    PermissionRefused,
    ProcessDeclaration,
    ProcessSettings,
    RunRefused,
    RunState,
    RunView,
    Step,
    StepKind,
    Who,
    WhoKind,
    approvers_without_limit,
    blocked_steps,
    cancel_run,
    create_delegation,
    get_run,
    list_authority_limits,
    publish_definition,
    record_vote,
    remove_authority_limit,
    save_draft,
    set_authority_limit,
    set_settings,
    start_run,
    waiting_for,
)
from dotmac_approvals import module as approvals
from dotmac_approvals.models import ApprovalDecision
from dotmac_kernel import display, source_applications
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_actions import AuditActionRegistry, install_audit_actions
from dotmac_kernel.money import Money, currency
from dotmac_kernel.page_addresses import page_of
from sqlalchemy import create_engine, func, select, update
from sqlalchemy.orm import Session

from tests.expense_flow import APPROVAL_TABLES, sqlite_savepoints

TENANT = uuid.uuid4()
ADMIN, NIA, OMAR, PIA, QUIN = (uuid.uuid4() for _ in range(5))
DIGEST = "sha256:" + "c" * 64
DECIDE = "shelter.grants.decide"

GRANT = ProcessDeclaration(
    code="shelter.grant",
    subject_type="shelter.grant",
    facts=(Fact("sum", FactKind.AMOUNT),),
    own_people=("applicant",),
    commands=("shelter.grants.pay",),
    act_permission=DECIDE,
    limited_fact="sum",
    default_definition=Definition(
        otherwise=(Step(StepKind.APPROVAL, "Trustee", (Who(WhoKind.ROLE, "trustee"),)),)
    ),
)


class Shelter:
    def __init__(self) -> None:
        self.roles = {"trustee": {OMAR, PIA}, "chair": {PIA}}
        self.managers = {NIA: OMAR, OMAR: PIA, PIA: QUIN}
        self.permissions = {
            DECIDE: {OMAR, PIA, QUIN},
            "approvals.authority_limit.manage": {ADMIN},
            "approvals.run.manage": {ADMIN},
            "approvals.process.publish": {ADMIN},
            "approvals.delegation.manage": {ADMIN},
        }

    def holds(self, person_id: uuid.UUID, permission: str) -> bool:
        return person_id in self.permissions.get(permission, set())

    def holders(self, permission: str) -> frozenset[uuid.UUID]:
        return frozenset(self.permissions.get(permission, set()))

    def person_exists(self, person_id: uuid.UUID) -> bool:
        return person_id in {ADMIN, NIA, OMAR, PIA, QUIN}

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


@pytest.fixture
def org() -> Shelter:
    return Shelter()


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    monkeypatch.setattr(source_applications, "_host_application", "starter")
    monkeypatch.setattr(
        display, "load_display", lambda db, tenant_id: SimpleNamespace(timezone=UTC)
    )
    install_audit_actions(AuditActionRegistry.from_manifests([approvals]))
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_approvals": None}},
    )
    sqlite_savepoints(engine)
    for table in APPROVAL_TABLES:
        table.create(engine)
    with Session(engine) as session:
        yield session
    engine.dispose()


def _sum(amount: str, code: str = "NGN") -> Money:
    return Money.of(amount, currency(code))


def _limit(
    db: Session,
    org: Shelter,
    holder: uuid.UUID | str,
    amount: str,
    period: LimitPeriod = LimitPeriod.ITEM,
) -> None:
    who = (
        Who(WhoKind.ROLE, holder)
        if isinstance(holder, str)
        else Who(WhoKind.PERSON, str(holder))
    )
    set_authority_limit(
        db,
        tenant_id=TENANT,
        declaration=GRANT,
        holder=who,
        period=period,
        amount=_sum(amount),
        set_by=ADMIN,
        people=org,
    )


def _grant(db: Session, org: Shelter, amount: str | Money = "100", **kwargs) -> RunView:
    return start_run(
        db,
        tenant_id=TENANT,
        declaration=GRANT,
        subject_id=str(uuid.uuid4()),
        content_digest=DIGEST,
        command="shelter.grants.pay",
        submitted_by=NIA,
        own_people={"applicant": NIA},
        facts=kwargs.pop(
            "facts", {"sum": _sum(amount) if isinstance(amount, str) else amount}
        ),
        idempotency_key=str(uuid.uuid4()),
        people=org,
        **kwargs,
    )


def _vote(
    db: Session,
    org: Shelter,
    run: RunView,
    actor: uuid.UUID,
    vote: DecisionAction = DecisionAction.APPROVE,
    **kwargs,
) -> RunView:
    return record_vote(
        db,
        tenant_id=TENANT,
        declaration=GRANT,
        subject_id=run.subject_id,
        shown=get_run(db, tenant_id=TENANT, run_id=run.id).shown,
        actor_id=actor,
        vote=vote,
        people=org,
        **kwargs,
    )


def _votes(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(ApprovalDecision)) or 0


def test_no_limits_set_means_no_limit(db: Session, org: Shelter) -> None:
    assert _vote(db, org, _grant(db, org, "999999999"), OMAR).state is (
        RunState.COMPLETED
    )


def test_an_item_over_the_limit_is_refused_and_no_vote_is_saved(
    db: Session, org: Shelter
) -> None:
    _limit(db, org, OMAR, "100")
    run = _grant(db, org, "100.01")
    with pytest.raises(OverAuthorityLimit, match="over the item limit of 100"):
        _vote(db, org, run, OMAR)
    assert _votes(db) == 0
    _vote(db, org, _grant(db, org, "100"), OMAR)


def test_a_rejection_is_not_limited(db: Session, org: Shelter) -> None:
    _limit(db, org, OMAR, "1")
    run = _grant(db, org, "100")
    assert (
        _vote(db, org, run, OMAR, DecisionAction.REJECT, reason="no").state
        is RunState.REJECTED
    )


def test_the_highest_role_limit_applies_and_a_persons_own_replaces_it(
    db: Session, org: Shelter
) -> None:
    _limit(db, org, "trustee", "100")
    _limit(db, org, "chair", "500")
    _vote(db, org, _grant(db, org, "400"), PIA)
    with pytest.raises(OverAuthorityLimit):
        _vote(db, org, _grant(db, org, "400"), OMAR)
    _limit(db, org, PIA, "50")
    with pytest.raises(OverAuthorityLimit):
        _vote(db, org, _grant(db, org, "60"), PIA)
    _limit(db, org, OMAR, "1000")
    _vote(db, org, _grant(db, org, "900"), OMAR)


@pytest.mark.parametrize(
    "period", [p for p in LimitPeriod if p is not LimitPeriod.ITEM]
)
def test_a_period_limit_counts_what_was_already_approved(
    db: Session, org: Shelter, period: LimitPeriod
) -> None:
    _limit(db, org, OMAR, "250", period)
    _vote(db, org, _grant(db, org), OMAR)
    _vote(db, org, _grant(db, org), OMAR)
    third = _grant(db, org)
    with pytest.raises(OverAuthorityLimit, match=f"making 300.00 is over the {period}"):
        _vote(db, org, third, OMAR)
    _vote(db, org, third, PIA)  # somebody else's budget is their own

    db.execute(
        update(ApprovalDecision).values(
            decided_at=datetime.now(UTC) - timedelta(days=400)
        )
    )
    _vote(db, org, _grant(db, org, "250"), OMAR)


def test_every_period_set_applies(db: Session, org: Shelter) -> None:
    _limit(db, org, OMAR, "1000", LimitPeriod.MONTH)
    _limit(db, org, OMAR, "150", LimitPeriod.WEEK)
    _vote(db, org, _grant(db, org), OMAR)
    with pytest.raises(OverAuthorityLimit, match="week"):
        _vote(db, org, _grant(db, org), OMAR)


def test_a_withdrawn_or_rejected_item_gives_its_budget_back(
    db: Session, org: Shelter
) -> None:
    _limit(db, org, OMAR, "150", LimitPeriod.WEEK)
    run = _grant(db, org)
    _vote(db, org, run, OMAR)
    with pytest.raises(OverAuthorityLimit):
        _vote(db, org, _grant(db, org), OMAR)
    cancel_run(
        db, tenant_id=TENANT, run_id=run.id, cancelled_by=NIA, reason="not needed"
    )
    _vote(db, org, _grant(db, org), OMAR)


def test_another_currency_is_refused_not_converted(db: Session, org: Shelter) -> None:
    _limit(db, org, OMAR, "100")
    with pytest.raises(OverAuthorityLimit, match="no item limit in USD"):
        _vote(db, org, _grant(db, org, _sum("1", "USD")), OMAR)


def test_a_delegate_uses_the_delegators_limit(db: Session, org: Shelter) -> None:
    today = datetime.now(UTC).date()
    create_delegation(
        db,
        tenant_id=TENANT,
        from_person=OMAR,
        to_person=QUIN,
        starts_on=today,
        ends_on=today,
        created_by=ADMIN,
        permissions=org,
    )
    _limit(db, org, OMAR, "150", LimitPeriod.DAY)
    _limit(db, org, QUIN, "1", LimitPeriod.DAY)
    _vote(db, org, _grant(db, org), QUIN, on_behalf_of=OMAR)
    with pytest.raises(OverAuthorityLimit):
        _vote(db, org, _grant(db, org), OMAR)  # the delegate's use counts


def test_work_that_cannot_be_approved_is_hidden_and_shown_as_blocked(
    db: Session, org: Shelter
) -> None:
    _limit(db, org, "trustee", "50")
    run = _grant(db, org)
    mine = waiting_for(
        db,
        tenant_id=TENANT,
        person_id=OMAR,
        declarations={GRANT.code: GRANT},
        people=org,
    )
    assert mine == ()
    blocked = blocked_steps(
        db,
        tenant_id=TENANT,
        viewed_by=ADMIN,
        declarations={GRANT.code: GRANT},
        people=org,
    )
    assert [(b.run_id, b.available) for b in blocked] == [(run.id, 0)]


@pytest.mark.parametrize(
    ("facts", "needle"),
    [({}, "must be supplied"), ({"sum": _sum("-1")}, "negative")],
)
def test_a_limited_process_needs_a_usable_amount(
    db: Session, org: Shelter, facts: dict, needle: str
) -> None:
    with pytest.raises(InvalidFacts, match=needle):
        _grant(db, org, facts=facts)


def test_only_a_declared_amount_can_be_limited() -> None:
    with pytest.raises(InvalidDefinition, match="not a declared amount"):
        ProcessDeclaration(
            code="shelter.walk",
            subject_type="shelter.walk",
            facts=(),
            own_people=(),
            commands=("shelter.walks.book",),
            act_permission=DECIDE,
            limited_fact="sum",
            default_definition=GRANT.default_definition,
        )


def test_limits_are_managed_with_their_own_permission_and_can_be_removed(
    db: Session, org: Shelter
) -> None:
    with pytest.raises(PermissionRefused):
        set_authority_limit(
            db,
            tenant_id=TENANT,
            declaration=GRANT,
            holder=Who(WhoKind.PERSON, str(OMAR)),
            period=LimitPeriod.ITEM,
            amount=_sum("1"),
            set_by=OMAR,
            people=org,
        )
    with pytest.raises(InvalidDefinition, match="no role"):
        _limit(db, org, "ghosts", "1")
    _limit(db, org, OMAR, "1")
    _limit(db, org, OMAR, "2")
    (limit,) = list_authority_limits(db, tenant_id=TENANT, declaration=GRANT)
    assert limit.amount == _sum("2")
    remove_authority_limit(
        db,
        tenant_id=TENANT,
        declaration=GRANT,
        holder=limit.holder,
        period=limit.period,
        currency_code=limit.amount.currency.code,
        removed_by=ADMIN,
        people=org,
    )
    _vote(db, org, _grant(db, org), OMAR)
    assert "no limit applies" in AUTHORITY_LIMIT_TEXT


def _up_the_line(db: Session, org: Shelter) -> None:
    step = Step(StepKind.APPROVAL, "Manager", (Who(WhoKind.MANAGER_WITH_AUTHORITY),))
    for command in (save_draft, publish_definition):
        arguments = {"definition": Definition(otherwise=(step,))}
        command(
            db,
            tenant_id=TENANT,
            declaration=GRANT,
            **{"saved_by" if command is save_draft else "published_by": ADMIN},
            **(arguments if command is save_draft else {}),
            people=org,
        )


def _assigned(run: RunView) -> list[str]:
    return [who.ref for who in run.steps[0].assignees]


@pytest.mark.parametrize(
    ("amount", "approver"), [("10", OMAR), ("300", PIA), ("900", QUIN)]
)
def test_the_step_goes_up_to_the_first_manager_whose_limit_covers(
    db: Session, org: Shelter, amount: str, approver: uuid.UUID
) -> None:
    _up_the_line(db, org)
    _limit(db, org, OMAR, "100")
    _limit(db, org, PIA, "500")
    run = _grant(db, org, amount)
    assert _assigned(run) == [str(approver)]
    assert _vote(db, org, run, approver).state is RunState.COMPLETED


def test_with_no_limits_it_is_the_first_manager_who_may_approve(
    db: Session, org: Shelter
) -> None:
    _up_the_line(db, org)
    org.permissions[DECIDE] = {PIA, QUIN}
    assert _assigned(_grant(db, org)) == [str(PIA)]


def test_a_period_already_spent_moves_the_next_item_up(
    db: Session, org: Shelter
) -> None:
    _up_the_line(db, org)
    _limit(db, org, OMAR, "150", LimitPeriod.WEEK)
    first = _grant(db, org)
    _vote(db, org, first, OMAR)
    assert _assigned(_grant(db, org)) == [str(PIA)]


@pytest.mark.parametrize("chain", ["limits", "none", "loop"])
def test_nobody_able_to_approve_refuses_the_submission(
    db: Session, org: Shelter, chain: str
) -> None:
    _up_the_line(db, org)
    if chain == "limits":
        for person in (OMAR, PIA, QUIN):
            _limit(db, org, person, "1")
    elif chain == "none":
        org.managers = {}
    else:
        org.permissions[DECIDE] = set()
        org.managers = {NIA: OMAR, OMAR: PIA, PIA: OMAR}
    with pytest.raises(OverAuthorityLimit, match="no manager above"):
        _grant(db, org)


# ── Review findings, 22 December 2026 ───────────────────────────────────────


def _blocked(db: Session, org: Shelter):
    return blocked_steps(
        db,
        tenant_id=TENANT,
        viewed_by=ADMIN,
        declarations={GRANT.code: GRANT},
        people=org,
    )


def _waiting(db: Session, org: Shelter, person: uuid.UUID):
    return waiting_for(
        db,
        tenant_id=TENANT,
        person_id=person,
        declarations={GRANT.code: GRANT},
        people=org,
    )


def _settings(db: Session, org: Shelter, **kwargs) -> None:
    org.permissions["approvals.process.manage_settings"] = {ADMIN}
    set_settings(
        db,
        tenant_id=TENANT,
        declaration=GRANT,
        settings=ProcessSettings(**kwargs),
        changed_by=ADMIN,
        people=org,
    )


def test_a_renamed_roles_limit_refuses_and_is_shown(db: Session, org: Shelter) -> None:
    _limit(db, org, "trustee", "100")
    org.roles["directors"] = org.roles.pop("trustee")
    org.roles["chair"] = {OMAR}
    step = Step(StepKind.APPROVAL, "Chair", (Who(WhoKind.ROLE, "chair"),))
    save_draft(
        db,
        tenant_id=TENANT,
        declaration=GRANT,
        definition=Definition(otherwise=(step,)),
        saved_by=ADMIN,
        people=org,
    )
    publish_definition(
        db, tenant_id=TENANT, declaration=GRANT, published_by=ADMIN, people=org
    )
    run = _grant(db, org, "5000")

    with pytest.raises(OverAuthorityLimit, match="no role 'trustee'"):
        _vote(db, org, run, OMAR)

    assert _waiting(db, org, OMAR) == ()
    (blocked,) = _blocked(db, org)
    assert "no role 'trustee'" in (blocked.reason or "")
    remove_authority_limit(
        db,
        tenant_id=TENANT,
        declaration=GRANT,
        holder=Who(WhoKind.ROLE, "trustee"),
        period=LimitPeriod.ITEM,
        currency_code="NGN",
        removed_by=ADMIN,
        people=org,
    )
    _vote(db, org, run, OMAR)


def test_two_roles_in_two_currencies_do_not_break_the_lists(
    db: Session, org: Shelter
) -> None:
    _limit(db, org, "trustee", "100")
    set_authority_limit(
        db,
        tenant_id=TENANT,
        declaration=GRANT,
        holder=Who(WhoKind.ROLE, "chair"),
        period=LimitPeriod.ITEM,
        amount=_sum("5", "USD"),
        set_by=ADMIN,
        people=org,
    )
    run = _grant(db, org, "50")

    assert [i.run_id for i in _waiting(db, org, PIA)] == [run.id]
    assert _blocked(db, org) == ()
    _vote(db, org, run, PIA)


def test_one_limit_per_currency_and_spend_is_counted_apart(
    db: Session, org: Shelter
) -> None:
    for code, amount in (("NGN", "100"), ("USD", "50")):
        set_authority_limit(
            db,
            tenant_id=TENANT,
            declaration=GRANT,
            holder=Who(WhoKind.PERSON, str(OMAR)),
            period=LimitPeriod.YEAR,
            amount=_sum(amount, code),
            set_by=ADMIN,
            people=org,
        )
    assert len(list_authority_limits(db, tenant_id=TENANT, declaration=GRANT)) == 2

    _vote(db, org, _grant(db, org, _sum("50", "USD")), OMAR)
    _vote(db, org, _grant(db, org, "100"), OMAR)

    with pytest.raises(OverAuthorityLimit, match="year limit"):
        _vote(db, org, _grant(db, org, "1"), OMAR)


def test_the_audit_records_what_a_limit_was_and_marks_ones_own(
    db: Session, org: Shelter
) -> None:
    _limit(db, org, OMAR, "100")
    remove_authority_limit(
        db,
        tenant_id=TENANT,
        declaration=GRANT,
        holder=Who(WhoKind.PERSON, str(OMAR)),
        period=LimitPeriod.ITEM,
        currency_code="NGN",
        removed_by=ADMIN,
        people=org,
    )
    _limit(db, org, OMAR, "200")
    org.roles["keepers"] = {ADMIN}
    _limit(db, org, "keepers", "900")

    rows = list(db.scalars(select(AuditEvent).order_by(AuditEvent.occurred_at)))
    sets = [r.details for r in rows if r.action == "approvals.limit_set"]
    firsts = [d for d in sets if d["holder_kind"] == "person"]
    assert [d["old"] for d in firsts] == [None, None]
    assert [d["own_limit"] for d in sets] == [False, False, True]
    assert [r.action for r in rows].count("approvals.own_limit_changed") == 1


def test_approvers_can_be_required_to_have_a_limit(db: Session, org: Shelter) -> None:
    _limit(db, org, OMAR, "100")
    assert approvers_without_limit(
        db, tenant_id=TENANT, declaration=GRANT, viewed_by=ADMIN, people=org
    ) == tuple(sorted({PIA, QUIN}, key=str))
    run = _grant(db, org)
    _settings(db, org, require_approver_limit=True)

    with pytest.raises(OverAuthorityLimit, match="needs an approver limit"):
        _vote(db, org, run, PIA)
    _vote(db, org, run, OMAR)


def test_a_person_with_no_manager_is_refused_or_gets_the_fallback(
    db: Session, org: Shelter
) -> None:
    step = Step(StepKind.APPROVAL, "Manager", (Who(WhoKind.LINE_MANAGER),))
    save_draft(
        db,
        tenant_id=TENANT,
        declaration=GRANT,
        definition=Definition(otherwise=(step,)),
        saved_by=ADMIN,
        people=org,
    )
    publish_definition(
        db, tenant_id=TENANT, declaration=GRANT, published_by=ADMIN, people=org
    )
    del org.managers[NIA]

    with pytest.raises(RunRefused, match="has no manager"):
        _grant(db, org)

    _settings(db, org, fallback_approver=NIA)
    with pytest.raises(RunRefused, match="may not approve"):
        _grant(db, org)

    _settings(db, org, fallback_approver=QUIN)
    _vote(db, org, _grant(db, org), QUIN)


def test_the_authority_walk_starts_above_people_already_asked(
    db: Session, org: Shelter
) -> None:
    steps = (
        Step(StepKind.APPROVAL, "Manager", (Who(WhoKind.LINE_MANAGER),)),
        Step(StepKind.APPROVAL, "Authority", (Who(WhoKind.MANAGER_WITH_AUTHORITY),)),
    )
    save_draft(
        db,
        tenant_id=TENANT,
        declaration=GRANT,
        definition=Definition(otherwise=steps),
        saved_by=ADMIN,
        people=org,
    )
    publish_definition(
        db, tenant_id=TENANT, declaration=GRANT, published_by=ADMIN, people=org
    )
    _settings(db, org, allow_repeat_approver=False)

    run = _grant(db, org)

    assert [s.assignees[0].ref for s in run.steps] == [str(OMAR), str(PIA)]
    _vote(db, org, run, OMAR)
    assert _vote(db, org, run, PIA).state is RunState.COMPLETED


def test_the_help_says_how_limits_bind() -> None:
    for fact in ("each member", "approval is off", "does not exist"):
        assert fact in AUTHORITY_LIMIT_TEXT


# ── Amounts approved before, and the list of what is waiting ────────────────


REPEAT = replace(
    GRANT,
    facts=(*GRANT.facts, Fact("before", FactKind.AMOUNT)),
    approved_before_fact="before",
    title="Shelter grant",
    link="/shelter/grants/{subject_id}",
)


def _repeat(db: Session, org: Shelter, amount: str, before: str, **kwargs) -> RunView:
    return start_run(
        db,
        tenant_id=TENANT,
        declaration=REPEAT,
        subject_id=str(uuid.uuid4()),
        content_digest=DIGEST,
        command="shelter.grants.pay",
        submitted_by=NIA,
        own_people={"applicant": NIA},
        facts={"sum": _sum(amount), "before": _sum(before)},
        idempotency_key=str(uuid.uuid4()),
        people=org,
        **kwargs,
    )


def _within(db: Session, org: Shelter, **settings) -> None:
    org.permissions["approvals.process.manage_settings"] = {ADMIN}
    set_settings(
        db,
        tenant_id=TENANT,
        declaration=REPEAT,
        settings=ProcessSettings(**settings),
        changed_by=ADMIN,
        people=org,
    )


def test_an_item_within_what_was_approved_before_is_clear(
    db: Session, org: Shelter
) -> None:
    assert _repeat(db, org, "100", "100").state is RunState.OPEN
    _within(db, org, skip_within_approved=True)

    run = _repeat(db, org, "100", "100")

    assert run.state is RunState.COMPLETED and run.basis is Basis.ALREADY_APPROVED
    asked = _repeat(db, org, "100", "100", approval_asked=True)
    assert asked.state is RunState.OPEN and asked.basis is None


def test_an_item_above_it_is_approved_again_refused_or_allowed(
    db: Session, org: Shelter
) -> None:
    _within(db, org, skip_within_approved=True)
    assert _repeat(db, org, "101", "100").state is RunState.OPEN

    _within(db, org, above_approved=AboveApproved.REFUSE)
    with pytest.raises(RunRefused, match="above the amount"):
        _repeat(db, org, "101", "100")

    _within(db, org, above_approved=AboveApproved.ALLOW)
    assert _repeat(db, org, "101", "100").state is RunState.OPEN
    _within(db, org, above_approved=AboveApproved.ALLOW, skip_within_approved=True)
    assert _repeat(db, org, "101", "100").basis is Basis.ALREADY_APPROVED


def test_the_waiting_list_shows_what_the_module_declares(
    db: Session, org: Shelter
) -> None:
    _repeat(db, org, "101", "100", title="Roof repair")

    (item,) = waiting_for(
        db,
        tenant_id=TENANT,
        person_id=OMAR,
        declarations={REPEAT.code: REPEAT},
        people=org,
    )

    assert item.title == "Roof repair"
    assert item.link == page_of(item.subject_id, link="/shelter/grants/{subject_id}")
    assert item.amount == _sum("101") and item.age_days == 0


@pytest.mark.parametrize("link", ["https://x.example/{subject_id}", "//x", "/x"])
def test_a_link_must_be_a_local_path_to_the_item(link: str) -> None:
    with pytest.raises(InvalidDefinition, match="local path"):
        replace(REPEAT, link=link)


def test_the_fallback_who_already_decided_an_earlier_step_is_refused(
    db: Session, org: Shelter
) -> None:
    steps = (
        Step(StepKind.APPROVAL, "First", (Who(WhoKind.PERSON, str(OMAR)),)),
        Step(StepKind.APPROVAL, "Manager", (Who(WhoKind.LINE_MANAGER),)),
    )
    save_draft(
        db,
        tenant_id=TENANT,
        declaration=GRANT,
        definition=Definition(otherwise=steps),
        saved_by=ADMIN,
        people=org,
    )
    publish_definition(
        db, tenant_id=TENANT, declaration=GRANT, published_by=ADMIN, people=org
    )
    org.managers = {}
    _settings(db, org, allow_repeat_approver=False, fallback_approver=OMAR)

    with pytest.raises(RunRefused, match="already decides an earlier step"):
        _grant(db, org)


@pytest.mark.parametrize(
    "link",
    [
        "/grants/{subject_id}/{tab}",
        "/grants/{subject_id}}",
        "/\\elsewhere.example/{subject_id}",
        "/\t/elsewhere.example/{subject_id}",
    ],
)
def test_a_link_takes_one_placeholder_and_stays_local(link: str) -> None:
    with pytest.raises(InvalidDefinition, match="local path"):
        replace(GRANT, link=link)


def test_the_skip_setting_says_each_process_has_its_own_limits() -> None:
    _, meaning = PROCESS_SETTING_TEXT["skip_within_approved"]
    assert "own authority limits" in meaning
