"""Tenant customer-account decisions; callers own the transaction."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import NamedTuple, cast
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_customers.contracts import (
    AccountNumberTaken,
    AccountStatus,
    Conflict,
    CreateCustomerAccount,
    FieldTooLong,
    HolderIsolationRequired,
    LinkPartyReference,
    NotFound,
    PartyHolderAmbiguous,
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
    return _party_account(
        db,
        tenant_id=tenant_id,
        party_system=_required(party_system, "party system").lower(),
        party_reference=_required(party_reference, "party reference"),
        role=role,
        required=required,
        populate_existing=False,
    )


def _party_account(
    db: Session,
    *,
    tenant_id: UUID,
    party_system: str,
    party_reference: str,
    role: PartyReferenceRole,
    required: bool,
    populate_existing: bool,
) -> CustomerAccount | None:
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
            link.party_system == party_system,
            link.party_reference == party_reference,
            link.role == role,
        )
        .limit(2)
    )
    if populate_existing:
        statement = statement.execution_options(populate_existing=True)
    accounts = db.scalars(statement).all()
    if len(accounts) > 1:
        raise PartyHolderAmbiguous("party reference matches multiple customer accounts")
    if not accounts and required:
        raise NotFound("party reference was not found in the tenant")
    return accounts[0] if accounts else None


#: Namespace of the transaction-scoped advisory lock that serialises first
#: creation of a party's holder account. Never shared with another module.
_HOLDER_LOCK_NAMESPACE = "dotmac_customers.party_holder.v1"

#: Column widths (models.py); values over these are refused, never truncated.
_MAX_PARTY_SYSTEM_LENGTH = 80
_MAX_PARTY_REFERENCE_LENGTH = 160
_MAX_ACCOUNT_NUMBER_LENGTH = 40
_HOLDER_CREATE_STATUSES = frozenset({AccountStatus.PROSPECT, AccountStatus.ACTIVE})


class PartyHolder(NamedTuple):
    """The holder account, whether this call created it or reopened it."""

    account: CustomerAccount
    created: bool
    reopened: bool = False


def _bounded(value: str, field: str, limit: int) -> str:
    if len(value) > limit:
        raise FieldTooLong(f"{field} must be at most {limit} characters")
    return value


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
        raise HolderIsolationRequired(
            "party holder creation requires READ WRITE READ COMMITTED"
        )
    key = json.dumps(
        [_HOLDER_LOCK_NAMESPACE, str(tenant_id), party_system, party_reference, role],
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
    account_number: Callable[[], str],
    status: AccountStatus = AccountStatus.PROSPECT,
) -> PartyHolder:
    """Return the single holder of a party and role, creating it once.

    Takes a transaction-scoped advisory lock on (tenant, party, role) before
    the lookup, so concurrent first calls converge on one account: the loser
    waits, re-reads (refreshing loaded rows), and reuses the winner's account.
    Creation of the account and its party link is one savepoint, so a failure
    leaves neither behind; the caller's rollback removes both.

    Returns ``PartyHolder(account, created)``. ``account_number`` is a callable
    invoked only on the create path, while the lock is held, so nothing is
    allocated on reuse and the lock order is holder then counter.

    Refusals: more than one holder raises ``PartyHolderAmbiguous``; a taken
    number ``AccountNumberTaken`` (not retried); a transaction that is not READ
    WRITE READ COMMITTED on PostgreSQL ``HolderIsolationRequired`` (a
    configuration error, not a ``Conflict``); a value over its column width
    ``FieldTooLong`` (never truncated); a status other than PROSPECT or ACTIVE
    ``ValueError``. An empty ``display_name`` blocks creation only, never reuse.

    Reuse returns PROSPECT, ACTIVE and SUSPENDED holders as they are (SUSPENDED
    is never reactivated). A CLOSED holder is reopened to this call's ``status``
    (PROSPECT by default, so intake never activates) through ``reopen_account``
    inside the same lock and savepoint, and the result is
    ``PartyHolder(account, created=False, reopened=True)`` (Michael's decision of
    2026-12-15: a returning customer reuses the old account). If a direct
    ``reopen_account`` commits first, the live account is reused as it is, with
    ``reopened=False``. A reopen restores the old account as it was (id, number,
    contact links, display name; Sub decides whether to rename). Old
    subscriptions and services are not resurrected, and any balance stays with
    Billing. The caller records the audit event.

    Take at most one holder lock per transaction. A ``lock_timeout`` or a
    deadlock abort surfaces as ``OperationalError`` (transient; redeliver).
    The caller owns the transaction.
    """
    from dotmac_kernel.transactions import conflict_savepoint

    tenant_id = _tenant(scope)
    if not isinstance(role, PartyReferenceRole):
        raise TypeError("an explicit party reference role is required")
    if status not in _HOLDER_CREATE_STATUSES:
        raise ValueError("a new holder account must be PROSPECT or ACTIVE")
    system = _bounded(
        _required(party_system, "party system").lower(),
        "party system",
        _MAX_PARTY_SYSTEM_LENGTH,
    )
    reference = _bounded(
        _required(party_reference, "party reference"),
        "party reference",
        _MAX_PARTY_REFERENCE_LENGTH,
    )
    _holder_lock(
        db,
        tenant_id=tenant_id,
        party_system=system,
        party_reference=reference,
        role=role,
    )
    existing = _party_account(
        db,
        tenant_id=tenant_id,
        party_system=system,
        party_reference=reference,
        role=role,
        required=False,
        populate_existing=True,
    )
    if existing is not None:
        if existing.status == AccountStatus.CLOSED:
            with conflict_savepoint(db):
                # The holder lock does not exclude a direct ``reopen_account``.
                # Decide again under the row lock: if one committed first, the
                # account is live again and is reused as it is.
                current = _locked_account(db, scope=scope, account_id=existing.id)
                if current.status != AccountStatus.CLOSED:
                    return PartyHolder(current, False)
                result = reopen_account(
                    db, scope=scope, account_id=existing.id, target=status
                )
            return PartyHolder(result.account, False, result.reopened)
        return PartyHolder(existing, False)
    name = _bounded(
        _required(display_name, "display name"),
        "display name",
        MAX_DISPLAY_NAME_LENGTH,
    )
    with conflict_savepoint(db):
        number = _bounded(
            _required(account_number(), "account number").upper(),
            "account number",
            _MAX_ACCOUNT_NUMBER_LENGTH,
        )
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
    return PartyHolder(account, True)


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
        raise AccountNumberTaken(f"account number {number!r} already exists")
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
        raise AccountNumberTaken(f"account number {number!r} conflicts") from exc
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
    """Move the account along ``_TRANSITIONS``; CLOSED is terminal here.

    The row is locked (``FOR UPDATE``, refreshed) before the check, so a
    concurrent change is judged against the committed status, never overwritten.
    """
    account = _locked_account(db, scope=scope, account_id=account_id)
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


def _locked_account(
    db: Session, *, scope: TenantScope, account_id: UUID
) -> CustomerAccount:
    """The tenant's account, locked ``FOR UPDATE`` and refreshed."""
    account = db.scalar(
        select(CustomerAccount)
        .where(
            CustomerAccount.tenant_id == _tenant(scope),
            CustomerAccount.id == account_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if account is None:
        raise NotFound("customer account was not found in the tenant")
    return account


class ReopenResult(NamedTuple):
    """The account and whether this call changed it (False on a no-op)."""

    account: CustomerAccount
    reopened: bool


def reopen_account(
    db: Session,
    *,
    scope: TenantScope,
    account_id: UUID,
    target: AccountStatus = AccountStatus.PROSPECT,
) -> ReopenResult:
    """CLOSED -> ``target``; the ONLY path out of CLOSED.

    ``target`` is PROSPECT (the default, so a returning customer is never
    activated by intake) or ACTIVE; anything else is a ``ValueError``.
    ``transition_account`` still refuses CLOSED as terminal; its allowed
    transitions are unchanged. Idempotent: an account already at ``target`` is
    returned with ``reopened=False``. Any other non-CLOSED account raises ``Conflict``.
    The row is locked (``FOR UPDATE``, refreshed) so two direct callers cannot
    both report a reopen; exactly one gets ``reopened=True``.

    Tenant-scoped; the id, number, contact links and display name are never
    changed: a reopen restores the old account as it was (Sub decides whether
    to rename). Old subscriptions and services are not resurrected and any
    balance stays with Billing. The caller records the audit event.
    """
    if target not in _HOLDER_CREATE_STATUSES:
        raise ValueError("a reopened account must be PROSPECT or ACTIVE")
    account = _locked_account(db, scope=scope, account_id=account_id)
    if account.status == target:
        return ReopenResult(account, False)
    if account.status != AccountStatus.CLOSED:
        raise Conflict(
            f"only a closed customer account can be reopened, not {account.status}"
        )
    account.status = target
    db.flush()
    return ReopenResult(account, True)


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
    "PartyHolder",
    "ReopenResult",
    "create_account",
    "ensure_party_account_holder",
    "get_account",
    "get_account_by_party_reference",
    "link_party_reference",
    "rename_account",
    "reopen_account",
    "set_profile",
    "transition_account",
]
