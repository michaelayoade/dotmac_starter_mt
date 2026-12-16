"""Behavior canaries ported from Sub's customer-context boundary."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from dotmac_customers.contracts import (
    AccountStatus,
    Conflict,
    CreateCustomerAccount,
    LinkPartyReference,
    NotFound,
    PartyReferenceRole,
    SetCustomerProfile,
)
from dotmac_customers.models import (
    TENANT_TABLES,
    CustomerAccount,
    CustomerPartyReference,
)
from dotmac_customers.service import (
    create_account,
    get_account,
    link_party_reference,
    rename_account,
    set_profile,
    transition_account,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.models import Tenant
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

TENANT_A = uuid.uuid4()
TENANT_B = uuid.uuid4()


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_customers": None}},
    )
    Tenant.__table__.create(engine)
    from dotmac_customers import models

    for table_name in TENANT_TABLES:
        models.metadata_table(table_name).create(engine)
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


def test_account_number_is_normalized_and_unique_per_tenant(db: Session) -> None:
    command = CreateCustomerAccount(account_number=" cust-001 ", display_name="Ada")
    account = create_account(db, scope=TenantScope(TENANT_A), command=command)
    assert account.account_number == "CUST-001"
    assert account.status == AccountStatus.PROSPECT
    with pytest.raises(Conflict, match="account number"):
        create_account(db, scope=TenantScope(TENANT_A), command=command)
    other = create_account(db, scope=TenantScope(TENANT_B), command=command)
    assert other.account_number == account.account_number


def test_profile_and_party_reference_belong_to_the_same_customer_tenant(
    db: Session,
) -> None:
    account = create_account(
        db,
        scope=TenantScope(TENANT_A),
        command=CreateCustomerAccount("CUST-002", "Lovelace Networks"),
    )
    profile = set_profile(
        db,
        scope=TenantScope(TENANT_A),
        command=SetCustomerProfile(account.id, segment="enterprise", notes="VIP"),
    )
    reference = link_party_reference(
        db,
        scope=TenantScope(TENANT_A),
        command=LinkPartyReference(
            account.id,
            party_system="dotmac-party",
            party_reference="party-42",
            role=PartyReferenceRole.ACCOUNT_HOLDER,
        ),
    )
    assert profile.segment == "ENTERPRISE"
    assert reference.party_system == "dotmac-party"
    with pytest.raises(NotFound):
        get_account(db, scope=TenantScope(TENANT_B), account_id=account.id)


def test_closed_account_cannot_be_reactivated(db: Session) -> None:
    account = create_account(
        db,
        scope=TenantScope(TENANT_A),
        command=CreateCustomerAccount("CUST-003", "Closed Customer"),
    )
    transition_account(
        db,
        scope=TenantScope(TENANT_A),
        account_id=account.id,
        target=AccountStatus.ACTIVE,
    )
    transition_account(
        db,
        scope=TenantScope(TENANT_A),
        account_id=account.id,
        target=AccountStatus.CLOSED,
    )
    with pytest.raises(Conflict, match="terminal"):
        transition_account(
            db,
            scope=TenantScope(TENANT_A),
            account_id=account.id,
            target=AccountStatus.ACTIVE,
        )


def test_mutations_are_flush_only(db: Session) -> None:
    create_account(
        db,
        scope=TenantScope(TENANT_A),
        command=CreateCustomerAccount("CUST-004", "Rollback Customer"),
    )
    db.rollback()
    assert (
        get_account(
            db,
            scope=TenantScope(TENANT_A),
            account_number="CUST-004",
            required=False,
        )
        is None
    )


def _account(db: Session, number: str, name: str = "Original") -> uuid.UUID:
    return create_account(
        db,
        scope=TenantScope(TENANT_A),
        command=CreateCustomerAccount(number, name),
    ).id


def test_rename_changes_only_the_display_name_and_is_idempotent(db: Session) -> None:
    account_id = _account(db, "CUST-010")
    scope = TenantScope(TENANT_A)
    renamed = rename_account(
        db, scope=scope, account_id=account_id, display_name="  Ada Ltd  "
    )
    assert renamed.display_name == "Ada Ltd"
    assert renamed.account_number == "CUST-010"
    assert renamed.id == account_id
    again = rename_account(
        db, scope=scope, account_id=account_id, display_name="Ada Ltd"
    )
    assert again is renamed
    assert again.display_name == "Ada Ltd"


def test_rename_validates_the_name(db: Session) -> None:
    account_id = _account(db, "CUST-011")
    scope = TenantScope(TENANT_A)
    with pytest.raises(ValueError, match="display name"):
        rename_account(db, scope=scope, account_id=account_id, display_name="   ")
    with pytest.raises(ValueError, match="at most 200"):
        rename_account(db, scope=scope, account_id=account_id, display_name="x" * 201)
    ok = rename_account(db, scope=scope, account_id=account_id, display_name="x" * 200)
    assert len(ok.display_name) == 200


def test_rename_is_tenant_scoped(db: Session) -> None:
    account_id = _account(db, "CUST-012")
    with pytest.raises(NotFound):
        rename_account(
            db, scope=TenantScope(TENANT_B), account_id=account_id, display_name="X"
        )
    assert (
        get_account(db, scope=TenantScope(TENANT_A), account_id=account_id)
    ).display_name == "Original"


def test_rename_is_refused_on_a_closed_account_and_allowed_when_suspended(
    db: Session,
) -> None:
    account_id = _account(db, "CUST-013")
    scope = TenantScope(TENANT_A)
    for target in (AccountStatus.ACTIVE, AccountStatus.SUSPENDED):
        transition_account(db, scope=scope, account_id=account_id, target=target)
    assert (
        rename_account(
            db, scope=scope, account_id=account_id, display_name="Suspended Co"
        ).display_name
        == "Suspended Co"
    )
    transition_account(
        db, scope=scope, account_id=account_id, target=AccountStatus.CLOSED
    )
    with pytest.raises(Conflict, match="closed"):
        rename_account(db, scope=scope, account_id=account_id, display_name="Late")


def test_rename_requires_an_explicit_tenant_scope(db: Session) -> None:
    account_id = _account(db, "CUST-014")
    with pytest.raises(TypeError):
        rename_account(
            db,
            scope=TENANT_A,  # type: ignore[arg-type]
            account_id=account_id,
            display_name="X",
        )


def _counts(db: Session, tenant: uuid.UUID) -> tuple[int, int]:
    accounts = db.scalar(
        select(func.count())
        .select_from(CustomerAccount)
        .where(CustomerAccount.tenant_id == tenant)
    )
    references = db.scalar(
        select(func.count())
        .select_from(CustomerPartyReference)
        .where(CustomerPartyReference.tenant_id == tenant)
    )
    return int(accounts or 0), int(references or 0)


def _snapshot(db: Session, tenant: uuid.UUID) -> list[tuple[object, ...]]:
    accounts = [
        (a.id, a.account_number, a.display_name, a.status)
        for a in db.scalars(
            select(CustomerAccount)
            .where(CustomerAccount.tenant_id == tenant)
            .order_by(CustomerAccount.id)
        )
    ]
    references = [
        (r.id, r.account_id, r.party_system, r.party_reference, r.role)
        for r in db.scalars(
            select(CustomerPartyReference)
            .where(CustomerPartyReference.tenant_id == tenant)
            .order_by(CustomerPartyReference.id)
        )
    ]
    return [*accounts, *references]


def _link(
    db: Session, tenant: uuid.UUID, account_id: uuid.UUID, reference: str
) -> CustomerPartyReference:
    return link_party_reference(
        db,
        scope=TenantScope(tenant),
        command=LinkPartyReference(
            account_id,
            party_system="dotmac-party",
            party_reference=reference,
            role=PartyReferenceRole.ACCOUNT_HOLDER,
        ),
    )


def test_repeat_subscriber_reuses_the_tenant_account_and_coexists_across_tenants(
    db: Session,
) -> None:
    scope_a, scope_b = TenantScope(TENANT_A), TenantScope(TENANT_B)
    account_a = create_account(
        db, scope=scope_a, command=CreateCustomerAccount("rep-001", "Subscriber")
    )
    account_b = create_account(
        db, scope=scope_b, command=CreateCustomerAccount(" REP-001 ", "Other Tenant")
    )
    _link(db, TENANT_B, account_b.id, "synthetic-party-b1")
    assert account_a.id != account_b.id
    assert account_a.account_number == account_b.account_number == "REP-001"
    before_b = _snapshot(db, TENANT_B)

    # First service: link the party to the account.
    _link(db, TENANT_A, account_a.id, "synthetic-party-a1")
    assert _counts(db, TENANT_A) == (1, 1)

    # Second service for the same subscriber: the lookup by normalized number
    # reuses the account; creating again is refused, never a second account.
    reused = get_account(db, scope=scope_a, account_number="  rep-001 ")
    assert reused is not None
    assert reused.id == account_a.id
    with pytest.raises(Conflict, match="account number"):
        create_account(
            db, scope=scope_a, command=CreateCustomerAccount("Rep-001", "Subscriber")
        )
    # A second, distinct party reference may be linked to the same account.
    _link(db, TENANT_A, reused.id, "synthetic-party-a2")
    assert _counts(db, TENANT_A) == (1, 2)

    assert _counts(db, TENANT_B) == (1, 1)
    assert _snapshot(db, TENANT_B) == before_b


def test_duplicate_party_link_is_refused_not_idempotent(db: Session) -> None:
    scope_a = TenantScope(TENANT_A)
    account_a = create_account(
        db, scope=scope_a, command=CreateCustomerAccount("REP-002", "Subscriber")
    )
    account_b = create_account(
        db,
        scope=TenantScope(TENANT_B),
        command=CreateCustomerAccount("REP-002", "Other Tenant"),
    )
    _link(db, TENANT_B, account_b.id, "synthetic-party-b2")
    before_b = _snapshot(db, TENANT_B)

    first = _link(db, TENANT_A, account_a.id, "synthetic-party-a3")
    with pytest.raises(Conflict, match="already exists"):
        _link(db, TENANT_A, account_a.id, "synthetic-party-a3")
    # The refusal added nothing and left the first row as it was.
    assert _counts(db, TENANT_A) == (1, 1)
    rows = list(db.scalars(select(CustomerPartyReference.id)))
    assert first.id in rows
    assert _counts(db, TENANT_B) == (1, 1)
    assert _snapshot(db, TENANT_B) == before_b


def test_foreign_account_id_is_refused_and_later_lookup_still_works(
    db: Session,
) -> None:
    scope_a = TenantScope(TENANT_A)
    account_a = create_account(
        db, scope=scope_a, command=CreateCustomerAccount("REP-003", "Subscriber")
    )
    account_b = create_account(
        db,
        scope=TenantScope(TENANT_B),
        command=CreateCustomerAccount("REP-003", "Other Tenant"),
    )
    _link(db, TENANT_B, account_b.id, "synthetic-party-b3")
    before_b = _snapshot(db, TENANT_B)
    before_a = _counts(db, TENANT_A)

    with pytest.raises(NotFound):
        get_account(db, scope=scope_a, account_id=account_b.id)
    with pytest.raises(NotFound):
        _link(db, TENANT_A, account_b.id, "synthetic-party-a4")
    with pytest.raises(NotFound):
        set_profile(
            db, scope=scope_a, command=SetCustomerProfile(account_b.id, segment="x")
        )
    assert _counts(db, TENANT_A) == before_a == (1, 0)
    assert _counts(db, TENANT_B) == (1, 1)
    assert _snapshot(db, TENANT_B) == before_b

    # A valid subsequent lookup and link in tenant A succeed after the refusals.
    found = get_account(db, scope=scope_a, account_id=account_a.id)
    assert found is not None
    assert found.account_number == "REP-003"
    _link(db, TENANT_A, account_a.id, "synthetic-party-a5")
    assert _counts(db, TENANT_A) == (1, 1)
    assert _snapshot(db, TENANT_B) == before_b
