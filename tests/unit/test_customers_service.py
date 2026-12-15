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
from dotmac_customers.models import TENANT_TABLES
from dotmac_customers.service import (
    create_account,
    ensure_party_account_holder,
    get_account,
    get_account_by_party_reference,
    link_party_reference,
    rename_account,
    set_profile,
    transition_account,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.models import Tenant
from sqlalchemy import create_engine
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


def test_lookup_matches_only_the_scoped_party_system_reference_and_role(
    db: Session,
) -> None:
    holder = PartyReferenceRole.ACCOUNT_HOLDER
    billing = PartyReferenceRole.BILLING_CONTACT
    a, b = TenantScope(TENANT_A), TenantScope(TENANT_B)

    def linked(scope: TenantScope, number: str, role: PartyReferenceRole) -> uuid.UUID:
        account = create_account(
            db, scope=scope, command=CreateCustomerAccount(number, "Same Name")
        )
        link_party_reference(
            db,
            scope=scope,
            command=LinkPartyReference(account.id, " Party ", "Ref-1", role),
        )
        return account.id

    def lookup(scope: TenantScope, role: PartyReferenceRole) -> uuid.UUID:
        found = get_account_by_party_reference(
            db, scope=scope, party_system="PARTY", party_reference=" Ref-1 ", role=role
        )
        assert found is not None
        return found.id

    first = linked(a, "ONE", holder)
    with pytest.raises(NotFound):
        lookup(b, holder)
    contact = linked(a, "TWO", billing)
    other = linked(b, "ONE", holder)
    assert lookup(a, holder) == lookup(a, holder) == first
    assert lookup(a, billing) == contact
    assert lookup(b, holder) == other
    for system, ref in (("party", "ref-1"), ("external", "Ref-1")):
        assert (
            get_account_by_party_reference(
                db,
                scope=a,
                party_system=system,
                party_reference=ref,
                role=holder,
                required=False,
            )
            is None
        )
    with pytest.raises(ValueError, match="party reference"):
        get_account_by_party_reference(
            db, scope=a, party_system="party", party_reference=" ", role=holder
        )
    linked(a, "THREE", holder)
    with pytest.raises(Conflict, match="multiple"):
        get_account_by_party_reference(
            db,
            scope=a,
            party_system="party",
            party_reference="Ref-1",
            role=holder,
            required=False,
        )
    assert lookup(b, holder) == other
    assert lookup(a, billing) == contact


def _ensure(
    db: Session,
    tenant: uuid.UUID = TENANT_A,
    *,
    party: str = "party-9",
    number: str = "HOLD-1",
    name: str = "Ada Ltd",
    role: PartyReferenceRole = PartyReferenceRole.ACCOUNT_HOLDER,
):
    return ensure_party_account_holder(
        db,
        scope=TenantScope(tenant),
        party_system=" Dotmac-Party ",
        party_reference=party,
        role=role,
        display_name=name,
        account_number=number,
    )


def test_ensure_holder_creates_account_and_link_then_reuses(db: Session) -> None:
    first = _ensure(db)
    assert first.display_name == "Ada Ltd"
    assert first.account_number == "HOLD-1"
    again = _ensure(db, number="HOLD-2", name="Other Name")
    assert again.id == first.id
    found = get_account_by_party_reference(
        db,
        scope=TenantScope(TENANT_A),
        party_system="dotmac-party",
        party_reference="party-9",
        role=PartyReferenceRole.ACCOUNT_HOLDER,
    )
    assert found is not None and found.id == first.id
    assert (
        get_account(
            db, scope=TenantScope(TENANT_A), account_number="HOLD-2", required=False
        )
        is None
    )


def test_ensure_holder_is_per_tenant_party_and_role(db: Session) -> None:
    base = _ensure(db)
    assert _ensure(db, TENANT_B, number="HOLD-1").id != base.id
    assert _ensure(db, party="party-10", number="HOLD-3").id != base.id
    other_role = _ensure(db, number="HOLD-4", role=PartyReferenceRole.SERVICE_USER)
    assert other_role.id != base.id


def test_ensure_holder_empty_name_blocks_creation_only(db: Session) -> None:
    with pytest.raises(ValueError, match="display name"):
        _ensure(db, name="  ")
    assert (
        get_account_by_party_reference(
            db,
            scope=TenantScope(TENANT_A),
            party_system="dotmac-party",
            party_reference="party-9",
            role=PartyReferenceRole.ACCOUNT_HOLDER,
            required=False,
        )
        is None
    )
    created = _ensure(db)
    assert _ensure(db, name="", number="").id == created.id


def test_ensure_holder_refuses_existing_ambiguity(db: Session) -> None:
    scope = TenantScope(TENANT_A)
    for number in ("AMB-1", "AMB-2"):
        account = create_account(
            db, scope=scope, command=CreateCustomerAccount(number, number)
        )
        link_party_reference(
            db,
            scope=scope,
            command=LinkPartyReference(
                account.id,
                "dotmac-party",
                "party-9",
                PartyReferenceRole.ACCOUNT_HOLDER,
            ),
        )
    with pytest.raises(Conflict, match="multiple"):
        _ensure(db, number="AMB-3")


def test_ensure_holder_taken_number_conflicts_and_leaves_no_orphan(
    db: Session,
) -> None:
    scope = TenantScope(TENANT_A)
    create_account(db, scope=scope, command=CreateCustomerAccount("HOLD-1", "Taken"))
    with pytest.raises(Conflict, match="account number"):
        _ensure(db, party="party-new", number="HOLD-1")
    assert (
        get_account_by_party_reference(
            db,
            scope=scope,
            party_system="dotmac-party",
            party_reference="party-new",
            role=PartyReferenceRole.ACCOUNT_HOLDER,
            required=False,
        )
        is None
    )


def test_ensure_holder_requires_scope_role_and_party(db: Session) -> None:
    with pytest.raises(TypeError):
        ensure_party_account_holder(
            db,
            scope=TENANT_A,  # type: ignore[arg-type]
            party_system="p",
            party_reference="r",
            role=PartyReferenceRole.ACCOUNT_HOLDER,
            display_name="x",
            account_number="N",
        )
    with pytest.raises(TypeError):
        _ensure(db, role="ACCOUNT_HOLDER")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="party reference"):
        _ensure(db, party=" ")
