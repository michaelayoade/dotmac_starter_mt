"""Sub reseller parity at the new tenant-only owner boundary."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from dotmac_customers.models import CustomerAccount
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ListContext
from dotmac_kernel.messaging.models import OutboxEvent
from dotmac_kernel.models import Base, Tenant
from dotmac_reseller_management import (
    BindCustomerAccount,
    BindMember,
    ChangeStatus,
    ContractError,
    CreateResellerAccount,
    PublishAuthority,
    SetParent,
    bind_customer_account,
    bind_member,
    create_account,
    customers_of_member,
    end_member_binding,
    publish_authority,
    require_own_customer,
    service,
    set_parent,
    transition_account,
)
from dotmac_reseller_management.models import (
    ALL_MODELS,
    ResellerAccount,
    ResellerRequest,
)
from dotmac_reseller_management.service import Conflict, InvalidTransition, NotFound
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import Session

from tests.past_the_orm import write_past_the_orm

TENANT_A = uuid.uuid4()
TENANT_B = uuid.uuid4()
NOW = datetime(2026, 8, 20, 10, 0, tzinfo=UTC)


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={
            "schema_translate_map": {
                "public": None,
                "mod_reseller": None,
                "mod_customers": None,
            }
        },
    )
    Base.metadata.create_all(
        engine,
        tables=(
            Tenant.__table__,
            OutboxEvent.__table__,
            *(model.__table__ for model in ALL_MODELS),
            CustomerAccount.__table__,
        ),
    )
    with Session(engine) as session:
        session.add_all(
            [
                Tenant(id=TENANT_A, slug="alpha", name="Alpha"),
                Tenant(id=TENANT_B, slug="bravo", name="Bravo"),
            ]
        )
        session.flush()
        yield session
    engine.dispose()


def _account(
    db: Session,
    *,
    scope: TenantScope,
    code: str,
    parent_account_id: uuid.UUID | None = None,
) -> ResellerAccount:
    return create_account(
        db,
        scope=scope,
        command=CreateResellerAccount(
            code=code,
            name=code.title(),
            party_role_ref=f"party-role:{code.lower()}",
            parent_account_id=parent_account_id,
        ),
        recorded_at=NOW,
    )


def test_child_authority_is_an_immutable_subset_of_parent_authority(
    db: Session,
) -> None:
    scope = TenantScope(TENANT_A)
    parent = _account(db, scope=scope, code="MASTER")
    parent_revision = publish_authority(
        db,
        scope=scope,
        command=PublishAuthority(
            account_id=parent.id,
            authority_codes=("customer.create", "customer.read"),
            evidence_ref="approval:master-v1",
        ),
        recorded_at=NOW,
    )
    child = _account(db, scope=scope, code="CHILD", parent_account_id=parent.id)

    with pytest.raises(Conflict, match="parent authority"):
        publish_authority(
            db,
            scope=scope,
            command=PublishAuthority(
                account_id=child.id,
                authority_codes=("billing.payout", "customer.read"),
                evidence_ref="approval:child-invalid",
            ),
            recorded_at=NOW,
        )

    first = publish_authority(
        db,
        scope=scope,
        command=PublishAuthority(
            account_id=child.id,
            authority_codes=("customer.read",),
            evidence_ref="approval:child-v1",
        ),
        recorded_at=NOW,
    )
    second = publish_authority(
        db,
        scope=scope,
        command=PublishAuthority(
            account_id=child.id,
            authority_codes=(),
            evidence_ref="approval:child-v2",
        ),
        recorded_at=NOW,
    )

    assert parent_revision.authority_codes == ["customer.create", "customer.read"]
    assert first.version_number == 1
    assert second.version_number == 2
    assert first.id != second.id


def test_hierarchy_rejects_cycles_and_cross_tenant_parents(db: Session) -> None:
    alpha = TenantScope(TENANT_A)
    bravo = TenantScope(TENANT_B)
    root = _account(db, scope=alpha, code="ROOT")
    child = _account(db, scope=alpha, code="CHILD", parent_account_id=root.id)
    foreign = _account(db, scope=bravo, code="FOREIGN")

    with pytest.raises(Conflict, match="cycle"):
        set_parent(
            db,
            scope=alpha,
            command=SetParent(
                account_id=root.id,
                parent_account_id=child.id,
                evidence_ref="case:cycle",
            ),
            recorded_at=NOW,
        )
    with pytest.raises(Conflict, match="same tenant"):
        set_parent(
            db,
            scope=alpha,
            command=SetParent(
                account_id=root.id,
                parent_account_id=foreign.id,
                evidence_ref="case:cross-tenant",
            ),
            recorded_at=NOW,
        )


def test_bindings_are_idempotent_and_do_not_own_collaborator_rows(db: Session) -> None:
    scope = TenantScope(TENANT_A)
    account = _account(db, scope=scope, code="BIND")
    member = BindMember(
        account_id=account.id,
        member_ref="party-person:42",
        evidence_ref="membership:42",
    )
    customer = BindCustomerAccount(
        account_id=account.id,
        customer_account_ref="subscriber:99",
        evidence_ref="assignment:99",
    )

    assert (
        bind_member(db, scope=scope, command=member, recorded_at=NOW).id
        == bind_member(db, scope=scope, command=member, recorded_at=NOW).id
    )
    assert (
        bind_customer_account(db, scope=scope, command=customer, recorded_at=NOW).id
        == bind_customer_account(db, scope=scope, command=customer, recorded_at=NOW).id
    )
    assert not hasattr(account, "commission_rate")
    assert not hasattr(account, "payout_account")
    assert not hasattr(account, "customer_status")


def test_retired_is_terminal_and_transition_emits_provider_neutral_fact(
    db: Session,
) -> None:
    scope = TenantScope(TENANT_A)
    account = _account(db, scope=scope, code="LIFECYCLE")
    transition_account(
        db,
        scope=scope,
        command=ChangeStatus(
            account_id=account.id,
            target_status="suspended",
            evidence_ref="case:suspend",
        ),
        recorded_at=NOW,
    )
    transition_account(
        db,
        scope=scope,
        command=ChangeStatus(
            account_id=account.id,
            target_status="retired",
            evidence_ref="case:retire",
        ),
        recorded_at=NOW,
    )
    with pytest.raises(InvalidTransition, match="terminal"):
        transition_account(
            db,
            scope=scope,
            command=ChangeStatus(
                account_id=account.id,
                target_status="active",
                evidence_ref="case:restore",
            ),
            recorded_at=NOW,
        )

    events = db.scalars(select(OutboxEvent).order_by(OutboxEvent.created_at)).all()
    assert [event.event_type for event in events] == [
        "reseller.account.status-changed.v1",
        "reseller.account.status-changed.v1",
    ]
    assert events[-1].payload["evidence_ref"] == "case:retire"


def test_contract_refuses_ambient_identity_and_unknown_status() -> None:
    with pytest.raises(ContractError, match="party_role_ref"):
        CreateResellerAccount(code="A", name="Alpha", party_role_ref="  ")
    with pytest.raises(ContractError, match="target_status"):
        ChangeStatus(
            account_id=uuid.uuid4(),
            target_status="deleted",
            evidence_ref="case:1",
        )


def test_a_resellers_person_reaches_only_that_resellers_customers(
    db: Session,
) -> None:
    scope = TenantScope(TENANT_A)
    own = _account(db, scope=scope, code="OWN")
    other = _account(db, scope=scope, code="OTHER")
    for account in (own, other):
        service.give_everything(
            db,
            scope=scope,
            account_id=account.id,
            evidence_ref="may-do:1",
            recorded_at=NOW,
        )
    bind_member(
        db,
        scope=scope,
        command=BindMember(own.id, "party-person:1", "membership:1"),
        recorded_at=NOW,
    )
    for account, ref in ((own, "customer:mine"), (other, "customer:theirs")):
        bind_customer_account(
            db,
            scope=scope,
            command=BindCustomerAccount(account.id, ref, f"assignment:{ref}"),
            recorded_at=NOW,
        )
    mine = customers_of_member(db, scope=scope, member_ref="party-person:1")
    assert mine == {"customer:mine"}
    assert not customers_of_member(db, scope=scope, member_ref="party-person:2")
    with pytest.raises(NotFound):
        require_own_customer(
            db,
            scope=scope,
            member_ref="party-person:1",
            customer_account_ref="customer:theirs",
        )
    transition_account(
        db,
        scope=scope,
        command=ChangeStatus(own.id, "suspended", "case:suspend"),
        recorded_at=NOW,
    )
    assert not customers_of_member(db, scope=scope, member_ref="party-person:1")


def test_a_reseller_with_no_may_do_list_sees_no_customer(db: Session) -> None:
    scope = TenantScope(TENANT_A)
    account = _account(db, scope=scope, code="UNSAID")
    bind_member(
        db,
        scope=scope,
        command=BindMember(account.id, "party-person:9", "membership:9"),
        recorded_at=NOW,
    )
    bind_customer_account(
        db,
        scope=scope,
        command=BindCustomerAccount(account.id, "customer:9", "assignment:9"),
        recorded_at=NOW,
    )
    assert not customers_of_member(db, scope=scope, member_ref="party-person:9")
    service.give_everything(
        db,
        scope=scope,
        account_id=account.id,
        evidence_ref="may-do:9",
        recorded_at=NOW,
    )
    assert customers_of_member(db, scope=scope, member_ref="party-person:9")


def test_an_ended_binding_reaches_nothing_and_cannot_be_ended_twice(
    db: Session,
) -> None:
    scope = TenantScope(TENANT_A)
    account = create_account(
        db,
        scope=scope,
        command=CreateResellerAccount("ENDS", "Ends", "party-role:ends"),
        recorded_at=NOW,
    )
    bind_member(
        db,
        scope=scope,
        command=BindMember(account.id, "person:leaving", "evidence:1"),
        recorded_at=NOW,
    )
    bind_customer_account(
        db,
        scope=scope,
        command=BindCustomerAccount(account.id, "customer:1", "evidence:2"),
        recorded_at=NOW,
    )
    end_member_binding(
        db,
        scope=scope,
        member_ref="person:leaving",
        evidence_ref="evidence:3",
        ended_at=NOW,
    )
    assert customers_of_member(db, scope=scope, member_ref="person:leaving") == set()
    with pytest.raises(NotFound):
        end_member_binding(
            db,
            scope=scope,
            member_ref="person:leaving",
            evidence_ref="evidence:4",
            ended_at=NOW,
        )


def test_a_reseller_persons_accounts_are_their_reseller_and_its_customers(
    db: Session,
) -> None:
    assert db.execute(service.accounts_of_person(uuid.uuid4())).all() == []


def test_a_removed_member_reaches_nothing_on_the_next_read(db: Session) -> None:
    """The portal asks for the accounts on every request, so an open session
    loses them with the binding."""
    scope = TenantScope(TENANT_A)
    person = uuid.uuid4()
    account = create_account(
        db,
        scope=scope,
        command=CreateResellerAccount("NEXT", "Next", "party-role:next"),
        recorded_at=NOW,
    )
    bind_member(
        db,
        scope=scope,
        command=BindMember(account.id, str(person), "evidence:1"),
        recorded_at=NOW,
    )
    assert db.execute(service.accounts_of_person(person)).all()
    end_member_binding(
        db,
        scope=scope,
        member_ref=str(person),
        evidence_ref="evidence:2",
        ended_at=NOW,
    )
    assert not db.execute(service.accounts_of_person(person)).all()


def test_a_portal_request_never_names_its_reseller_status_or_coverage() -> None:
    from dotmac_reseller_management.definitions import REQUEST

    (said,) = REQUEST.model.__kind__.shown
    assert REQUEST.sent_by is not None and said.account == "account_id"
    assert not set(said.creates) & {"account_id", "status", "coverage", "staff_note"}


def test_a_reseller_names_only_their_own_customer(db: Session) -> None:
    with pytest.raises(NotFound):
        service.own_customer_by_number(
            db,
            scope=TenantScope(TENANT_A),
            account_id=uuid.uuid4(),
            number="C-0001",
        )


def test_a_closed_customer_is_left_out_of_every_reseller_road() -> None:
    said = str(service.accounts_of_person(uuid.uuid4()))
    assert "status" in said.split("UNION", 1)[1]


def test_nothing_leads_out_of_an_ended_request() -> None:
    from dotmac_reseller_management.definitions import REQUEST
    from dotmac_reseller_management.models import RequestStatus

    for step in REQUEST.model.__kind__.lifecycle.actions:
        assert RequestStatus.ENDED not in step.from_states
    assert not hasattr(service, "requests_of_member")


def test_moving_a_customer_away_ends_what_was_still_open(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D-1931, D-1944: the press that ends the link, with the status guard of the
    loaded definitions. SQLite builds the table from the model: the database's
    own check is proved in `tests/test_reseller_move_pg.py`."""
    from dotmac_reseller_management.definitions import CUSTOMER_LINK

    # the company's day is read from settings, which this fixture has not
    monkeypatch.setattr(service, "company_day", lambda *_: NOW.date())
    scope = TenantScope(TENANT_A)
    account = _account(db, scope=scope, code="MOVE")
    link = bind_customer_account(
        db,
        scope=scope,
        command=BindCustomerAccount(account.id, "customer:moved", "assignment:1"),
        recorded_at=NOW,
    )
    held = {
        status: ResellerRequest(
            tenant_id=TENANT_A,
            number=f"RR-{status}",
            account_id=account.id,
            sent_by_ref="party-person:1",
            customer_account_ref="customer:moved",
        )
        for status in ("new", "reviewing", "scheduled", "completed", "rejected")
    }
    db.add_all(held.values())
    db.flush()
    for status, row in held.items():  # where each stood before the move
        write_past_the_orm(
            db,
            update(ResellerRequest)
            .where(ResellerRequest.id == row.id)
            .values(status=status),
        )
        db.expire(row)
    CUSTOMER_LINK.kind.declared.spec.action("end").command(
        ListContext(db, TENANT_A, None, "staff-1", NOW, audience="staff"),
        str(link.id),
        {"why": "moved"},
        "",
    )
    db.expire_all()
    assert {was: row.status for was, row in held.items()} == {
        "new": "ended",
        "reviewing": "ended",
        "scheduled": "ended",
        "completed": "completed",
        "rejected": "rejected",
    }
    assert held["new"].ended_on == NOW.date()
    assert held["new"].ended_why == service.ENDED_MOVED


def test_the_move_of_a_request_is_offered_to_nobody() -> None:
    from dotmac_reseller_management.definitions import REQUEST

    (step,) = (a for a in REQUEST.model.__kind__.lifecycle.actions if a.to == "ended")
    assert step.job_only and step.follows == ("link_ended",)
