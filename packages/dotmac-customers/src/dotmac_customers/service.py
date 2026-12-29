"""Tenant customer-account decisions; callers own the transaction."""

from __future__ import annotations

import json
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any, NamedTuple, cast
from uuid import UUID

from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_record import acting
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_day
from dotmac_kernel.history_rights import HistoryReader, may_read
from dotmac_ui.lists import ListQuery
from sqlalchemy import (
    ColumnElement,
    ScalarSelect,
    Select,
    and_,
    func,
    or_,
    select,
    text,
)
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_customers.contracts import (
    ACCOUNT_NUMBER_KEY,
    PARTY_SYSTEM,
    AccountNumberTaken,
    AccountStatus,
    Conflict,
    ContactPort,
    CreateCustomerAccount,
    CustomerRow,
    FieldTooLong,
    HolderIsolationRequired,
    InvalidQuery,
    LinkPartyReference,
    NotFound,
    OpenCompanyAccount,
    OpenPersonAccount,
    PartyHolderAmbiguous,
    PartyReferenceRole,
    ScopeUnavailable,
    SetCustomerProfile,
)
from dotmac_customers.models import (
    CUSTOMER_STEPS,
    CustomerAccount,
    CustomerContact,
    CustomerPartyReference,
    CustomerProfile,
)

#: From the definition's steps; CLOSED is left only by ``reopen_account``.
_TRANSITIONS = {
    status: frozenset(
        AccountStatus(step.to)
        for step in CUSTOMER_STEPS
        if status.value in step.from_states and status is not AccountStatus.CLOSED
    )
    for status in AccountStatus
}


#: The step of each move: from a running account, and from a closed one.
_MOVES = {
    "active": "set_active",
    "suspended": "set_suspended",
    "blocked": "set_blocked",
    "disabled": "set_disabled",
    "closed": "set_closed",
}
_REOPENS = {"active": "set_reopened", "new": "set_returned"}


def move_account(db: Session, account: CustomerAccount, target: AccountStatus) -> None:
    """Writes the status by the declared step for where it is and where it goes.
    Every caller has already judged the move."""
    # imported here: the manifest stands on the services
    from dotmac_customers.manifest import module

    step = (
        _REOPENS.get(target.value)
        if account.status == AccountStatus.CLOSED
        else _MOVES.get(target.value)
    )
    with acting(db, module, CustomerAccount, step, cause="account_step"):
        account.status = target


def _tenant(scope: TenantScope) -> UUID:
    if not isinstance(scope, TenantScope):
        raise TypeError("dotmac-customers requires an explicit TenantScope")
    return scope.tenant_id


def account_number_of(db: Session, tenant_id: UUID, customer_id: UUID) -> str:
    """The customer's number, "" where there is none."""
    return str(
        db.scalar(
            select(CustomerAccount.account_number).where(
                CustomerAccount.tenant_id == tenant_id,
                CustomerAccount.id == customer_id,
            )
        )
        or ""
    )


def account_id_by_number(db: Session, tenant_id: UUID, number: str) -> UUID | None:
    """The customer with this number, None where there is none."""
    return db.scalar(
        select(CustomerAccount.id).where(
            CustomerAccount.tenant_id == tenant_id,
            CustomerAccount.account_number == number,
        )
    )


