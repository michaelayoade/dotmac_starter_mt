"""Tenant customer-account decisions; callers own the transaction."""

from __future__ import annotations

import json
from typing import cast
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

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
    CustomerAccount,
    CustomerPartyReference,
    CustomerProfile,
)

_TRANSITIONS = {
    AccountStatus.PROSPECT: frozenset({AccountStatus.ACTIVE, AccountStatus.CLOSED}),
    AccountStatus.ACTIVE: frozenset({AccountStatus.SUSPENDED, AccountStatus.CLOSED}),
    AccountStatus.SUSPENDED: frozenset({AccountStatus.ACTIVE, AccountStatus.CLOSED}),
    AccountStatus.CLOSED: frozenset(),
}


def _tenant(scope: TenantScope) -> UUID:
    if not isinstance(scope, TenantScope):
        raise TypeError("dotmac-customers requires an explicit TenantScope")
    return scope.tenant_id


def _required(value: str, field: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{field} must not be empty")
    return normalized


def get_account(
    db: Session,
    *,
    scope: TenantScope,
    account_id: UUID | None = None,
    account_number: str | None = None,
    required: bool = True,
) -> CustomerAccount | None:
    if (account_id is None) == (account_number is None):
        raise ValueError("provide exactly one account identifier")
    statement = select(CustomerAccount).where(
        CustomerAccount.tenant_id == _tenant(scope)
    )
    if account_id is not None:
        statement = statement.where(CustomerAccount.id == account_id)
    else:
        statement = statement.where(
            CustomerAccount.account_number
            == _required(account_number or "", "account number").upper()
        )
    account = db.scalar(statement)
    if account is None and required:
        raise NotFound("customer account was not found in the tenant")
    return account


def get_account_by_party_reference(
    db: Session,
    *,
    scope: TenantScope,
    party_system: str,
    party_reference: str,
    role: PartyReferenceRole,
    required: bool = True,
) -> CustomerAccount | None:
    """Resolve an exact link without treating the first match as authoritative.

    A party can hold the same role on multiple accounts. In that case the
    caller must resolve the account explicitly, even for an optional read.
    """
    tenant_id = _tenant(scope)
    if not isinstance(role, PartyReferenceRole):
        raise TypeError("an explicit party reference role is required")
    link = CustomerPartyReference
    statement = (
        select(CustomerAccount)
        .join(
            link,
            (link.account_id == CustomerAccount.id)
            & (link.tenant_id == CustomerAccount.tenant_id),
        )
        .where(
            CustomerAccount.tenant_id == tenant_id,
            link.tenant_id == tenant_id,
            link.party_system == _required(party_system, "party system").lower(),
            link.party_reference == _required(party_reference, "party reference"),
            link.role == role,
        )
        .limit(2)
    )
    accounts = db.scalars(statement).all()
    if len(accounts) > 1:
        raise Conflict("party reference matches multiple customer accounts")
    if not accounts and required:
        raise NotFound("party reference was not found in the tenant")
    return accounts[0] if accounts else None

#: Namespace of the transaction-scoped advisory lock that serialises first
#: creation of a party's holder account. Never shared with another module.
HOLDER_LOCK_NAMESPACE = "dotmac_customers.party_holder.v1"


def _holder_lock(
    db: Session,
    *,
    tenant_id: UUID,
    party_system: str,
    party_reference: str,
    role: PartyReferenceRole,
) -> None:
    """Serialise concurrent first calls for one (tenant, party, role).

    A transaction-scoped PostgreSQL advisory lock, released at the caller's
    commit or rollback, so a waiting call re-reads only after the winner's
    account and link are visible. No row lock is used (``app_user`` cannot lock
    ``public.tenants``). The key is a JSON array, so no field can collide with
    another by containing a separator. SQLite (the non-authoritative unit lane)
    has one writer and takes no lock.
    """
    bind = db.get_bind()
    if bind.dialect.name != "postgresql":
        return
    settings = db.execute(
        text(
            "SELECT current_setting('transaction_isolation'), "
            "current_setting('transaction_read_only')"
        )
    ).one()
    if tuple(settings) != ("read committed", "off"):
        # REPEATABLE READ/SERIALIZABLE would keep its first snapshot after the
        # wait and miss the winner's rows, creating a second holder.
        raise Conflict("party holder creation requires READ WRITE READ COMMITTED")
    key = json.dumps(
        [HOLDER_LOCK_NAMESPACE, str(tenant_id), party_system, party_reference, role],
        separators=(",", ":"),
    )
    db.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": key},
    )


