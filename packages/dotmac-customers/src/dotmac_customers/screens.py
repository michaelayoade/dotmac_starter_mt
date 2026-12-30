"""What the customer screens show: view models, Quick View and search.

Everything here reads stored state through the tenant-scoped services and
resolves it into the shared value shapes. A value that cannot be said is a
``StateValue`` (unknown, unavailable, not applicable), never zero or blank.
Routes do no more than call these and draw the result.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, TypeVar
from uuid import UUID
from zoneinfo import ZoneInfo

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_party import WAYS_READ
from dotmac_ui.entities import EntityLink, EntityRef
from dotmac_ui.lists import ListQuery, PageMeta
from dotmac_ui.previews import Fact, PreviewLoader, PreviewViewer, RecordPreview
from dotmac_ui.relations import Relation
from dotmac_ui.values import StateValue, StatusView
from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from dotmac_customers import found_by, service
from dotmac_customers.commands import allowed_status_targets
from dotmac_customers.contracts import (
    AccountStatus,
    ContactView,
    CustomerRow,
    NotFound,
)
from dotmac_customers.models import CustomerAccount
from dotmac_customers.ports import CustomerPorts, current_ports
from dotmac_customers.presentation import (
    CUSTOMER_KIND,
    STATUS_LABELS,
    segment_label,
    status_view,
)

__all__ = [
    "CustomerDetail",
    "display_date",
    "CustomerHit",
    "CustomerLine",
    "CustomerPage",
    "customer_detail",
    "customer_page",
    "load_customer_preview",
    "preview_loader",
    "search_customers",
    "search_function",
]

_T = TypeVar("_T")
UTC_ZONE = ZoneInfo("UTC")


@dataclass(frozen=True, slots=True)
class CustomerLine:
    row: CustomerRow
    status: StatusView
    link: EntityLink
    segment: StateValue
    phone: StateValue | None  # None: this app has no contact source at all


@dataclass(frozen=True, slots=True)
class CustomerPage:
    lines: tuple[CustomerLine, ...]
    meta: PageMeta
    total: StateValue
    segments: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CustomerDetail:
    id: UUID
    account_number: str
    display_name: str
    status: StatusView
    status_value: AccountStatus
    segment: StateValue
    segment_raw: str | None
    notes: StateValue
    phone: StateValue | None
    created_at: Any
    relations: tuple[Relation, ...]
    next_statuses: tuple[tuple[str, str], ...]
    entity: EntityRef


@dataclass(frozen=True, slots=True)
class CustomerHit:
    """Shaped like the workspace's search hit: a link and a short detail."""

    link: EntityRef
    detail: str | None


def display_date(db: Session, scope: TenantScope, value: datetime | None) -> str:
    """A date in the tenant's time zone and date format (as the record page draws)."""
    if value is None:
        return ""
    zone, date_format = _guarded(
        db, lambda: _date_display(db, scope), (UTC_ZONE, "%d %b %Y")
    )
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(zone).strftime(date_format)


def _date_display(db: Session, scope: TenantScope) -> tuple[ZoneInfo, str]:
    """The tenant's time zone and date format, from the declared settings."""
    zone, date_format = (
        str(resolve_value(db, SettingDomain.display, key, tenant_id=scope.tenant_id))
        for key in ("timezone", "date_format")
    )
    return ZoneInfo(zone), date_format


def _segment_state(segment: str | None) -> StateValue:
    label = segment_label(segment)
    return StateValue.present(label) if label else StateValue.not_applicable()


def _guarded(db: Session, read: Callable[[], _T], failed: _T) -> _T:
    """Run an outside read in a savepoint; a failure answers ``failed``."""
    try:
        with db.begin_nested():
            return read()
    except Exception:
        return failed


def _phone_of(contacts: Sequence[ContactView] | None) -> StateValue:
    if contacts is None:
        return StateValue.unknown()
    for contact in contacts:
        if contact.kind == "phone" and contact.value:
            return StateValue.present(contact.value)
    return StateValue.not_applicable()