def _required(value: str, field: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{field} must not be empty")
    return normalized


def party_of(db: Session, tenant_id: UUID, account_id: UUID) -> UUID | None:
    """The person or company of a customer account; none for an unknown one."""
    return db.scalar(
        select(CustomerAccount.party_id).where(
            CustomerAccount.tenant_id == tenant_id,
            CustomerAccount.id == account_id,
        )
    )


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
_HOLDER_CREATE_STATUSES = frozenset({AccountStatus.NEW, AccountStatus.ACTIVE})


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
    status: AccountStatus = AccountStatus.NEW,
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
    ``FieldTooLong`` (never truncated); a status other than new or active
    ``ValueError``. An empty ``display_name`` blocks creation only, never reuse.

    Reuse returns new, ACTIVE and SUSPENDED holders as they are (SUSPENDED
    is never reactivated). A CLOSED holder is reopened to this call's ``status``
    (new by default, so intake never activates) through ``reopen_account``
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
        raise ValueError("a new holder account must be new or active")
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
        if system == PARTY_SYSTEM and role == PartyReferenceRole.ACCOUNT_HOLDER:
            account.party_id = UUID(reference)
            db.flush()
    return PartyHolder(account, True)


def _today(db: Session, tenant_id: UUID) -> date:
    """The company's own day, never the UTC date."""
    return company_day(db, tenant_id, datetime.now(UTC))


def dated_status(db: Session, account: CustomerAccount) -> None:
    """Keeps the day of ending with the status: set on closing, empty otherwise."""
    closed = account.status == AccountStatus.CLOSED
    account.closed_on = _today(db, account.tenant_id) if closed else None
    if closed:
        # pays_for uses this module's commands: read here, not at import
        from dotmac_customers import pays_for

        pays_for.end_for_closed(db, account.tenant_id, account.id)
    if not closed:
        account.closed_unused = False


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
        customer_since=_today(db, tenant_id),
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
        select(CustomerProfile)
        .where(
            CustomerProfile.tenant_id == tenant_id,
            CustomerProfile.account_id == command.account_id,
        )
        .execution_options(populate_existing=True)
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
        raise Conflict(f"{detail} customer lifecycle transition", refusal="transition")
    move_account(db, account, target)
    dated_status(db, account)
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
    target: AccountStatus = AccountStatus.NEW,
) -> ReopenResult:
    """CLOSED -> ``target``; the ONLY path out of CLOSED.

    ``target`` is new (the default, so a returning customer is never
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
        raise ValueError("a reopened account must be new or active")
    account = _locked_account(db, scope=scope, account_id=account_id)
    if account.status == target:
        return ReopenResult(account, False)
    if account.status != AccountStatus.CLOSED:
        raise Conflict(
            f"only a closed customer account can be reopened, not {account.status}"
        )
    move_account(db, account, target)
    dated_status(db, account)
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
        raise Conflict(
            "closed customer account cannot be renamed", refusal="closed_rename"
        )
    if account.display_name == name:
        return account
    account.display_name = name
    db.flush()
    return account


# ── Reads for the screens ───────────────────────────────────────────────────

#: At most this many contact matches widen a search; the rest never narrow it.
_CONTACT_MATCH_LIMIT = 200

_SORT_COLUMNS = {
    "name": func.lower(CustomerAccount.display_name),
    "account_number": CustomerAccount.account_number,
    "created_at": CustomerAccount.created_at,
}


def tenant_scope_of(db: Session) -> TenantScope:
    """The tenant the session was opened for (``app.current_tenant``).

    For callers that receive a session and no scope (Quick View, search).
    Refuses rather than guessing: SQLite and an unset setting have none.
    """
    if db.get_bind().dialect.name != "postgresql":
        raise ScopeUnavailable("the session carries no tenant")
    raw = db.execute(
        text("SELECT current_setting('app.current_tenant', true)")
    ).scalar()
    try:
        return TenantScope(UUID(str(raw)))
    except (TypeError, ValueError) as exc:
        raise ScopeUnavailable("the session carries no tenant") from exc


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _like(value: str) -> str:
    return f"%{_escape(value)}%"


def _holder_party() -> ScalarSelect[str | None]:
    link = CustomerPartyReference
    return (
        select(func.min(link.party_reference))
        .where(
            link.tenant_id == CustomerAccount.tenant_id,
            link.account_id == CustomerAccount.id,
            link.party_system == PARTY_SYSTEM,
            link.role == PartyReferenceRole.ACCOUNT_HOLDER,
        )
        .correlate(CustomerAccount)
        .scalar_subquery()
    )


def _conditions(
    db: Session,
    tenant_id: UUID,
    scope: TenantScope,
    query: ListQuery,
    contacts: ContactPort | None,
    also: Collection[UUID] = (),
) -> list[ColumnElement[bool]]:
    conditions: list[ColumnElement[bool]] = [CustomerAccount.tenant_id == tenant_id]
    status = query.filter_value("status")
    if status is not None:
        try:
            conditions.append(CustomerAccount.status == AccountStatus(status))
        except ValueError as exc:
            raise InvalidQuery(f"unknown status {status!r}") from exc
    segment = query.filter_value("segment")
    if segment is not None:
        conditions.append(
            CustomerAccount.id.in_(
                select(CustomerProfile.account_id).where(
                    CustomerProfile.tenant_id == tenant_id,
                    CustomerProfile.segment == segment.strip().upper(),
                )
            )
        )
    for name, column in (
        ("customer_since", CustomerAccount.customer_since),
        ("closed_on", CustomerAccount.closed_on),
    ):
        said = query.filter_value(name)
        if said is not None:
            conditions.extend(_on_days(column, said))
    if query.search:
        term = query.search
        party_ids: list[str] = []
        if contacts is not None:
            party_ids = [
                str(p)
                for p in contacts.find_party_ids(db, scope, term, _CONTACT_MATCH_LIMIT)
            ]
        if party_ids and whole_address(contacts, term):
            # found by the index: names are not read through for a number
            any_of: list[ColumnElement[bool]] = [CustomerAccount.account_number == term]
        else:
            any_of = [
                CustomerAccount.account_number.ilike(_like(term), escape="\\"),
                CustomerAccount.display_name.ilike(_like(term), escape="\\"),
            ]
        if party_ids:
            any_of.append(reached_accounts(tenant_id, party_ids))
        if also:
            any_of.append(CustomerAccount.id.in_(also))
        conditions.append(or_(*any_of))
    return conditions


def whole_address(contacts: object, term: str) -> bool:
    """Whether the contact reader takes the words for a whole number or
    address; a reader that does not say leaves names searched as well."""
    asked = getattr(contacts, "is_address", None)
    return bool(asked is not None and asked(term))


def reached_accounts(tenant_id: UUID, party_ids: Sequence[str]) -> ColumnElement[bool]:
    """The accounts these people or companies hold, or are an active contact of."""
    link = CustomerPartyReference
    held = CustomerAccount.id.in_(
        select(link.account_id).where(
            link.tenant_id == tenant_id,
            link.party_system == PARTY_SYSTEM,
            link.role == PartyReferenceRole.ACCOUNT_HOLDER,
            link.party_reference.in_(party_ids),
        )
    )
    people: list[UUID] = []
    for one in party_ids:
        try:
            people.append(UUID(one))
        except ValueError:
            continue
    if not people:
        return held
    return or_(
        held,
        CustomerAccount.id.in_(
            select(CustomerContact.account_id).where(
                CustomerContact.tenant_id == tenant_id,
                CustomerContact.party_id.in_(people),
                CustomerContact.active.is_(True),
            )
        ),
    )


def _on_days(column: Any, said: str) -> list[ColumnElement[bool]]:
    """``2026-01-01..2026-01-31``, either end open, or one day."""
    low, ranged, high = said.partition("..")
    try:
        first = date.fromisoformat(low) if low else None
        last = date.fromisoformat(high) if high else None
    except ValueError as exc:
        raise InvalidQuery(f"not a date range: {said!r}") from exc
    if not ranged:
        last = first
    found: list[ColumnElement[bool]] = []
    if first is not None:
        found.append(column >= first)
    if last is not None:
        found.append(column <= last)
    return found


def _row(
    account: CustomerAccount, segment: str | None, party: str | None
) -> CustomerRow:
    return CustomerRow(
        id=account.id,
        account_number=account.account_number,
        display_name=account.display_name,
        status=account.status,
        segment=segment,
        created_at=account.created_at,
        party_id=party,
        customer_since=account.customer_since,
        closed_on=account.closed_on,
    )


_RowSelect = Select[tuple[CustomerAccount, str | None, str | None]]


def _select_rows(tenant_id: UUID) -> _RowSelect:
    return (
        select(CustomerAccount, CustomerProfile.segment, _holder_party())
        .outerjoin(
            CustomerProfile,
            and_(
                CustomerProfile.tenant_id == CustomerAccount.tenant_id,
                CustomerProfile.account_id == CustomerAccount.id,
            ),
        )
        .where(CustomerAccount.tenant_id == tenant_id)
    )


def list_customers(
    db: Session,
    *,
    scope: TenantScope,
    query: ListQuery,
    contacts: ContactPort | None = None,
    also: Collection[UUID] = (),
) -> tuple[CustomerRow, ...]:
    """One page of the tenant's customers, ordered by the sort key then id."""
    tenant_id = _tenant(scope)
    if query.sort_by not in _SORT_COLUMNS:
        raise InvalidQuery(f"cannot sort by {query.sort_by!r}")
    key = _SORT_COLUMNS[query.sort_by]
    ordering = key.desc() if query.sort_dir == "desc" else key.asc()
    id_order = (
        CustomerAccount.id.desc()
        if query.sort_dir == "desc"
        else CustomerAccount.id.asc()
    )
    statement = (
        _select_rows(tenant_id)
        .where(*_conditions(db, tenant_id, scope, query, contacts, also))
        .order_by(ordering, id_order)
        .limit(query.per_page)
        .offset(query.offset)
    )
    return tuple(_row(a, seg, party) for a, seg, party in db.execute(statement).all())


