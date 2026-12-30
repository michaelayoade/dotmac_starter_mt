"""The single writer for reseller hierarchy, authority and lifecycle."""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Final, cast
from uuid import UUID, uuid4

import sqlalchemy as sa
from dotmac_customers import accounts_seen
from dotmac_kernel.audit_record import acting
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.messaging import enqueue_event
from dotmac_kernel.record_numbers import give_numbers
from sqlalchemy import ColumnElement, DateTime, func, null, select, union
from sqlalchemy import cast as sql_cast
from sqlalchemy.orm import Session

from dotmac_reseller_management.contracts import (
    BindCustomerAccount,
    BindMember,
    ChangeStatus,
    ContractError,
    CreateResellerAccount,
    PublishAuthority,
    RefusedInput,
    SetParent,
)
from dotmac_reseller_management.models import (
    CoverageAnswer,
    LeadSight,
    RequestKind,
    RequestStatus,
    ResellerAccount,
    ResellerAuthorityRevision,
    ResellerCustomerAccountBinding,
    ResellerLeadSight,
    ResellerMemberBinding,
    ResellerRequest,
)

STATUS_CHANGED_EVENT = "reseller.account.status-changed.v1"


class ResellerManagementError(ValueError):
    """A reseller command cannot be admitted."""


class NotFound(ResellerManagementError):
    """A tenant-local reseller subject does not exist."""


class Conflict(ResellerManagementError):
    """A stable identity or hierarchy invariant would be violated."""


class Refused(ConflictError, Conflict):
    """The state of the resellers doesn't allow it, in words for the person."""


class InvalidTransition(ResellerManagementError):
    """A reseller lifecycle transition is not allowed."""


class RefusedTransition(ConflictError, InvalidTransition):
    """A step the account doesn't take, in words for the person."""


