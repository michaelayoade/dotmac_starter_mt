"""What a customer is as a record: declared once, drawn by the workspace.

The facts are a column catalogue (``customers.record``), built from the list's own
columns so a label is one word everywhere; the loader is the list reader's
``records`` (one query path for the list, the preview and the page); the history
is read back from the audit trail the commands already write. Nothing here draws
or decides: the workspace draws, the commands decide.

The record is declared here and checked by ``validate_records``; it is installed
in the manifest together with the workspace record page that serves its route.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.employment import no_own_address
from dotmac_kernel.history_rights import HistoryReader
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.permissions import UndeclaredPermissionError
from dotmac_kernel.records import (
    EntriesSection,
    Entry,
    RecordRef,
    RecordSpec,
)
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec
from dotmac_party import WAYS_READ
from dotmac_ui.previews import PreviewViewer
from sqlalchemy import select

from dotmac_customers import (
    addresses,
    commands,
    found_by,
    points,
    screens,
    service,
    standing,
    timeline,
)
from dotmac_customers.addresses import AUDIT_ADDRESS, AUDIT_ADDRESS_CHANGE
from dotmac_customers.contacts import (
    AUDIT_CONTACT,
    AUDIT_CONTACT_CHANGE,
    AUDIT_MARK,
)
from dotmac_customers.lists import CATALOGUE, LIST_CODE, READ
from dotmac_customers.models import CustomerAddress, CustomerContact
from dotmac_customers.presentation import CUSTOMER_KIND, STATUS_LABELS

__all__ = [
    "CUSTOMER_RECORD",
    "FACTS_CODE",
    "FACTS_CATALOGUE",
    "customer_entries",
    "find_customers",
]

FACTS_CODE = "customers.record"

_LIST_COLUMNS = {c.key: c for c in CATALOGUE.columns}


def _fact(key: str, **changes: object) -> ColumnSpec:
    """A list column as a fact: the same words, the record's own priority."""
    return replace(_LIST_COLUMNS[key], sortable=False, **changes)  # type: ignore[arg-type]


#: Priority 1 facts are the preview (at most eight); the page shows all.
FACTS_CATALOGUE = ColumnCatalogueSpec(
    FACTS_CODE,
    (
        _fact("name", kind="text", required=True),
        _fact("account_number", priority=1),
        _fact("status", required=True),
        _fact("segment", priority=1),
        _fact("phone", priority=1),
        _fact("created_at", priority=1),
        ColumnSpec(
            "notes",
            T("customers.col.notes", "Notes"),
            True,
            kind="note",
            priority=3,
            exportable=False,
        ),
    ),
)

HISTORY_WORDS = {
    commands.AUDIT_OPEN: T(f"audit.{commands.AUDIT_OPEN}", "Customer opened"),
    commands.AUDIT_RENAME: T(f"audit.{commands.AUDIT_RENAME}", "Renamed"),
    commands.AUDIT_STATUS: T(f"audit.{commands.AUDIT_STATUS}", "Status changed"),
    commands.AUDIT_PROFILE: T(f"audit.{commands.AUDIT_PROFILE}", "Profile updated"),
    AUDIT_CONTACT: T(f"audit.{AUDIT_CONTACT}", "Contact added"),
    AUDIT_CONTACT_CHANGE: T(f"audit.{AUDIT_CONTACT_CHANGE}", "Contact changed"),
    AUDIT_MARK: T(f"audit.{AUDIT_MARK}", "Contact mark changed"),
    commands.AUDIT_SIGN_IN: T(f"audit.{commands.AUDIT_SIGN_IN}", "Sign-in ended"),
    commands.AUDIT_TERMS: T(f"audit.{commands.AUDIT_TERMS}", "Terms accepted"),
    AUDIT_ADDRESS: T(f"audit.{AUDIT_ADDRESS}", "Address added"),
    AUDIT_ADDRESS_CHANGE: T(f"audit.{AUDIT_ADDRESS_CHANGE}", "Address changed"),
}
_PROFILE_WORDS = {
    "segment": T("customers.history.segment", "Segment"),
    "notes_changed": T("customers.history.notes", "Notes changed"),
}
_TONES = {
    commands.AUDIT_OPEN: "positive",
    commands.AUDIT_RENAME: "neutral",
    commands.AUDIT_STATUS: "info",
    commands.AUDIT_PROFILE: "neutral",
    AUDIT_CONTACT: "positive",
    AUDIT_CONTACT_CHANGE: "neutral",
    AUDIT_MARK: "info",
    commands.AUDIT_SIGN_IN: "info",
    commands.AUDIT_TERMS: "positive",
    AUDIT_ADDRESS: "positive",
    AUDIT_ADDRESS_CHANGE: "neutral",
}