def list_customer_rows(
    db: Session,
    *,
    scope: TenantScope,
    query: ListQuery,
    limit: int,
    contacts: ContactPort | None = None,
    also: Collection[UUID] = (),
) -> tuple[CustomerRow, ...]:
    """Every customer the filters select, in the sort, ignoring the page, at most
    ``limit`` (for export and "select all matching"; one condition list with
    ``list_customers`` and ``count_customers``)."""
    tenant_id = _tenant(scope)
    if query.sort_by not in _SORT_COLUMNS:
        raise InvalidQuery(f"cannot sort by {query.sort_by!r}")
    key = _SORT_COLUMNS[query.sort_by]
    ordering = key.desc() if query.sort_dir == "desc" else key.asc()
    id_order = (
        CustomerAccount.id.desc()
        if query.sort_dir == "desc"
        else CustomerAccount.id.asc()
    )
    statement = (
        _select_rows(tenant_id)
        .where(*_conditions(db, tenant_id, scope, query, contacts, also))
        .order_by(ordering, id_order)
        .limit(limit)
    )
    return tuple(_row(a, seg, party) for a, seg, party in db.execute(statement).all())


def list_customer_ids(
    db: Session,
    *,
    scope: TenantScope,
    query: ListQuery,
    limit: int,
    contacts: ContactPort | None = None,
    also: Collection[UUID] = (),
) -> tuple[str, ...]:
    """The ids of the matching customers in id order, at most ``limit``."""
    tenant_id = _tenant(scope)
    statement = (
        select(CustomerAccount.id)
        .where(*_conditions(db, tenant_id, scope, query, contacts, also))
        .order_by(CustomerAccount.id)
        .limit(limit)
    )
    return tuple(str(i) for i in db.scalars(statement).all())