def ensure_party_account_holder(
    db: Session,
    *,
    scope: TenantScope,
    party_system: str,
    party_reference: str,
    role: PartyReferenceRole,
    display_name: str,
    account_number: str,
    status: AccountStatus = AccountStatus.PROSPECT,
) -> CustomerAccount:
    """Return the single account linked to a party and role, creating it once.

    Takes a transaction-scoped advisory lock on (tenant, party, role) before
    the lookup, so concurrent first calls converge on one account: the loser
    waits, re-reads, and reuses the winner's account. Creation of the account
    and its party link is one savepoint, so a failure leaves neither behind;
    the caller's rollback removes both. More than one existing holder raises
    ``Conflict`` as in ``get_account_by_party_reference``. An existing account
    of any status is reused; callers check ``account.status``. An empty
    ``display_name`` blocks creation only (``ValueError``), never reuse.
    ``account_number`` is used only when creating; a number held by another
    account raises ``Conflict`` and is not retried. Caller owns the transaction.
    """
    from dotmac_kernel.transactions import conflict_savepoint

    tenant_id = _tenant(scope)
    if not isinstance(role, PartyReferenceRole):
        raise TypeError("an explicit party reference role is required")
    system = _required(party_system, "party system").lower()
    reference = _required(party_reference, "party reference")
    _holder_lock(
        db,
        tenant_id=tenant_id,
        party_system=system,
        party_reference=reference,
        role=role,
    )
    existing = get_account_by_party_reference(
        db,
        scope=scope,
        party_system=system,
        party_reference=reference,
        role=role,
        required=False,
    )
    if existing is not None:
        return existing
    name = _required(display_name, "display name")
    number = _required(account_number, "account number")
    with conflict_savepoint(db):
        account = create_account(
            db,
            scope=scope,
            command=CreateCustomerAccount(number, name, status),
        )
        link_party_reference(
            db,
            scope=scope,
            command=LinkPartyReference(account.id, system, reference, role),
        )
    return account


def create_account(
    db: Session, *, scope: TenantScope, command: CreateCustomerAccount
) -> CustomerAccount:
    from dotmac_kernel.transactions import conflict_savepoint

    tenant_id = _tenant(scope)
    number = _required(command.account_number, "account number").upper()
    if db.scalar(
        select(CustomerAccount.id).where(
            CustomerAccount.tenant_id == tenant_id,
            CustomerAccount.account_number == number,
        )
    ):
        raise Conflict(f"account number {number!r} already exists")
    account = CustomerAccount(
        tenant_id=tenant_id,
        account_number=number,
        display_name=_required(command.display_name, "display name"),
        status=command.status,
    )
    try:
        with conflict_savepoint(db):
            db.add(account)
            db.flush()
    except IntegrityError as exc:
        raise Conflict(f"account number {number!r} conflicts") from exc
    return account


def set_profile(
    db: Session, *, scope: TenantScope, command: SetCustomerProfile
) -> CustomerProfile:
    tenant_id = _tenant(scope)
    get_account(db, scope=scope, account_id=command.account_id)
    profile = db.scalar(
        select(CustomerProfile).where(
            CustomerProfile.tenant_id == tenant_id,
            CustomerProfile.account_id == command.account_id,
        )
    )
    if profile is None:
        profile = CustomerProfile(tenant_id=tenant_id, account_id=command.account_id)
        db.add(profile)
    profile.segment = command.segment.strip().upper() if command.segment else None
    profile.notes = command.notes.strip() if command.notes else None
    db.flush()
    return profile


def link_party_reference(
    db: Session, *, scope: TenantScope, command: LinkPartyReference
) -> CustomerPartyReference:
    from dotmac_kernel.transactions import conflict_savepoint

    tenant_id = _tenant(scope)
    get_account(db, scope=scope, account_id=command.account_id)
    reference = CustomerPartyReference(
        tenant_id=tenant_id,
        account_id=command.account_id,
        party_system=_required(command.party_system, "party system").lower(),
        party_reference=_required(command.party_reference, "party reference"),
        role=command.role,
    )
    try:
        with conflict_savepoint(db):
            db.add(reference)
            db.flush()
    except IntegrityError as exc:
        raise Conflict("party reference already exists for the account role") from exc
    return reference


def transition_account(
    db: Session, *, scope: TenantScope, account_id: UUID, target: AccountStatus
) -> CustomerAccount:
    account = cast(CustomerAccount, get_account(db, scope=scope, account_id=account_id))
    if target == account.status:
        return account
    if target not in _TRANSITIONS[account.status]:
        detail = (
            "terminal" if account.status == AccountStatus.CLOSED else "inadmissible"
        )
        raise Conflict(f"{detail} customer lifecycle transition")
    account.status = target
    db.flush()
    return account


MAX_DISPLAY_NAME_LENGTH = 200


def rename_account(
    db: Session, *, scope: TenantScope, account_id: UUID, display_name: str
) -> CustomerAccount:
    """Change the display name; the owner stays the only writer.

    Idempotent (the same name is a no-op), tenant-scoped, refused on a CLOSED
    account. The account id and number are never touched; the caller records
    the audit event in its own transaction.
    """

    name = _required(display_name, "display name")
    if len(name) > MAX_DISPLAY_NAME_LENGTH:
        raise ValueError(
            f"display name must be at most {MAX_DISPLAY_NAME_LENGTH} characters"
        )
    account = cast(CustomerAccount, get_account(db, scope=scope, account_id=account_id))
    if account.status == AccountStatus.CLOSED:
        raise Conflict("closed customer account cannot be renamed")
    if account.display_name == name:
        return account
    account.display_name = name
    db.flush()
    return account


__all__ = [
    "MAX_DISPLAY_NAME_LENGTH",
    "HOLDER_LOCK_NAMESPACE",
    "create_account",
    "ensure_party_account_holder",
    "get_account",
    "get_account_by_party_reference",
    "link_party_reference",
    "rename_account",
    "set_profile",
    "transition_account",
]