def _status(raw: object) -> str:
    return STATUS_LABELS.get(str(raw), str(raw))


def _text(action: str, details: Mapping[str, object]) -> str:
    """What changed, in words. Never the notes themselves, only that they did."""
    if action == commands.AUDIT_RENAME:
        return f"{details.get('from', '')} \u2192 {details.get('to', '')}"
    if action == commands.AUDIT_STATUS:
        moved = f"{_status(details.get('from'))} \u2192 {_status(details.get('to'))}"
        reason = str(details.get("reason") or "")
        return f"{moved}: {reason}" if reason else moved
    if action == commands.AUDIT_SIGN_IN:
        withdrawn = details.get("what") == "withdrawn"
        return "Sign-in withdrawn" if withdrawn else "Signed out everywhere"
    if action == commands.AUDIT_TERMS:
        return f"{details.get('title', '')}, in force from {details.get('from', '')}"
    if action == commands.AUDIT_OPEN:
        # Lines written before say ``account_number``.
        return str(details.get("number") or details.get("account_number", ""))
    parts: list[str] = []
    segment = details.get("segment")
    if isinstance(segment, Mapping):
        parts.append(
            f"{_PROFILE_WORDS['segment'].default}: "
            f"{segment.get('from') or ''} \u2192 {segment.get('to') or ''}"
        )
    if details.get("notes_changed"):
        parts.append(_PROFILE_WORDS["notes_changed"].default)
    return "; ".join(parts)