def count_customers(
    db: Session,
    *,
    scope: TenantScope,
    query: ListQuery,
    contacts: ContactPort | None = None,
    also: Collection[UUID] = (),
) -> int:
    """How many customers the same filters select, whatever the page."""
    tenant_id = _tenant(scope)
    statement = select(func.count(CustomerAccount.id)).where(
        *_conditions(db, tenant_id, scope, query, contacts, also)
    )
    return int(db.scalar(statement) or 0)


def customers_by_id(
    db: Session, *, scope: TenantScope, ids: Sequence[UUID]
) -> dict[UUID, CustomerRow]:
    """The tenant's customers among ``ids``; another tenant's id is simply absent."""
    tenant_id = _tenant(scope)
    wanted = list(dict.fromkeys(ids))
    if not wanted:
        return {}
    statement = _select_rows(tenant_id).where(CustomerAccount.id.in_(wanted))
    return {a.id: _row(a, seg, party) for a, seg, party in db.execute(statement).all()}


def list_segments(db: Session, *, scope: TenantScope) -> tuple[str, ...]:
    """The segments in use in the tenant, for the filter."""
    tenant_id = _tenant(scope)
    rows = db.scalars(
        select(CustomerProfile.segment)
        .where(
            CustomerProfile.tenant_id == tenant_id,
            CustomerProfile.segment.is_not(None),
        )
        .distinct()
        .order_by(CustomerProfile.segment)
    ).all()
    return tuple(r for r in rows if r)