def _aware(name: str, value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ContractError(f"fault: {name} must be timezone-aware")


def _account(db: Session, scope: TenantScope, account_id: UUID) -> ResellerAccount:
    row = db.scalar(
        select(ResellerAccount).where(
            ResellerAccount.tenant_id == scope.tenant_id,
            ResellerAccount.id == account_id,
        )
    )
    if row is None:
        raise NotFound("reseller account was not found in the tenant")
    return row


def _eligible_account(
    db: Session, scope: TenantScope, account_id: UUID
) -> ResellerAccount:
    row = _account(db, scope, account_id)
    if row.status != "active":
        raise RefusedTransition("only an active reseller account accepts bindings")
    return row


def create_account(
    db: Session,
    *,
    scope: TenantScope,
    command: CreateResellerAccount,
    recorded_at: datetime,
    account_id: UUID | None = None,
) -> ResellerAccount:
    _aware("recorded_at", recorded_at)
    existing = db.scalar(
        select(ResellerAccount).where(
            ResellerAccount.tenant_id == scope.tenant_id,
            (ResellerAccount.code == command.code)
            | (ResellerAccount.party_role_ref == command.party_role_ref),
        )
    )
    if existing is not None:
        raise Refused("reseller code or Party-role reference is already bound")
    if command.parent_account_id is not None:
        try:
            parent = _account(db, scope, command.parent_account_id)
        except NotFound as exc:
            raise Refused("parent reseller must exist in the same tenant") from exc
        if parent.status != "active":
            raise Refused("parent reseller must be active")
    row = ResellerAccount(
        id=account_id or uuid4(),
        tenant_id=scope.tenant_id,
        code=command.code,
        name=command.name,
        party_role_ref=command.party_role_ref,
        parent_account_id=command.parent_account_id,
        status="active",
        created_at=recorded_at,
        updated_at=recorded_at,
    )
    db.add(row)
    db.flush()
    return row


def set_parent(
    db: Session,
    *,
    scope: TenantScope,
    command: SetParent,
    recorded_at: datetime,
) -> ResellerAccount:
    _aware("recorded_at", recorded_at)
    account = _account(db, scope, command.account_id)
    if account.status == "retired":
        raise RefusedTransition("a retired reseller has a terminal hierarchy")
    parent_id = command.parent_account_id
    if parent_id is not None:
        try:
            parent = _account(db, scope, parent_id)
        except NotFound as exc:
            raise Refused("parent reseller must exist in the same tenant") from exc
        if parent.status == "retired":
            raise Refused("a retired reseller cannot become a parent")
        cursor: ResellerAccount | None = parent
        visited: set[UUID] = set()
        while cursor is not None:
            if cursor.id == account.id or cursor.id in visited:
                raise Refused("reseller hierarchy would contain a cycle")
            visited.add(cursor.id)
            if cursor.parent_account_id is None:
                cursor = None
            else:
                cursor = _account(db, scope, cursor.parent_account_id)
    account.parent_account_id = parent_id
    account.updated_at = recorded_at
    db.flush()
    return account


def publish_authority(
    db: Session,
    *,
    scope: TenantScope,
    command: PublishAuthority,
    recorded_at: datetime,
) -> ResellerAuthorityRevision:
    _aware("recorded_at", recorded_at)
    account = _eligible_account(db, scope, command.account_id)
    replay = db.scalar(
        select(ResellerAuthorityRevision).where(
            ResellerAuthorityRevision.tenant_id == scope.tenant_id,
            ResellerAuthorityRevision.account_id == account.id,
            ResellerAuthorityRevision.evidence_ref == command.evidence_ref,
        )
    )
    codes = list(command.authority_codes)
    if replay is not None:
        if replay.authority_codes != codes:
            raise Refused("authority evidence was replayed with different codes")
        return replay
    if account.parent_account_id is not None:
        parent = _account(db, scope, account.parent_account_id)
        parent_revision = (
            _authority_revision(db, scope, parent.current_authority_revision_id)
            if parent.current_authority_revision_id is not None
            else None
        )
        allowed = set(parent_revision.authority_codes if parent_revision else ())
        if not set(codes).issubset(allowed):
            raise Refused("child authority must be a subset of parent authority")
    current_number = db.scalar(
        select(func.max(ResellerAuthorityRevision.version_number)).where(
            ResellerAuthorityRevision.tenant_id == scope.tenant_id,
            ResellerAuthorityRevision.account_id == account.id,
        )
    )
    row = ResellerAuthorityRevision(
        tenant_id=scope.tenant_id,
        account_id=account.id,
        version_number=(current_number or 0) + 1,
        authority_codes=codes,
        evidence_ref=command.evidence_ref,
        frozen_at=recorded_at,
    )
    db.add(row)
    db.flush()
    account.current_authority_revision_id = row.id
    account.updated_at = recorded_at
    db.flush()
    allows = db.scalar(
        select(ResellerAccount.id).where(
            ResellerAccount.tenant_id == scope.tenant_id,
            ResellerAccount.id == account.id,
            _SEES_LEADS(),
        )
    )
    sight = db.scalar(
        select(ResellerLeadSight).where(
            ResellerLeadSight.tenant_id == scope.tenant_id,
            ResellerLeadSight.account_id == account.id,
        )
    )
    if sight is None:
        sight = ResellerLeadSight(tenant_id=scope.tenant_id, account_id=account.id)
        db.add(sight)
    sight.sees = LeadSight.YES if allows else LeadSight.NO
    db.flush()
    return row


def _authority_revision(
    db: Session, scope: TenantScope, revision_id: UUID
) -> ResellerAuthorityRevision:
    row = db.scalar(
        select(ResellerAuthorityRevision).where(
            ResellerAuthorityRevision.tenant_id == scope.tenant_id,
            ResellerAuthorityRevision.id == revision_id,
        )
    )
    if row is None:
        raise Conflict("fault: current reseller authority revision is missing")
    return row


def bind_member(
    db: Session,
    *,
    scope: TenantScope,
    command: BindMember,
    recorded_at: datetime,
) -> ResellerMemberBinding:
    _aware("recorded_at", recorded_at)
    account = _eligible_account(db, scope, command.account_id)
    existing = db.scalar(
        select(ResellerMemberBinding).where(
            ResellerMemberBinding.tenant_id == scope.tenant_id,
            ResellerMemberBinding.member_ref == command.member_ref,
            ResellerMemberBinding.ended_at.is_(None),
        )
    )
    if existing is not None:
        if existing.account_id != account.id:
            raise Refused("member reference is already bound to another reseller")
        return existing
    row = ResellerMemberBinding(
        tenant_id=scope.tenant_id,
        account_id=account.id,
        member_ref=command.member_ref,
        evidence_ref=command.evidence_ref,
        bound_at=recorded_at,
    )
    db.add(row)
    db.flush()
    return row


def _uuid(value: str) -> UUID | None:
    try:
        return UUID(value)
    except ValueError:
        return None


def bind_customer_account(
    db: Session,
    *,
    scope: TenantScope,
    command: BindCustomerAccount,
    recorded_at: datetime,
) -> ResellerCustomerAccountBinding:
    _aware("recorded_at", recorded_at)
    account = _eligible_account(db, scope, command.account_id)
    existing = db.scalar(
        select(ResellerCustomerAccountBinding).where(
            ResellerCustomerAccountBinding.tenant_id == scope.tenant_id,
            ResellerCustomerAccountBinding.customer_account_ref
            == command.customer_account_ref,
            ResellerCustomerAccountBinding.ended_at.is_(None),
        )
    )
    if existing is not None:
        if existing.account_id != account.id:
            raise Refused("customer account is already bound to another reseller")
        return existing
    row = ResellerCustomerAccountBinding(
        tenant_id=scope.tenant_id,
        account_id=account.id,
        customer_account_ref=command.customer_account_ref,
        customer_id=_uuid(command.customer_account_ref),
        evidence_ref=command.evidence_ref,
        bound_at=recorded_at,
    )
    db.add(row)
    db.flush()
    return row


def transition_account(
    db: Session,
    *,
    scope: TenantScope,
    command: ChangeStatus,
    recorded_at: datetime,
) -> ResellerAccount:
    _aware("recorded_at", recorded_at)
    account = _account(db, scope, command.account_id)
    previous = account.status
    if previous == command.target_status:
        return account
    allowed = {
        "active": {"suspended", "retired"},
        "suspended": {"active", "retired"},
        "retired": set(),
    }
    if command.target_status not in allowed[previous]:
        suffix = "; retired is terminal" if previous == "retired" else ""
        raise RefusedTransition(
            f"cannot transition reseller from {previous} to "
            f"{command.target_status}{suffix}"
        )
    account.status = command.target_status
    account.updated_at = recorded_at
    db.flush()
    enqueue_event(
        db,
        tenant_id=scope.tenant_id,
        event_type=STATUS_CHANGED_EVENT,
        correlation_id=str(account.id),
        payload={
            "contract": STATUS_CHANGED_EVENT,
            "reseller_account_id": str(account.id),
            "party_role_ref": account.party_role_ref,
            "previous_status": previous,
            "current_status": command.target_status,
            "evidence_ref": command.evidence_ref,
        },
    )
    db.flush()
    return account


def _closed(binding: Any) -> ColumnElement[bool]:
    """The bound customer is closed: no reseller page shows them."""
    said = accounts_seen(binding.tenant_id)
    seen = said.selected_columns
    return said.where(seen.id == binding.customer_id, seen.status == "closed").exists()


def customers_of_member(
    db: Session, *, scope: TenantScope, member_ref: str
) -> frozenset[str]:
    """The customer accounts a reseller's person may reach: those bound to the
    active reseller accounts the person belongs to, and no other. Accounts under
    a child reseller are not included. Every reseller page, list and interface
    asks this; an unknown, suspended or retired reseller reaches nothing."""
    found = db.scalars(
        select(ResellerCustomerAccountBinding.customer_account_ref)
        .join(
            ResellerAccount,
            (ResellerAccount.tenant_id == ResellerCustomerAccountBinding.tenant_id)
            & (ResellerAccount.id == ResellerCustomerAccountBinding.account_id),
        )
        .join(
            ResellerMemberBinding,
            (ResellerMemberBinding.tenant_id == ResellerAccount.tenant_id)
            & (ResellerMemberBinding.account_id == ResellerAccount.id),
        )
        .where(
            ResellerAccount.tenant_id == scope.tenant_id,
            ResellerAccount.status == "active",
            ResellerMemberBinding.member_ref == member_ref,
            ResellerMemberBinding.ended_at.is_(None),
            ResellerCustomerAccountBinding.ended_at.is_(None),
            ~_closed(ResellerCustomerAccountBinding),
            _SEES(),
        )
    )
    return frozenset(found)


def require_own_customer(
    db: Session, *, scope: TenantScope, member_ref: str, customer_account_ref: str
) -> None:
    """Refuse another reseller's customer the way a missing one is refused."""
    if customer_account_ref not in customers_of_member(
        db, scope=scope, member_ref=member_ref
    ):
        raise NotFound("customer account was not found")


def end_member_binding(
    db: Session,
    *,
    scope: TenantScope,
    member_ref: str,
    evidence_ref: str,
    ended_at: datetime,
) -> None:
    """The person reaches nothing of this reseller from now on."""
    _end(
        db,
        scope,
        ResellerMemberBinding,
        ResellerMemberBinding.member_ref == member_ref,
        evidence_ref,
        ended_at,
    )


def end_customer_binding(
    db: Session,
    *,
    scope: TenantScope,
    customer_account_ref: str,
    evidence_ref: str,
    ended_at: datetime,
) -> None:
    """The customer is no longer this reseller's. What the reseller had still
    open for them ends with the link."""
    holder = db.scalar(
        select(ResellerCustomerAccountBinding.account_id).where(
            ResellerCustomerAccountBinding.tenant_id == scope.tenant_id,
            ResellerCustomerAccountBinding.customer_account_ref == customer_account_ref,
            ResellerCustomerAccountBinding.ended_at.is_(None),
        )
    )
    _end(
        db,
        scope,
        ResellerCustomerAccountBinding,
        ResellerCustomerAccountBinding.customer_account_ref == customer_account_ref,
        evidence_ref,
        ended_at,
    )
    open_requests = db.scalars(
        select(ResellerRequest)
        .where(
            ResellerRequest.tenant_id == scope.tenant_id,
            ResellerRequest.account_id == holder,
            ResellerRequest.customer_account_ref == customer_account_ref,
            ResellerRequest.status.in_(
                (
                    RequestStatus.NEW,
                    RequestStatus.REVIEWING,
                    RequestStatus.SCHEDULED,
                )
            ),
        )
        .with_for_update()
    ).all()
    if not open_requests:
        return
    from dotmac_reseller_management.manifest import module  # it reads this file

    with acting(db, module, ResellerRequest, "customer_moved", cause="link_ended"):
        for request in open_requests:
            request.status = RequestStatus.ENDED
            request.ended_on = company_day(db, scope.tenant_id, ended_at)
            request.ended_why = ENDED_MOVED


#: Why a request ends by itself, as the reseller reads it.
ENDED_MOVED = "This customer is no longer yours"


def _end(
    db: Session,
    scope: TenantScope,
    model: type[ResellerMemberBinding] | type[ResellerCustomerAccountBinding],
    which: ColumnElement[bool],
    evidence_ref: str,
    ended_at: datetime,
) -> None:
    _aware("ended_at", ended_at)
    if not evidence_ref.strip():
        raise ContractError("fault: evidence_ref is required")
    row = db.scalar(
        select(model).where(
            model.tenant_id == scope.tenant_id, model.ended_at.is_(None), which
        )
    )
    if row is None:
        raise NotFound("there is no such binding")
    row.ended_at, row.end_evidence_ref = ended_at, evidence_ref.strip()
    db.flush()


def portal_reach(person_id: UUID) -> Any:
    """What ``accounts_of_person`` reaches, each with the moment from which what
    is kept under it may be read: a customer's since they came to the reseller."""
    mine = accounts_of_person(person_id).subquery()
    bound = ResellerCustomerAccountBinding
    since = sql_cast(null(), DateTime(timezone=True))
    own = select(mine.c[0].label("id"), since.label("since")).where(
        mine.c[0].in_(select(ResellerAccount.id))
    )
    customers = select(
        bound.customer_id.label("id"), bound.bound_at.label("since")
    ).where(
        bound.customer_id.in_(select(mine.c[0])),
        bound.ended_at.is_(None),
    )
    return union(own, customers)


#: What staff may say a reseller may do. Each has a road below that asks it.
MAY_DO: Final = {
    "reseller.customers.see": "See their customers and what is kept under them",
    "reseller.request.new": "Ask for a new customer",
    "reseller.request.change": "Ask to change, pause or end a customer's service",
    "reseller.leads.see": "See how the leads they brought stand",
}
#: Not something a reseller does today, so no ready list gives it: staff say it.
_NOT_TODAY: Final = frozenset({"reseller.leads.see"})
_GATES: dict[str, Callable[[], ColumnElement[bool]]] = {}


def _gate(code: str) -> Callable[[], ColumnElement[bool]]:
    """That the reseller's list in force names this. With no list the reseller
    may do nothing. Every road asks this one condition."""

    def allows() -> ColumnElement[bool]:
        said = ResellerAuthorityRevision
        return (
            select(said.id)
            .where(
                said.tenant_id == ResellerAccount.tenant_id,
                said.id == ResellerAccount.current_authority_revision_id,
                sql_cast(said.authority_codes, sa.String).contains(
                    f'"{code}"', autoescape=True
                ),
            )
            .exists()
        )

    _GATES[code] = allows
    return allows


_SEES = _gate("reseller.customers.see")
_ASKS_NEW = _gate("reseller.request.new")
_ASKS_CHANGE = _gate("reseller.request.change")
_SEES_LEADS = _gate("reseller.leads.see")


def check_may_do(
    declared: Collection[str] = tuple(MAY_DO), asked: Collection[str] = tuple(_GATES)
) -> None:
    """A code staff can say and no road asks would look like a limit and be
    none: the module does not load."""
    if unasked := sorted(set(declared) - set(asked)):
        raise RuntimeError(f"no road of the reseller asks: {unasked}")


check_may_do()


def may_see_customers(db: Session, *, scope: TenantScope, account_id: UUID) -> bool:
    return (
        db.scalar(
            select(ResellerAccount.id).where(
                ResellerAccount.tenant_id == scope.tenant_id,
                ResellerAccount.id == account_id,
                _SEES(),
            )
        )
        is not None
    )


def give_everything(
    db: Session,
    *,
    scope: TenantScope,
    account_id: UUID,
    evidence_ref: str,
    recorded_at: datetime,
) -> ResellerAuthorityRevision:
    """The one ready list, "Everything a reseller may do today": every code a
    road asks, less what the reseller above was not given. Staff press it, and
    an import of resellers already trading calls it."""
    account = _eligible_account(db, scope, account_id)
    codes = set(MAY_DO) - _NOT_TODAY
    if account.parent_account_id is not None:
        parent = _account(db, scope, account.parent_account_id)
        codes &= (
            set(
                _authority_revision(
                    db, scope, parent.current_authority_revision_id
                ).authority_codes
            )
            if parent.current_authority_revision_id is not None
            else set()
        )
        if not codes:
            raise Refused("say what the reseller above may do first")
    return publish_authority(
        db,
        scope=scope,
        command=PublishAuthority(account_id, tuple(codes), evidence_ref),
        recorded_at=recorded_at,
    )


def accounts_of_person(person_id: UUID) -> Any:
    """The accounts a reseller's person reaches in the portal, as one selection:
    their reseller and its customers. An ended binding and a reseller that is
    not active reach nothing."""
    mine = (
        select(ResellerAccount.id)
        .join(
            ResellerMemberBinding,
            (ResellerMemberBinding.tenant_id == ResellerAccount.tenant_id)
            & (ResellerMemberBinding.account_id == ResellerAccount.id),
        )
        .where(
            ResellerAccount.status == "active",
            ResellerMemberBinding.member_ref == str(person_id),
            ResellerMemberBinding.ended_at.is_(None),
        )
    )
    customers = select(ResellerCustomerAccountBinding.customer_id).where(
        ResellerCustomerAccountBinding.account_id.in_(mine.where(_SEES())),
        ResellerCustomerAccountBinding.customer_id.is_not(None),
        ResellerCustomerAccountBinding.ended_at.is_(None),
        ~_closed(ResellerCustomerAccountBinding),
    )
    return union(mine, customers)


@dataclass(frozen=True, slots=True)
class NewRequest:
    """What the reseller types. The reseller comes from the login."""

    contact_name: str | None = None
    contact_phone: str | None = None
    customer_account_ref: str | None = None
    contact_email: str | None = None
    address: str | None = None
    latitude: Decimal | None = None
    longitude: Decimal | None = None
    note: str | None = None
    customer_number: str | None = None
    asks_for: str = "new"


#: Given by the assembly (the coverage owner); without it the answer is unknown.
CoverageLookup = Callable[[Session, TenantScope, Decimal, Decimal], str]

#: A network module contributes the kernel's ``Partner`` here; its ``answer``
#: takes ``(db, scope, latitude, longitude)`` and says yes, no or unknown.
COVERAGE_POINT = "reseller_management.coverage"

_coverage: list[CoverageLookup] = []


def bind_coverage(lookup: CoverageLookup | None) -> None:
    """Said by the app. Without it a request's coverage stays unknown."""
    _coverage.clear()
    if lookup is not None:
        _coverage.append(lookup)


def _lookup() -> CoverageLookup | None:
    """What the app says, else who answers ``reseller_management.coverage``."""
    if _coverage:
        return _coverage[0]
    try:
        answerers = active_contributions(COVERAGE_POINT)
    except ContributionError:
        return None
    if not answerers:
        return None
    return cast(CoverageLookup, answerers[0].target.answer)  # type: ignore[attr-defined]


def place_request(
    db: Session,
    *,
    scope: TenantScope,
    request_id: UUID,
    latitude: Decimal | None,
    longitude: Decimal | None,
) -> None:
    """Staff put the point on the map; coverage is asked then."""
    row = db.get(ResellerRequest, request_id)
    if row is None or row.tenant_id != scope.tenant_id:
        raise NotFound("there is no such request")
    if (latitude is None) != (longitude is None):
        raise RefusedInput("give both latitude and longitude, or neither")
    if latitude is not None and longitude is not None:
        if not (-90 <= latitude <= 90 and -180 <= longitude <= 180):
            raise RefusedInput("that is no point on the map")
    if (row.latitude, row.longitude) == (latitude, longitude):
        return
    row.latitude, row.longitude = latitude, longitude
    answer = CoverageAnswer.UNKNOWN
    lookup = _lookup()
    if lookup and latitude is not None and longitude is not None:
        answer = CoverageAnswer(lookup(db, scope, latitude, longitude))
    row.coverage = answer
    db.flush()


def own_customer_by_number(
    db: Session, *, scope: TenantScope, account_id: UUID, number: str
) -> tuple[str, str]:
    """``(binding reference, name)`` of a customer of this reseller. Looked up
    under the reseller's own binding: another's number is just not there."""
    seen = accounts_seen(scope.tenant_id).subquery()
    found = db.execute(
        select(ResellerCustomerAccountBinding.customer_account_ref, seen.c.name)
        .join(
            seen,
            (seen.c.tenant_id == ResellerCustomerAccountBinding.tenant_id)
            & (seen.c.id == ResellerCustomerAccountBinding.customer_id),
        )
        .where(
            ResellerCustomerAccountBinding.tenant_id == scope.tenant_id,
            ResellerCustomerAccountBinding.account_id == account_id,
            ResellerCustomerAccountBinding.ended_at.is_(None),
            seen.c.number == number,
            seen.c.status != "closed",
        )
    ).one_or_none()
    if found is None:
        raise NotFound("there is no such customer")
    return found[0], found[1]


def send_request(
    db: Session,
    *,
    scope: TenantScope,
    member_ref: str,
    command: NewRequest,
    coverage: CoverageLookup | None = None,
    record_id: UUID | None = None,
) -> ResellerRequest:
    accounts = db.scalars(
        select(ResellerAccount.id)
        .join(
            ResellerMemberBinding,
            (ResellerMemberBinding.tenant_id == ResellerAccount.tenant_id)
            & (ResellerMemberBinding.account_id == ResellerAccount.id),
        )
        .where(
            ResellerAccount.tenant_id == scope.tenant_id,
            ResellerAccount.status == "active",
            ResellerMemberBinding.member_ref == member_ref,
            ResellerMemberBinding.ended_at.is_(None),
        )
    ).all()
    if not accounts:
        raise NotFound("there is no such reseller")
    asks = _ASKS_NEW if command.asks_for == RequestKind.NEW else _ASKS_CHANGE
    if not db.scalar(
        select(ResellerAccount.id).where(
            ResellerAccount.tenant_id == scope.tenant_id,
            ResellerAccount.id == accounts[0],
            asks(),
        )
    ):
        raise NotFound("this reseller may not ask this")
    if command.customer_account_ref:
        require_own_customer(
            db,
            scope=scope,
            member_ref=member_ref,
            customer_account_ref=command.customer_account_ref,
        )
    elif (
        not (command.contact_name or "").strip()
        or not (command.contact_phone or "").strip()
    ):
        raise RefusedInput("name a customer, or a contact name and phone")
    if command.asks_for != RequestKind.NEW and not command.customer_account_ref:
        raise RefusedInput("a change, pause or end is of a customer you have")
    answer = CoverageAnswer.UNKNOWN
    coverage = coverage or _lookup()
    if coverage and command.latitude is not None and command.longitude is not None:
        answer = CoverageAnswer(
            coverage(db, scope, command.latitude, command.longitude)
        )
    record_id = record_id or uuid4()
    table = cast(sa.Table, ResellerRequest.__table__)
    row = ResellerRequest(
        id=record_id,
        tenant_id=scope.tenant_id,
        number=give_numbers(db, scope.tenant_id, table, record_id)["number"],
        account_id=accounts[0],
        sent_by_ref=member_ref,
        customer_account_ref=command.customer_account_ref,
        customer_number=command.customer_number,
        asks_for=command.asks_for,
        contact_name=command.contact_name,
        contact_phone=command.contact_phone,
        contact_email=command.contact_email,
        address=command.address,
        latitude=command.latitude,
        longitude=command.longitude,
        reseller_note=command.note,
        coverage=answer,
    )
    db.add(row)
    db.flush()
    return row


__all__ = [
    "Conflict",
    "InvalidTransition",
    "NotFound",
    "ResellerManagementError",
    "STATUS_CHANGED_EVENT",
    "bind_customer_account",
    "bind_member",
    "create_account",
    "end_customer_binding",
    "end_member_binding",
    "send_request",
    "customers_of_member",
    "require_own_customer",
    "publish_authority",
    "set_parent",
    "transition_account",
]