def _phones(
    db: Session,
    scope: TenantScope,
    ports: CustomerPorts,
    party_ids: Sequence[str],
) -> dict[str, StateValue] | None:
    """Phone per party id, or ``None`` for every id when the source failed."""
    if ports.contacts is None or not party_ids:
        return {}
    contacts = ports.contacts
    found = _guarded(
        db, lambda: dict(contacts.for_parties(db, scope, list(party_ids))), None
    )
    if found is None:
        return None
    return {pid: _phone_of(found.get(pid)) for pid in party_ids}


def customer_page(
    db: Session,
    *,
    scope: TenantScope,
    query: ListQuery,
    holds: Callable[[str], bool],
) -> CustomerPage:
    """One page of customers with the exact total the filters select."""
    ports = current_ports()
    ways = ports.contacts if holds(WAYS_READ) else None
    rows = service.list_customers(db, scope=scope, query=query, contacts=ways)
    total = service.count_customers(db, scope=scope, query=query, contacts=ways)
    meta = PageMeta.from_query(query, total)
    party_ids = [r.party_id for r in rows if r.party_id]
    phones = _phones(db, scope, ports, party_ids) if ways is not None else {}
    lines = []
    for row in rows:
        if ways is None:
            phone: StateValue | None = None
        elif phones is None:
            phone = StateValue.unavailable()
        elif row.party_id is None:
            phone = StateValue.unknown()
        else:
            phone = phones.get(row.party_id, StateValue.unknown())
        lines.append(
            CustomerLine(
                row=row,
                status=status_view(row.status),
                link=ports.entities.resolve(
                    EntityRef(CUSTOMER_KIND, str(row.id), row.display_name), holds
                ),
                segment=_segment_state(row.segment),
                phone=phone,
            )
        )
    return CustomerPage(
        lines=tuple(lines),
        meta=meta,
        total=StateValue.present(total),
        segments=service.list_segments(db, scope=scope),
    )


def _relations(
    db: Session,
    scope: TenantScope,
    ports: CustomerPorts,
    account_id: UUID,
    viewer: PreviewViewer,
) -> tuple[Relation, ...]:
    unavailable = (
        Relation(
            key="related",
            label="Related records",
            count=StateValue.unavailable(),
            href=None,
        ),
    )
    return _guarded(
        db,
        lambda: tuple(ports.relations(db, scope, account_id, viewer)),
        unavailable,
    )


def customer_detail(
    db: Session,
    *,
    scope: TenantScope,
    account_id: UUID,
    viewer: PreviewViewer,
) -> CustomerDetail:
    """The customer's screen. ``NotFound`` for a missing or another tenant's id."""
    ports = current_ports()
    account = service.get_account(db, scope=scope, account_id=account_id)
    assert account is not None
    profile = service.get_profile(db, scope=scope, account_id=account_id)
    party = service.holder_party_id(db, scope=scope, account_id=account_id)
    phone: StateValue | None = None
    if ports.contacts is not None and viewer.holds(WAYS_READ):
        if party is None:
            phone = StateValue.unknown()
        else:
            found = _phones(db, scope, ports, [party])
            phone = StateValue.unavailable() if found is None else found[party]
    segment = profile.segment if profile else None
    notes = profile.notes if profile else None
    return CustomerDetail(
        id=account.id,
        account_number=account.account_number,
        display_name=account.display_name,
        status=status_view(account.status),
        status_value=account.status,
        segment=_segment_state(segment),
        segment_raw=segment,
        notes=StateValue.present(notes) if notes else StateValue.not_applicable(),
        phone=phone,
        created_at=account.created_at,
        relations=_relations(db, scope, ports, account.id, viewer),
        next_statuses=tuple(
            (s.value, STATUS_LABELS[s.value])
            for s in allowed_status_targets(account.status)
        ),
        entity=EntityRef(CUSTOMER_KIND, str(account.id), account.display_name),
    )


def _scope_for(db: Session, scope: TenantScope | None) -> TenantScope:
    return scope if scope is not None else service.tenant_scope_of(db)