def get_profile(
    db: Session, *, scope: TenantScope, account_id: UUID, refresh: bool = False
) -> CustomerProfile | None:
    """The account's profile. ``refresh`` re-reads the row into an object the
    session already holds (``populate_existing``): a command that compares or
    audits a value after taking the lock must not see a copy loaded earlier."""
    statement = select(CustomerProfile).where(
        CustomerProfile.tenant_id == _tenant(scope),
        CustomerProfile.account_id == account_id,
    )
    if refresh:
        statement = statement.execution_options(populate_existing=True)
    return db.scalar(statement)


@dataclass(frozen=True, slots=True)
class HistoryItem:
    """One recorded change of a customer, read back from the audit trail."""

    id: str
    when: datetime
    who: str
    action: str
    details: Mapping[str, object]


def customer_history(
    db: Session,
    *,
    scope: TenantScope,
    account_id: UUID,
    actions: Sequence[str],
    limit: int,
    offset: int = 0,
    reader: HistoryReader,
) -> tuple[HistoryItem, ...]:
    """The changes written for one customer, newest first. Only this tenant's
    events, only the named ``actions`` (the module's own), never another
    customer's, and nothing for a ``reader`` who can't read this one."""
    tenant_id = _tenant(scope)
    if not may_read(reader, "customer_account", str(account_id)):
        return ()
    moment = func.coalesce(AuditEvent.occurred_at, AuditEvent.created_at)
    rows = db.scalars(
        select(AuditEvent)
        .where(
            AuditEvent.tenant_id == tenant_id,
            AuditEvent.entity_type == "customer_account",
            AuditEvent.entity_id == str(account_id),
            AuditEvent.action.in_(list(actions)),
        )
        .order_by(moment.desc(), AuditEvent.id.desc())
        .limit(max(1, limit))
        .offset(max(0, offset))
    ).all()
    # Who did it: the label written with the event, else the person's name.
    missing = {r.actor_party_id for r in rows if not r.actor_label and r.actor_party_id}
    names: dict[object, str] = {}
    if missing:
        from dotmac_kernel.models import Party

        names = dict(  # type: ignore[arg-type]
            db.execute(
                select(Party.id, Party.display_name).where(
                    Party.tenant_id == tenant_id, Party.id.in_(missing)
                )
            ).all()
        )
    items: list[HistoryItem] = []
    for r in rows:
        when = r.occurred_at or r.created_at
        if when is not None:
            items.append(
                HistoryItem(
                    id=str(r.id),
                    when=when,
                    who=r.actor_label or names.get(r.actor_party_id, ""),
                    action=r.action,
                    details=dict(r.details or {}),
                )
            )
    return tuple(items)