def customer_entries(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> Sequence[Entry]:
    """The customer's changes, newest first. Empty for a viewer who may not read
    customers, and for an id that is not this tenant's customer."""
    if not ctx.can(READ):
        return ()
    try:
        account_id = UUID(str(record_id))
    except ValueError:
        return ()
    items = service.customer_history(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        account_id=account_id,
        actions=commands.AUDIT_ACTIONS,
        limit=limit,
        offset=offset,
        reader=HistoryReader(
            ctx.db,
            ctx.tenant_id,
            Viewer(UUID(ctx.actor_id), ctx.can, ctx.audience, db=ctx.db),
            sees_gone=False,
        ),
    )
    return tuple(
        Entry(
            id=item.id,
            when=item.when,
            who=item.who,
            text=_text(item.action, item.details),
            badge=HISTORY_WORDS[item.action].default,
            tone=_TONES[item.action],
        )
        for item in items
        if item.action in HISTORY_WORDS
    )


def timeline_entries(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> Sequence[Entry]:
    """Everything that happened with the customer, newest first (``timeline``)."""
    if not ctx.can(READ):
        return ()
    try:
        account_id = UUID(str(record_id))
    except ValueError:
        return ()

    def own(many: int) -> Sequence[Entry]:
        return customer_entries(ctx, record_id, limit=many, offset=0)

    return timeline.lines(ctx, account_id, own, limit=limit, offset=offset)


def _holds(ctx: ListContext) -> Callable[[str], bool]:
    """A page's context carries the rights of the page only; a key another
    module searches by asks that module's right of the person."""

    def holds(code: str) -> bool:
        if ctx.can(code):
            return True
        if code not in (found_by.rights() | {WAYS_READ}) or not isinstance(
            ctx.actor, Party
        ):
            return False
        tenant = ctx.db.get(Tenant, ctx.tenant_id)
        if tenant is None:
            return False
        try:
            return authorize_party(ctx.db, tenant=tenant, party=ctx.actor, code=code)
        except UndeclaredPermissionError:
            return False

    return holds


def find_customers(ctx: ListContext, text: str, limit: int) -> Sequence[RecordRef]:
    """Customers matching ``text`` (number first, then name), as references."""
    viewer = PreviewViewer(principal_id=ctx.actor_id, holds=_holds(ctx))
    hits = screens.search_customers(
        ctx.db, text, limit, viewer, scope=TenantScope(ctx.tenant_id)
    )
    return tuple(RecordRef(CUSTOMER_KIND, hit.link.id, hit.link.label) for hit in hits)


def _contact_badge(ctx: ListContext, contact: CustomerContact) -> str:
    if not contact.active:
        return "Ended"
    if no_own_address(ctx.db, ctx.tenant_id, contact.party_id):
        return "No address of their own"
    return ""


def contact_entries(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> Sequence[Entry]:
    """The customer's contacts. Names only: the contact ways are Party's."""
    if not ctx.can(READ):
        return ()
    rows = ctx.db.execute(
        select(CustomerContact, Party.display_name)
        .join(Party, Party.id == CustomerContact.party_id)
        .where(
            CustomerContact.tenant_id == ctx.tenant_id,
            Party.tenant_id == ctx.tenant_id,
            CustomerContact.account_id == UUID(str(record_id)),
        )
        .order_by(CustomerContact.created_at.desc(), CustomerContact.id)
        .limit(limit)
        .offset(offset)
    )
    return tuple(
        Entry(
            id=str(contact.id),
            when=contact.created_at,
            who=name,
            text=contact.role_or_function or "",
            badge=_contact_badge(ctx, contact),
            tone="neutral",
        )
        for contact, name in rows
    )


def address_entries(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> Sequence[Entry]:
    if not ctx.can(READ):
        return ()
    rows = ctx.db.scalars(
        select(CustomerAddress)
        .where(
            CustomerAddress.tenant_id == ctx.tenant_id,
            CustomerAddress.account_id == UUID(str(record_id)),
        )
        .order_by(CustomerAddress.created_at.desc(), CustomerAddress.id)
        .limit(limit)
        .offset(offset)
    )
    scope = TenantScope(ctx.tenant_id)
    uses = points.by_code(points.ADDRESS_USES_POINT)
    out = []
    for row in rows:
        # a use whose module is not loaded keeps its stored word
        use = uses.get(row.use_code)
        parts = [row.house_number, row.street, row.directions]
        parts += addresses.area_path(ctx.db, scope=scope, area_id=row.area_id)
        parts.append(row.postcode)
        out.append(
            Entry(
                id=str(row.id),
                when=row.created_at,
                who=row.label or "",
                text=", ".join(p for p in parts if p),
                badge=use.label if use else row.use_code,  # type: ignore[attr-defined]
                tone="neutral" if row.in_use else "warning",
            )
        )
    return tuple(out)


CUSTOMER_RECORD = RecordSpec(
    kind=CUSTOMER_KIND,
    name=T("customers.record.name", "Customer"),
    list_code=LIST_CODE,
    route="detail",
    title="name",
    subtitle="account_number",
    badges=("status",),
    facts=FACTS_CODE,
    sections=(
        EntriesSection(
            "timeline",
            T("customers.record.timeline", "Timeline"),
            timeline_entries,
            read=READ,
        ),
        EntriesSection(
            "standing",
            T("customers.record.standing", "Before closing"),
            standing.section,
            read=READ,
        ),
        EntriesSection(
            "contacts",
            T("customers.record.contacts", "Contacts"),
            contact_entries,
            read=READ,
        ),
        EntriesSection(
            "addresses",
            T("customers.record.addresses", "Addresses"),
            address_entries,
            read=READ,
        ),
        EntriesSection(
            "history",
            T("customers.record.history", "History"),
            customer_entries,
            read=READ,
        ),
    ),
    search=find_customers,
)