def load_customer_preview(
    db: Session,
    record_id: str,
    viewer: PreviewViewer,
    *,
    scope: TenantScope | None = None,
) -> RecordPreview | None:
    """Quick View facts; ``None`` for a missing, malformed, foreign or forbidden id.

    Matches the shared ``PreviewLoader`` shape. Without ``scope`` the tenant is
    the one the session was opened for. No money figure is shown.
    """
    if not viewer.holds("customers.read"):
        return None
    try:
        account_id = UUID(str(record_id))
    except ValueError:
        return None
    scope = _scope_for(db, scope)
    try:
        detail = customer_detail(db, scope=scope, account_id=account_id, viewer=viewer)
    except NotFound:
        return None
    facts = [
        Fact("Account number", StateValue.present(detail.account_number)),
        Fact("Segment", detail.segment),
    ]
    if detail.phone is not None:
        facts.append(Fact("Phone", detail.phone))
    facts.append(
        Fact(
            "Created",
            StateValue.present(display_date(db, scope, detail.created_at)),
        )
    )
    return RecordPreview(
        ref=detail.entity,
        status=detail.status,
        facts=tuple(facts),
        relations=detail.relations,
    )


def preview_loader(scope: TenantScope | None = None) -> PreviewLoader:
    """A ``PreviewLoader`` for the host's workspace configuration."""

    def _load(db: Any, record_id: str, viewer: PreviewViewer) -> RecordPreview | None:
        return load_customer_preview(db, record_id, viewer, scope=scope)

    return _load


def search_customers(
    db: Session,
    term: str,
    limit: int,
    viewer: PreviewViewer,
    *,
    scope: TenantScope | None = None,
) -> tuple[CustomerHit, ...]:
    """Best match first: exact number, number starts with, name contains."""
    needle = term.strip()
    if len(needle) < 2 or limit < 1 or not viewer.holds("customers.read"):
        return ()
    scope = _scope_for(db, scope)
    tenant_id = scope.tenant_id
    ports = current_ports()
    like = service._like(needle)
    prefix = f"{service._escape(needle)}%"
    ids: list[str] = []
    contacts = ports.contacts if viewer.holds(WAYS_READ) else None
    if contacts is not None:
        ids = _guarded(
            db,
            lambda: [
                str(p)
                for p in contacts.find_party_ids(
                    db, scope, needle, service._CONTACT_MATCH_LIMIT
                )
            ],
            [],
        )
    if ids and service.whole_address(contacts, needle):
        # found by the index: names are not read through for a number
        conditions = [func.upper(CustomerAccount.account_number) == needle.upper()]
    else:
        conditions = [
            CustomerAccount.account_number.ilike(like, escape="\\"),
            CustomerAccount.display_name.ilike(like, escape="\\"),
        ]
    if ids:
        conditions.append(service.reached_accounts(tenant_id, ids))
    by_key = found_by.found(db, tenant_id, needle, viewer.holds)
    if by_key:
        conditions.append(CustomerAccount.id.in_(by_key))
    rank = case(
        (CustomerAccount.id.in_(by_key), 0),
        (func.upper(CustomerAccount.account_number) == needle.upper(), 0),
        (CustomerAccount.account_number.ilike(prefix, escape="\\"), 1),
        (CustomerAccount.display_name.ilike(like, escape="\\"), 2),
        else_=3,
    )
    accounts = db.scalars(
        select(CustomerAccount)
        .where(CustomerAccount.tenant_id == tenant_id, or_(*conditions))
        .order_by(rank, func.lower(CustomerAccount.display_name), CustomerAccount.id)
        .limit(limit)
    ).all()
    return tuple(
        CustomerHit(
            EntityRef(CUSTOMER_KIND, str(a.id), a.display_name),
            " \u00b7 ".join(
                part
                for part in (
                    a.account_number,
                    STATUS_LABELS[a.status.value],
                    by_key.get(a.id, ""),
                )
                if part
            ),
        )
        for a in accounts
    )


def search_function(
    scope: TenantScope | None = None,
) -> Callable[[Any, str, int, PreviewViewer], tuple[CustomerHit, ...]]:
    """A search function with the shape the workspace's ``SearchProvider`` takes."""

    def _search(
        db: Any, term: str, limit: int, viewer: PreviewViewer
    ) -> tuple[CustomerHit, ...]:
        return search_customers(db, term, limit, viewer, scope=scope)

    return _search