def profile_notes(
    db: Session, *, scope: TenantScope, ids: Sequence[UUID]
) -> dict[str, str]:
    """The notes of the tenant's accounts among ``ids`` (those with some), one
    query. Part of a customer's version; never shown in a list."""
    wanted = list(dict.fromkeys(ids))
    if not wanted:
        return {}
    found = db.execute(
        select(CustomerProfile.account_id, CustomerProfile.notes).where(
            CustomerProfile.tenant_id == _tenant(scope),
            CustomerProfile.account_id.in_(wanted),
            CustomerProfile.notes.is_not(None),
        )
    ).all()
    return {str(account_id): notes for account_id, notes in found if notes}


def holder_party_id(db: Session, *, scope: TenantScope, account_id: UUID) -> str | None:
    return db.scalar(
        select(_holder_party()).where(
            CustomerAccount.tenant_id == _tenant(scope),
            CustomerAccount.id == account_id,
        )
    )


def open_person_account(
    db: Session,
    *,
    scope: TenantScope,
    command: OpenPersonAccount | OpenCompanyAccount,
    next_number: Callable[[str], str],
    actor: UUID,
    can: Callable[[str], bool],
) -> PartyHolder:
    """The person or company by Party's one road, then the account, in one
    savepoint. ``PossibleDouble`` leaves nothing behind.

    ``next_number`` is called with the numbering key only after the party
    exists, so nothing is allocated for a refused request. The caller records
    the audit event in the same transaction.
    """
    from dotmac_kernel.transactions import conflict_savepoint
    from dotmac_party import NewCompany, NewPerson, Reach, make_company, make_person

    segment = command.segment.strip().upper() if command.segment else None
    if segment is not None:
        _bounded(segment, "segment", 40)
    reach = tuple(
        Reach(channel, value)
        for channel, value in (("phone", command.phone), ("email", command.email))
        if value.strip()
    )
    with conflict_savepoint(db):
        if isinstance(command, OpenCompanyAccount):
            display = _bounded(
                _required(command.name, "name"), "name", MAX_DISPLAY_NAME_LENGTH
            )
            party_id = make_company(
                db,
                scope=scope,
                can=can,
                actor=actor,
                company=NewCompany(
                    display,
                    command.registered_name,
                    reach=reach,
                    confirmed_new=command.confirmed_new,
                ),
            )
        else:
            first = _bounded(
                _required(command.first_name, "first name"), "first name", 100
            )
            last = _bounded(_required(command.last_name, "last name"), "last name", 100)
            person = NewPerson(
                first, last, reach=reach, confirmed_new=command.confirmed_new
            )
            display = _bounded(person.shown, "display name", MAX_DISPLAY_NAME_LENGTH)
            party_id = make_person(db, scope=scope, can=can, actor=actor, person=person)
        holder = ensure_party_account_holder(
            db,
            scope=scope,
            party_system=PARTY_SYSTEM,
            party_reference=str(party_id),
            role=PartyReferenceRole.ACCOUNT_HOLDER,
            display_name=display,
            account_number=lambda: next_number(ACCOUNT_NUMBER_KEY),
            status=AccountStatus.NEW,
        )
        if command.category is not None:
            holder.account.category = command.category
            db.flush()
        if segment or command.notes:
            set_profile(
                db,
                scope=scope,
                command=SetCustomerProfile(holder.account.id, segment, command.notes),
            )
    return holder


__all__ = [
    "MAX_DISPLAY_NAME_LENGTH",
    "PartyHolder",
    "ReopenResult",
    "count_customers",
    "create_account",
    "customers_by_id",
    "ensure_party_account_holder",
    "get_account",
    "get_account_by_party_reference",
    "get_profile",
    "holder_party_id",
    "link_party_reference",
    "list_customers",
    "list_segments",
    "open_person_account",
    "party_of",
    "rename_account",
    "reopen_account",
    "set_profile",
    "tenant_scope_of",
    "transition_account",
]
