"""Behavior canaries ported from Sub's customer-context boundary."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from dotmac_customers.contracts import (
    AccountNumberTaken,
    AccountStatus,
    Conflict,
    CreateCustomerAccount,
    CustomerError,
    FieldTooLong,
    HolderIsolationRequired,
    LinkPartyReference,
    NotFound,
    PartyHolderAmbiguous,
    PartyReferenceRole,
    SetCustomerProfile,
)
from dotmac_customers.models import TENANT_TABLES, CustomerAccount
from dotmac_customers.service import (
    PartyHolder,
    ReopenResult,
    create_account,
    ensure_party_account_holder,
    get_account,
    get_account_by_party_reference,
    link_party_reference,
    rename_account,
    reopen_account,
    set_profile,
    transition_account,
)
from dotmac_kernel.audit_record import StatusByAction
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.models import Tenant
from sqlalchemy import create_engine, text, update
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
    assert account.status == AccountStatus.NEW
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
    status: AccountStatus = AccountStatus.NEW,
    calls: list[str] | None = None,
) -> PartyHolder:
    def allocate() -> str:
        if calls is not None:
            calls.append(number)
        return number

    return ensure_party_account_holder(
        db,
        scope=TenantScope(tenant),
        party_system=" Dotmac-Party ",
        party_reference=party,
        role=role,
        display_name=name,
        account_number=allocate,
        status=status,
    )


def _link_second_holder(db: Session, number: str) -> uuid.UUID:
    scope = TenantScope(TENANT_A)
    account = create_account(
        db, scope=scope, command=CreateCustomerAccount(number, number)
    )
    link_party_reference(
        db,
        scope=scope,
        command=LinkPartyReference(
            account.id, "dotmac-party", "party-9", PartyReferenceRole.ACCOUNT_HOLDER
        ),
    )
    return account.id


def _holder_or_none(db: Session, party: str = "party-9"):
    return get_account_by_party_reference(
        db,
        scope=TenantScope(TENANT_A),
        party_system="dotmac-party",
        party_reference=party,
        role=PartyReferenceRole.ACCOUNT_HOLDER,
        required=False,
    )


def test_ensure_holder_creates_then_reuses_without_allocating(db: Session) -> None:
    calls: list[str] = []
    first = _ensure(db, calls=calls)
    assert first.created is True
    assert first.account.display_name == "Ada Ltd"
    assert first.account.account_number == "HOLD-1"
    again = _ensure(db, number="HOLD-2", name="Other Name", calls=calls)
    assert again.created is False
    assert again.account.id == first.account.id
    assert calls == ["HOLD-1"]  # the allocator never ran on reuse
    found = _holder_or_none(db)
    assert found is not None and found.id == first.account.id
    assert (
        get_account(
            db, scope=TenantScope(TENANT_A), account_number="HOLD-2", required=False
        )
        is None
    )


def test_ensure_holder_is_per_tenant_party_and_role(db: Session) -> None:
    base = _ensure(db).account
    assert _ensure(db, TENANT_B, number="HOLD-1").account.id != base.id
    assert _ensure(db, party="party-10", number="HOLD-3").account.id != base.id
    other_role = _ensure(db, number="HOLD-4", role=PartyReferenceRole.SERVICE_USER)
    assert other_role.account.id != base.id


def test_ensure_holder_empty_name_blocks_creation_only(db: Session) -> None:
    calls: list[str] = []
    with pytest.raises(ValueError, match="display name"):
        _ensure(db, name="  ", calls=calls)
    assert calls == []
    assert _holder_or_none(db) is None
    created = _ensure(db).account
    reused = _ensure(db, name="", number="")
    assert reused.account.id == created.id and reused.created is False


def test_ensure_holder_refuses_existing_ambiguity(db: Session) -> None:
    _link_second_holder(db, "AMB-1")
    _link_second_holder(db, "AMB-2")
    with pytest.raises(PartyHolderAmbiguous, match="multiple"):
        _ensure(db, number="AMB-3")
    with pytest.raises(Conflict):
        _ensure(db, number="AMB-3")
    with pytest.raises(PartyHolderAmbiguous):
        get_account_by_party_reference(
            db,
            scope=TenantScope(TENANT_A),
            party_system="dotmac-party",
            party_reference="party-9",
            role=PartyReferenceRole.ACCOUNT_HOLDER,
        )


def test_ensure_holder_taken_number_is_typed_and_leaves_no_orphan(
    db: Session,
) -> None:
    scope = TenantScope(TENANT_A)
    create_account(db, scope=scope, command=CreateCustomerAccount("HOLD-1", "Taken"))
    with pytest.raises(AccountNumberTaken, match="account number"):
        _ensure(db, party="party-new", number="HOLD-1")
    assert _holder_or_none(db, "party-new") is None


def test_ensure_holder_link_failure_leaves_no_account(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dotmac_customers import service

    def boom(*args: object, **kwargs: object) -> None:
        raise Conflict("link refused")

    monkeypatch.setattr(service, "link_party_reference", boom)
    with pytest.raises(Conflict, match="link refused"):
        _ensure(db, number="ORPHAN-1")
    assert (
        get_account(
            db,
            scope=TenantScope(TENANT_A),
            account_number="ORPHAN-1",
            required=False,
        )
        is None
    )


def _closed_account(db: Session, number: str = "CLS-1") -> uuid.UUID:
    scope = TenantScope(TENANT_A)
    account_id = _account(db, number)
    for target in (AccountStatus.ACTIVE, AccountStatus.CLOSED):
        transition_account(db, scope=scope, account_id=account_id, target=target)
    return account_id


def test_ensure_holder_reuses_suspended_and_reopens_closed_to_prospect(
    db: Session,
) -> None:
    calls: list[str] = []
    created = _ensure(db, status=AccountStatus.ACTIVE, calls=calls).account
    scope = TenantScope(TENANT_A)
    transition_account(
        db, scope=scope, account_id=created.id, target=AccountStatus.SUSPENDED
    )
    suspended = _ensure(db, calls=calls)
    assert (suspended.created, suspended.reopened) == (False, False)
    assert suspended.account.status == AccountStatus.SUSPENDED  # never reactivated
    transition_account(
        db, scope=scope, account_id=created.id, target=AccountStatus.CLOSED
    )
    back = _ensure(db, number="HOLD-9", calls=calls)
    assert (back.created, back.reopened) == (False, True)
    assert back.account.id == created.id
    assert back.account.account_number == "HOLD-1"
    assert back.account.display_name == "Ada Ltd"
    assert back.account.status == AccountStatus.NEW  # intake never activates
    assert calls == ["HOLD-1"]  # the allocator never ran for the reopen
    again = _ensure(db, calls=calls)
    assert (again.created, again.reopened) == (False, False)


def test_ensure_holder_reopens_to_the_requested_status(db: Session) -> None:
    created = _ensure(db).account
    scope = TenantScope(TENANT_A)
    for target in (AccountStatus.ACTIVE, AccountStatus.CLOSED):
        transition_account(db, scope=scope, account_id=created.id, target=target)
    back = _ensure(db, status=AccountStatus.ACTIVE)
    assert (back.created, back.reopened) == (False, True)
    assert back.account.status == AccountStatus.ACTIVE


def test_reopen_account_moves_closed_to_prospect_by_default(db: Session) -> None:
    scope = TenantScope(TENANT_A)
    account_id = _closed_account(db)
    result = reopen_account(db, scope=scope, account_id=account_id)
    assert isinstance(result, ReopenResult)
    assert result.reopened is True
    assert result.account.status == AccountStatus.NEW
    assert (result.account.id, result.account.account_number) == (account_id, "CLS-1")
    assert result.account.display_name == "Original"


def test_reopen_account_to_active_and_idempotent_at_target(db: Session) -> None:
    scope = TenantScope(TENANT_A)
    account_id = _closed_account(db, "CLS-5")
    first = reopen_account(
        db, scope=scope, account_id=account_id, target=AccountStatus.ACTIVE
    )
    assert (first.reopened, first.account.status) == (True, AccountStatus.ACTIVE)
    second = reopen_account(
        db, scope=scope, account_id=account_id, target=AccountStatus.ACTIVE
    )
    assert second.reopened is False
    assert second.account is first.account


def test_reopen_account_target_is_limited_to_prospect_or_active(db: Session) -> None:
    account_id = _closed_account(db, "CLS-6")
    for target in (AccountStatus.SUSPENDED, AccountStatus.CLOSED):
        with pytest.raises(ValueError, match="new or active"):
            reopen_account(
                db, scope=TenantScope(TENANT_A), account_id=account_id, target=target
            )


def test_reopen_account_refuses_a_live_account_not_at_the_target(
    db: Session,
) -> None:
    scope = TenantScope(TENANT_A)
    account_id = _account(db, "CLS-2")  # PROSPECT
    with pytest.raises(Conflict, match="only a closed"):
        reopen_account(
            db, scope=scope, account_id=account_id, target=AccountStatus.ACTIVE
        )
    assert reopen_account(db, scope=scope, account_id=account_id).reopened is False
    for target in (AccountStatus.ACTIVE, AccountStatus.SUSPENDED):
        transition_account(db, scope=scope, account_id=account_id, target=target)
    with pytest.raises(Conflict, match="only a closed"):
        reopen_account(db, scope=scope, account_id=account_id)
    assert (
        get_account(db, scope=scope, account_id=account_id)
    ).status == AccountStatus.SUSPENDED


def test_reopen_account_is_tenant_scoped(db: Session) -> None:
    account_id = _closed_account(db, "CLS-3")
    with pytest.raises(NotFound):
        reopen_account(db, scope=TenantScope(TENANT_B), account_id=account_id)
    assert (
        get_account(db, scope=TenantScope(TENANT_A), account_id=account_id)
    ).status == AccountStatus.CLOSED


def test_generic_transition_still_refuses_closed_as_terminal(db: Session) -> None:
    account_id = _closed_account(db, "CLS-4")
    with pytest.raises(Conflict, match="terminal"):
        transition_account(
            db,
            scope=TenantScope(TENANT_A),
            account_id=account_id,
            target=AccountStatus.ACTIVE,
        )


def test_ensure_holder_status_is_limited_to_prospect_or_active(db: Session) -> None:
    for status in (AccountStatus.SUSPENDED, AccountStatus.CLOSED):
        with pytest.raises(ValueError, match="new or active"):
            _ensure(db, status=status)
    assert _ensure(db, status=AccountStatus.ACTIVE).account.status == (
        AccountStatus.ACTIVE
    )


def test_ensure_holder_refuses_over_width_values_without_truncating(
    db: Session,
) -> None:
    calls: list[str] = []
    with pytest.raises(FieldTooLong, match="display name"):
        _ensure(db, name="x" * 201, calls=calls)
    with pytest.raises(FieldTooLong, match="party reference"):
        _ensure(db, party="p" * 161, calls=calls)
    with pytest.raises(FieldTooLong, match="account number"):
        _ensure(db, number="N" * 41)
    with pytest.raises(FieldTooLong, match="party system"):
        ensure_party_account_holder(
            db,
            scope=TenantScope(TENANT_A),
            party_system="s" * 81,
            party_reference="party-9",
            role=PartyReferenceRole.ACCOUNT_HOLDER,
            display_name="Ada",
            account_number=lambda: "N-1",
        )
    assert calls == []
    assert _holder_or_none(db) is None
    assert issubclass(FieldTooLong, ValueError)
    assert _ensure(db, name="x" * 200, party="p" * 160, number="N" * 40).created


def test_ensure_holder_requires_scope_role_and_party(db: Session) -> None:
    with pytest.raises(TypeError):
        ensure_party_account_holder(
            db,
            scope=TENANT_A,  # type: ignore[arg-type]
            party_system="p",
            party_reference="r",
            role=PartyReferenceRole.ACCOUNT_HOLDER,
            display_name="x",
            account_number=lambda: "N",
        )
    with pytest.raises(TypeError):
        _ensure(db, role="ACCOUNT_HOLDER")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="party reference"):
        _ensure(db, party=" ")


def test_holder_refusals_are_typed_and_exported() -> None:
    import dotmac_customers as package

    for name in (
        "PartyHolder",
        "reopen_account",
        "ReopenResult",
        "PartyHolderAmbiguous",
        "AccountNumberTaken",
        "HolderIsolationRequired",
        "FieldTooLong",
    ):
        assert name in package.__all__
    assert issubclass(PartyHolderAmbiguous, Conflict)
    assert issubclass(AccountNumberTaken, Conflict)
    assert issubclass(HolderIsolationRequired, CustomerError)
    assert not issubclass(HolderIsolationRequired, Conflict)


def test_a_bare_write_of_the_status_is_refused(db: Session) -> None:
    account = create_account(
        db,
        scope=TenantScope(TENANT_A),
        command=CreateCustomerAccount("CUST-BARE", "Bare"),
    )
    account.status = AccountStatus.CLOSED
    with pytest.raises(StatusByAction):
        db.flush()


def test_an_account_born_in_a_later_status_is_refused(db: Session) -> None:
    with pytest.raises(StatusByAction):
        create_account(
            db,
            scope=TenantScope(TENANT_A),
            command=CreateCustomerAccount("CUST-LATE", "Late", AccountStatus.CLOSED),
        )


def test_a_statement_that_names_the_status_is_refused(db: Session) -> None:
    create_account(
        db,
        scope=TenantScope(TENANT_A),
        command=CreateCustomerAccount("CUST-SQL", "Sql"),
    )
    with pytest.raises(StatusByAction):
        db.execute(update(CustomerAccount).values(status=AccountStatus.CLOSED))
    with pytest.raises(StatusByAction):
        db.execute(text("UPDATE customer_accounts SET status = 'closed'"))
