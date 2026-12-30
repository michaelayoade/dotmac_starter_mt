"""A change to a customer's place that somebody has to accept.

Per source (staff, the customer, a technician on a visit) a setting says whether
a change applies at once or waits for a person. Accepting applies the values to
the address and nothing else: what hangs on the place is named beforehand and
moves by no hand but a person's. Coordinates are typed (a phone's map copies
them as "6.5244, 3.3792") and checked for sense.
"""

from __future__ import annotations

import enum
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from math import asin, cos, radians, sin, sqrt
from typing import Any, Final, cast
from uuid import UUID, uuid4

import sqlalchemy as sa
from dotmac_kernel import record_actions
from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.audit_record import acting
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import DONE, Answer
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.datasets import OWN, Use
from dotmac_kernel.doctype import (
    THROUGH_PARENT,
    Record,
    action,
    choice,
    flag,
    kind,
    link,
    link_outside,
    moment,
    reference,
    shown_to,
    steps,
    text,
)
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import ActionRefused, FilterSpec, ListContext, Worked
from dotmac_kernel.party_held import moves, says
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
    resolve_value,
)
from dotmac_kernel.web_surfaces import CUSTOMER, INSTALLER, STAFF
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy.orm import Mapped, Session, mapped_column

from dotmac_customers import addresses, points
from dotmac_customers.contracts import Conflict, NotFound
from dotmac_customers.models import SCHEMA, CustomerAccount, CustomerAddress

#: Whose word it is. Each has its own setting.
STAFF_SOURCE: Final = "staff"
CUSTOMER_SOURCE: Final = "customer"
TECHNICIAN_SOURCE: Final = "technician"

#: Each entry is a ``Partner`` of a `PlaceHangs`.
HANGS_POINT: Final = "customers.place_hangs"
#: ``Partner`` of ``(db, tenant_id, visit_id, person_id) -> bool``: the visit is
#: running and this person is the one on it. Absent: refused.
VISIT_GATE_POINT: Final = "customers.place_visit_gate"

_CHANGE: Final = "customers.manage"
_NAMES: Final = {
    "street": "Street",
    "house_number": "House number",
    "label": "Label",
    "directions": "Directions",
    "postcode": "Postcode",
}
_TEXTS: Final = tuple(_NAMES)


@dataclass(frozen=True, slots=True)
class PlaceHangs:
    """What another module has on an address: ``lines(db, tenant_id,
    account_id, address_id)``, named only to who holds ``right``."""

    code: str
    right: str
    lines: Callable[[Session, UUID, UUID, UUID], Sequence[str]]


def _waits(source: str, default: bool, whose: str) -> SettingSpec[bool]:
    return SettingSpec(
        domain=SettingDomain("customers"),
        key=f"place_change_{source}_waits",
        value_type=SettingValueType.boolean,
        default=default,
        label=f"A change of place {whose} waits for a person to accept it",
        description=f"Off: a change of place {whose} applies at once.",
    )


WAITS: Final = {
    STAFF_SOURCE: _waits(STAFF_SOURCE, False, "by staff"),
    CUSTOMER_SOURCE: _waits(CUSTOMER_SOURCE, True, "by the customer"),
    TECHNICIAN_SOURCE: _waits(TECHNICIAN_SOURCE, True, "by a technician"),
}
FAR_METRES: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("customers"),
    key="place_far_metres",
    value_type=SettingValueType.integer,
    default=500,
    min_value=10,
    max_value=1_000_000,
    label="A map pin moved further than this is pointed out (metres)",
    description="Shown before a change of place is accepted; nothing is refused.",
)
register_specs([*WAITS.values(), FAR_METRES])


def waits(db: Session, tenant_id: UUID, source: str) -> bool:
    spec = WAITS[source]
    value = resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id)
    # unreadable waits: nothing applies by accident
    return spec.default if value is None else bool(value)


class PlaceState(enum.StrEnum):
    #: A technician on a visit may say what is wrong; nothing proposed yet.
    ASKED = "asked"
    PROPOSED = "proposed"
    ACCEPTED = "accepted"
    REFUSED = "refused"
    CLOSED = "closed"


_SHOWN: Final = Use.LIST | Use.PAGE
_GIVEN: Final = _SHOWN | Use.CREATE


class CustomerPlaceChange(Record):
    """A proposed correction of one address. An empty value changes nothing."""

    __tablename__ = "customer_place_changes"
    __kind__ = kind(
        "place_change",
        "Change of place",
        read="customers.read",
        change=_CHANGE,
        # besides the form: the map question, a staff proposal, a visit's request
        made_by=(
            "customers.address.find_position",
            "dotmac_customers.place_changes:propose_by_staff",
            "dotmac_customers.place_changes:open_place_request",
        ),
        lifecycle=steps(
            "status",
            start="proposed",
            running=("asked", "proposed"),
            # a request that only asks, opened on a visit or for the map
            may_start=("asked",),
            actions=(
                action(
                    "propose",
                    "Say what is wrong",
                    right=_CHANGE,
                    follows=("said_on_visit", "map_answered"),
                    from_states=("asked",),
                    to="proposed",
                    undone_by="refuse",
                    ask={
                        "road": text("Street", 200),
                        "number_on_road": text("House number", 40),
                        "how_to_find": text("Directions", 400),
                        "post_code": text("Postcode", 20),
                        "map_point": text("Map position (latitude, longitude)", 60),
                        "remarks": text("Note", 400),
                    },
                    optional=(
                        "road",
                        "number_on_road",
                        "how_to_find",
                        "post_code",
                        "map_point",
                        "remarks",
                    ),
                ),
                action(
                    "move_point",
                    "Move the point",
                    right=_CHANGE,
                    from_states=("proposed",),
                    to="proposed",
                    undone_by="refuse",
                    ask={"map_point": text("Map position (latitude, longitude)", 60)},
                ),
                action(
                    "accept",
                    "Accept",
                    right=_CHANGE,
                    follows=("needs_nobody",),
                    from_states=("proposed",),
                    to="accepted",
                    undone_by="can't be undone, because a new change puts it back",
                    works_out=lambda ctx, record_id, values: what_it_comes_to(
                        ctx, UUID(str(record_id))
                    ),
                ),
                action(
                    "refuse",
                    "Refuse",
                    right=_CHANGE,
                    from_states=("proposed",),
                    to="refused",
                    undone_by="can't be undone, because it is proposed again",
                    reason=True,
                ),
                action(
                    "drop",
                    "No longer needed",
                    right=_CHANGE,
                    follows=("visit_over", "nothing_found"),
                    from_states=("asked",),
                    to="closed",
                    undone_by="can't be undone, because a visit opens a new one",
                ),
            ),
        ),
        sees=THROUGH_PARENT,
        parent="account_id",
        title="reference",
        plural="Changes of place",
        no_import="A change of place is proposed by a person.",
        shown=(
            shown_to(
                CUSTOMER,
                fields=(
                    "reference",
                    "address_id",
                    "street",
                    "house_number",
                    "directions",
                    "postcode",
                    "note",
                    "status",
                ),
                account="account_id",
                creates=(
                    "address_id",
                    "street",
                    "house_number",
                    "directions",
                    "postcode",
                    "note",
                ),
                needs="requests",
                acting={"create": "requests"},
                # the notes of staff and of a technician stay with staff
                only={"source": (CUSTOMER_SOURCE,)},
                switches={"Customers propose a change of their place": ("create",)},
            ),
            # a technician sees the visit's number while it is theirs to say,
            # never the customer's address from here
            shown_to(
                INSTALLER,
                fields=("reference", "status"),
                account="holder_party_id",
                actions=("propose",),
                only={"status": ("asked",)},
            ),
            # our own technician says it without a right, during their visit
            shown_to(
                STAFF,
                fields=("reference", "status"),
                account="holder_party_id",
                actions=("propose",),
                only={"status": ("asked",)},
            ),
        ),
    )
    __table_args__ = (
        sa.Index("ix_customer_place_changes_account", "tenant_id", "account_id"),
        sa.Index("ix_customer_place_changes_visit", "tenant_id", "visit_id"),
        {"schema": SCHEMA},
    )

    account_id: Mapped[UUID] = link("customer", "Customer", uses=_GIVEN | Use.FILTER)
    address_id: Mapped[UUID] = link("address", "Address", uses=_GIVEN)
    #: The visit's number, or whose word it is.
    reference: Mapped[str] = text("From", 80, uses=_SHOWN | Use.SEARCH)
    source: Mapped[str] = text("Source", 16, uses=_SHOWN | Use.FILTER)
    street: Mapped[str | None] = text("Street", 200, uses=_GIVEN)
    house_number: Mapped[str | None] = text("House number", 40, uses=_GIVEN)
    label: Mapped[str | None] = text("Label", 80, uses=_SHOWN)
    directions: Mapped[str | None] = text("Directions", 400, uses=_GIVEN)
    postcode: Mapped[str | None] = text("Postcode", 20, uses=_GIVEN)
    note: Mapped[str | None] = text("Note", 400, uses=_GIVEN)
    status: Mapped[str] = choice(
        "Status", PlaceState, default=PlaceState.PROPOSED, uses=_SHOWN | Use.FILTER
    )
    decided_at: Mapped[datetime | None] = moment("Decided", uses=_SHOWN)
    refused_why: Mapped[str | None] = text("Why refused", 500, uses=_SHOWN)
    #: Staff's form may move the area; no other source does.
    area_id: Mapped[UUID | None] = mapped_column(sa.Uuid(), nullable=True)
    #: Read in the preview only, as the pin of an address is never listed.
    latitude: Mapped[Decimal | None] = mapped_column(sa.Numeric(9, 6))
    longitude: Mapped[Decimal | None] = mapped_column(sa.Numeric(9, 6))
    unpin: Mapped[bool] = flag("Take the pin away", False, uses=Use.PAGE)
    #: A looked-up point that is not the house: it is moved before "Accept".
    rough: Mapped[bool] = flag("Only a street or town", False, uses=_SHOWN)
    holder_party_id: Mapped[UUID | None] = link_outside(
        "kernel",
        "party",
        "Technician",
        prerequisite="party_person_catalog.v1",
        uses=_SHOWN,
    )
    visit_id: Mapped[UUID | None] = mapped_column(sa.Uuid(), nullable=True)
    proposed_by: Mapped[UUID | None] = mapped_column(sa.Uuid(), nullable=True)
    decided_by: Mapped[UUID | None] = mapped_column(sa.Uuid(), nullable=True)


# a merge of two technicians takes what they were asked to say along
says(
    CustomerPlaceChange.holder_party_id,
    moves("change of place to say", "status = 'asked'"),
)

_GONE: Final = T("customers.place_change.not_found", "Not found")
_NOTHING: Final = T("customers.place_change.nothing", "Nothing was changed")
_NOT_A_POINT: Final = T(
    "customers.place_change.not_a_point", "That is not a point on the map"
)
_NOT_NOW: Final = T(
    "customers.place_change.not_on_visit", "This is possible during your visit only"
)
_CLOSED_ADDRESS: Final = T(
    "customers.place_change.closed", "A closed address is not changed"
)
ROUGH_WORDS: Final = (
    "Only a street or town centre was found, not the house. Move the point first"
)
_ROUGH: Final = T("customers.place_change.rough", ROUGH_WORDS)
_REFUSALS: Final = (
    _GONE,
    _NOTHING,
    _NOT_A_POINT,
    _NOT_NOW,
    _CLOSED_ADDRESS,
    _ROUGH,
)


def map_point(said: str) -> tuple[Decimal, Decimal] | tuple[None, None]:
    """``"6.5244, 3.3792"`` as a phone's map copies it; empty is no point."""
    if not said.strip():
        return None, None
    try:
        latitude, longitude = (Decimal(part) for part in said.replace(",", " ").split())
        addresses.check_pin(latitude, longitude)
    except (ValueError, InvalidOperation, Conflict):
        raise ActionRefused(_NOT_A_POINT) from None
    return latitude, longitude


def metres(first: tuple[Decimal, Decimal], second: tuple[Decimal, Decimal]) -> int:
    lat1, lon1, lat2, lon2 = (radians(float(x)) for x in (*first, *second))
    a = (
        sin((lat2 - lat1) / 2) ** 2
        + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    )
    return round(2 * 6_371_000 * asin(sqrt(a)))


def _address(db: Session, tenant_id: UUID, address_id: Any) -> CustomerAddress:
    row = db.get(CustomerAddress, address_id) if address_id else None
    if row is None or row.tenant_id != tenant_id:
        raise ActionRefused(_GONE)
    return row


def _row(ctx: ListContext, record_id: UUID) -> CustomerPlaceChange:
    row = ctx.db.scalar(
        sa.select(CustomerPlaceChange)
        .where(
            CustomerPlaceChange.tenant_id == ctx.tenant_id,
            CustomerPlaceChange.id == record_id,
        )
        .with_for_update()
    )
    if row is None:
        raise ActionRefused(_GONE)
    return row


def _apply(db: Session, tenant_id: UUID, actor: UUID, row: CustomerPlaceChange) -> None:
    address = _address(db, tenant_id, row.address_id)
    if not address.in_use:
        raise ActionRefused(_CLOSED_ADDRESS)
    scope = TenantScope(tenant_id)
    given = {name: getattr(row, name) for name in _TEXTS}
    try:
        if row.area_id or any(value is not None for value in given.values()):
            now = {name: getattr(address, name) for name in _TEXTS}
            now |= {name: v for name, v in given.items() if v is not None}
            addresses.change_address(
                db,
                scope=scope,
                actor=actor,
                address_id=address.id,
                values=addresses.AddressValues(
                    area_id=row.area_id or address.area_id, **now
                ),
            )
        if row.unpin or row.latitude is not None:
            addresses.set_pin(
                db,
                scope=scope,
                actor=actor,
                address_id=address.id,
                latitude=None if row.unpin else row.latitude,
                longitude=None if row.unpin else row.longitude,
            )
    except (Conflict, NotFound) as refused:
        raise ActionRefused(str(refused)) from None


def _arrive(db: Session, row: CustomerPlaceChange, actor: UUID) -> None:
    """A proposal that needs nobody applies at once and says so."""
    if not waits(db, row.tenant_id, row.source):
        _apply(db, row.tenant_id, actor, row)
        from dotmac_customers.manifest import module  # it imports this file

        with acting(db, module, CustomerPlaceChange, "accept", cause="needs_nobody"):
            row.status = PlaceState.ACCEPTED
            row.decided_at, row.decided_by = datetime.now(UTC), actor
    db.flush()


def propose_by_staff(
    db: Session,
    tenant_id: UUID,
    actor: UUID,
    address_id: UUID,
    **changed: Any,
) -> UUID | None:
    """What the staff form would have written, kept until a person accepts it.
    Only what differs is kept; ``""`` empties a field. ``None``: no difference."""
    address = _address(db, tenant_id, address_id)
    pin = ("latitude", "longitude")
    differs = {
        name: value
        for name, value in changed.items()
        if name not in ("unpin", *pin)
        and (value or None) != (getattr(address, name) or None)
    }
    # the pin is one thing: both figures are kept, or neither
    if changed.get("unpin"):
        if address.latitude is not None:
            differs["unpin"] = True
    elif any(n in changed and changed[n] != getattr(address, n) for n in pin):
        differs |= {name: changed.get(name) for name in pin}
    if not differs:
        return None
    row = CustomerPlaceChange(
        id=uuid4(),
        tenant_id=tenant_id,
        account_id=address.account_id,
        address_id=address.id,
        reference="Staff",
        source=STAFF_SOURCE,
        status=PlaceState.PROPOSED,
        proposed_by=actor,
        **{k: ("" if v is None else v) for k, v in differs.items()},
    )
    db.add(row)
    db.flush()
    return row.id


def _address_of(db: Session, tenant_id: UUID, party_id: UUID) -> CustomerAddress | None:
    """The one address a visit for this customer can be about; where that isn't
    certain, none."""
    accounts = list(
        db.scalars(
            sa.select(CustomerAccount.id)
            .where(
                CustomerAccount.tenant_id == tenant_id,
                CustomerAccount.party_id == party_id,
            )
            .limit(2)
        )
    )
    if len(accounts) != 1:
        return None
    rows = list(
        db.scalars(
            sa.select(CustomerAddress).where(
                CustomerAddress.tenant_id == tenant_id,
                CustomerAddress.account_id == accounts[0],
                CustomerAddress.in_use.is_(True),
            )
        )
    )
    main = [row for row in rows if row.main and row.use_code == "service"]
    found = main or rows
    return found[0] if len(found) == 1 else None


def _asking(db: Session, tenant_id: UUID, visit_id: UUID) -> list[CustomerPlaceChange]:
    return list(
        db.scalars(
            sa.select(CustomerPlaceChange).where(
                CustomerPlaceChange.tenant_id == tenant_id,
                CustomerPlaceChange.visit_id == visit_id,
                CustomerPlaceChange.status == PlaceState.ASKED,
            )
        )
    )


def open_place_request(
    db: Session,
    tenant_id: UUID,
    *,
    party_id: UUID,
    visit_id: UUID,
    reference: str,
    holder: UUID,
) -> None:
    """Keep a request open for ``holder`` to say what is wrong with this
    customer's place during a visit. Asks no right: the caller follows the
    visit, and the visit's own gate is asked here. Nothing is made where the
    gate says no, where one already stands for this visit and holder, or where
    the one address isn't certain. Commits nothing."""
    if not _gate(db, tenant_id, visit_id, holder) or any(
        row.holder_party_id == holder for row in _asking(db, tenant_id, visit_id)
    ):
        return
    address = _address_of(db, tenant_id, party_id)
    if address is None:
        return
    db.add(
        CustomerPlaceChange(
            id=uuid4(),
            tenant_id=tenant_id,
            account_id=address.account_id,
            address_id=address.id,
            reference=reference,
            source=TECHNICIAN_SOURCE,
            status=PlaceState.ASKED,
            holder_party_id=holder,
            visit_id=visit_id,
        )
    )
    db.flush()


def close_place_requests(
    db: Session, tenant_id: UUID, visit_id: UUID, *, keep_holder: UUID | None
) -> None:
    """Drop the open requests of a visit that ``keep_holder`` doesn't hold.
    ``None`` drops all of them: the visit ended, or nobody is on it. Asks no
    right and no gate: it also runs while the link is off. Commits nothing."""
    from dotmac_customers.manifest import module  # it imports this file

    for found in _asking(db, tenant_id, visit_id):
        row: CustomerPlaceChange = found
        if keep_holder is None or row.holder_party_id != keep_holder:
            with acting(db, module, CustomerPlaceChange, "drop", cause="visit_over"):
                row.status = PlaceState.CLOSED
    db.flush()


def _said(values: Mapping[str, Any], name: str) -> str | None:
    return str(values.get(name) or "").strip() or None


def _make(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """A customer's own, in their portal, or staff noting what they were told."""
    address = _address(ctx.db, ctx.tenant_id, values.get("address_id"))
    if str(address.account_id) != str(values.get("account_id")):
        raise ActionRefused(_GONE)
    source = CUSTOMER_SOURCE if ctx.audience == CUSTOMER else STAFF_SOURCE
    names = ("street", "house_number", "directions", "postcode")
    said = {name: _said(values, name) for name in names}
    note = _said(values, "note")
    if not note and not any(said.values()):
        raise ActionRefused(_NOTHING)
    row = CustomerPlaceChange(
        id=record_id,
        tenant_id=ctx.tenant_id,
        account_id=address.account_id,
        address_id=address.id,
        reference="Customer" if source == CUSTOMER_SOURCE else "Staff",
        source=source,
        status=PlaceState.PROPOSED,
        proposed_by=UUID(ctx.actor_id),
        note=note,
        **said,
    )
    ctx.db.add(row)
    ctx.db.flush()
    # a note alone changes nothing by itself: a person reads it
    if any(said.values()):
        _arrive(ctx.db, row, UUID(ctx.actor_id))
    return record_id


def _gate(db: Session, tenant_id: UUID, visit_id: UUID, person: UUID) -> bool:
    """Whether the visit is running and this person is the one on it, as
    whoever keeps visits says; no gate: no."""
    try:
        entries: Any = active_contributions(VISIT_GATE_POINT)
    except ContributionError:
        return False
    return any(entry.target(db, tenant_id, visit_id, person) for entry in entries)


def _on_visit(ctx: ListContext, row: CustomerPlaceChange) -> bool:
    person = UUID(ctx.actor_id)
    return row.holder_party_id == person and _gate(
        ctx.db, ctx.tenant_id, row.visit_id, person
    )


def _done(ctx: ListContext, row: CustomerPlaceChange) -> Answer:
    return Answer(DONE, row.id, ctx.actor_id, datetime.now(UTC), str(row.status))


def _propose(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Any,
    reason: str = "",
    day: Any = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    row: CustomerPlaceChange = _row(ctx, record_id)
    if row.status != PlaceState.ASKED or not _on_visit(ctx, row):
        raise ActionRefused(_NOT_NOW)
    given = values or {}
    latitude, longitude = map_point(str(given.get("map_point") or ""))
    row.street = _said(given, "road")
    row.house_number = _said(given, "number_on_road")
    row.directions = _said(given, "how_to_find")
    row.postcode = _said(given, "post_code")
    row.note = _said(given, "remarks")
    row.latitude, row.longitude = latitude, longitude
    changes = (row.street, row.house_number, row.directions, row.postcode, latitude)
    if not row.note and all(value is None for value in changes):
        raise ActionRefused(_NOTHING)
    from dotmac_customers.manifest import module  # it imports this file

    with acting(ctx.db, module, CustomerPlaceChange, "propose", cause="said_on_visit"):
        row.status = PlaceState.PROPOSED
        row.proposed_by = UUID(ctx.actor_id)
    # said without the right to change customers: somebody confirms it, always
    if ctx.audience != OWN and any(value is not None for value in changes):
        _arrive(ctx.db, row, UUID(ctx.actor_id))
    ctx.db.flush()
    return _done(ctx, row)


def _deciding(ctx: ListContext, record_id: UUID) -> CustomerPlaceChange:
    row = _row(ctx, record_id)
    if ctx.audience != "staff" or not ctx.can(_CHANGE):
        raise ActionRefused(_GONE)
    if row.status != PlaceState.PROPOSED:
        raise ActionRefused(_GONE)
    return row


def _move_point(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Any,
    reason: str = "",
    day: Any = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    """A person puts a rough point on the house."""
    row = _deciding(ctx, record_id)
    latitude, longitude = map_point(str((values or {}).get("map_point") or ""))
    if latitude is None:
        raise ActionRefused(_NOT_A_POINT)
    if not row.rough or (latitude, longitude) == (row.latitude, row.longitude):
        raise ActionRefused(_NOTHING)
    row.latitude, row.longitude, row.rough = latitude, longitude, False
    row.note = "Point moved by a person"
    ctx.db.flush()
    return _done(ctx, row)


def _accept(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Any,
    reason: str = "",
    day: Any = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    row = _deciding(ctx, record_id)
    if row.rough:
        raise ActionRefused(_ROUGH)
    # still what was shown? Carried by this function, so asked here
    confirm_worked("accept", str(record_id))
    _apply(ctx.db, ctx.tenant_id, UUID(ctx.actor_id), row)
    row.status = PlaceState.ACCEPTED
    row.decided_at, row.decided_by = datetime.now(UTC), UUID(ctx.actor_id)
    ctx.db.flush()
    return _done(ctx, row)


def _refuse(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Any,
    reason: str = "",
    day: Any = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    row = _deciding(ctx, record_id)
    if not reason.strip():
        raise ActionRefused(_NOTHING)
    row.status = PlaceState.REFUSED
    row.refused_why = reason.strip()[:500]
    row.decided_at, row.decided_by = datetime.now(UTC), UUID(ctx.actor_id)
    ctx.db.flush()
    return _done(ctx, row)


def _hangs(ctx: ListContext, account_id: UUID, address_id: UUID) -> list[str]:
    try:
        entries: Any = active_contributions(HANGS_POINT)
    except ContributionError:
        return []
    return [
        line
        for entry in entries
        # who may not read them is told nothing, not even how many
        if ctx.can(entry.target.right)
        for line in entry.target.lines(ctx.db, ctx.tenant_id, account_id, address_id)
    ]


def _coverage(ctx: ListContext, row: CustomerPlaceChange) -> str:
    try:
        entries: Any = active_contributions(points.COVERAGE_POINT)
    except ContributionError:
        return ""
    if not entries or row.latitude is None:
        return ""
    return str(
        entries[0].target.answer(
            ctx.db, TenantScope(ctx.tenant_id), row.latitude, row.longitude
        )
    )


def what_it_comes_to(ctx: ListContext, record_id: UUID) -> Worked:
    """Shown before "Accept": old and new, and what stands on the place. Reads
    only."""
    row = ctx.db.get(CustomerPlaceChange, record_id)
    if row is None or row.tenant_id != ctx.tenant_id or not ctx.can(_CHANGE):
        raise ActionRefused(_GONE)
    address = _address(ctx.db, ctx.tenant_id, row.address_id)
    out: list[tuple[str, str, str]] = []
    if row.rough:
        out.append(("before this can be accepted", "", ROUGH_WORDS))
    for name in _TEXTS:
        value = getattr(row, name)
        if value is not None:
            out.append((_NAMES[name], str(getattr(address, name) or ""), value))
    if row.area_id:
        scope = TenantScope(ctx.tenant_id)
        old, new = (
            ", ".join(addresses.area_path(ctx.db, scope=scope, area_id=area))
            for area in (address.area_id, row.area_id)
        )
        out.append(("area", old, new))
    pin = None
    if address.latitude is not None and address.longitude is not None:
        pin = (address.latitude, address.longitude)
    now = "" if pin is None else f"{pin[0]}, {pin[1]}"
    if row.unpin:
        out.append(("map position", now, ""))
    elif row.latitude is not None and row.longitude is not None:
        new_pin = (row.latitude, row.longitude)
        out.append(("map position", now, f"{new_pin[0]}, {new_pin[1]}"))
        if pin is not None:
            moved = metres(pin, new_pin)
            far = resolve_value(
                ctx.db, FAR_METRES.domain, FAR_METRES.key, tenant_id=ctx.tenant_id
            )
            if moved > int(FAR_METRES.default if far is None else far):
                out.append(("the pin moves far (metres)", "", str(moved)))
        if answer := _coverage(ctx, row):
            out.append(("coverage at the new position", "", answer))
    out += [
        ("on this place", line, "stays as it is")
        for line in _hangs(ctx, row.account_id, row.address_id)
    ]
    return Worked(columns=("What", "Now", "Proposed"), rows=tuple(out))


def _hang_rights() -> list[str]:
    """What the preview asks about: a page carries only the rights named."""
    try:
        entries: Any = active_contributions(HANGS_POINT)
    except ContributionError:
        return []
    return [entry.target.right for entry in entries]


RESOURCES: Final = (
    resource(
        cast(Any, CustomerPlaceChange),
        create=_make,
        sent_by=_make,
        asks_rights=_hang_rights,
        changes=False,
        refusals=_REFUSALS,
        # the customer's page lists by this
        filter_words=(
            FilterSpec(
                "account_id",
                T("customers.place_change.filter.customer", "Customer"),
                common=False,
                record="customer",
            ),
        ),
    ),
)


def wire() -> None:
    record_actions.carried_by(
        CustomerPlaceChange,
        "propose",
        _propose,
        audiences=(INSTALLER, OWN),
        moves_value=False,
    )
    record_actions.carried_by(
        CustomerPlaceChange, "move_point", _move_point, moves_value=False, inside=True
    )
    # inside: the road asks the right and from where, locks, and compares what
    # was shown before the press
    for code, run in (("accept", _accept), ("refuse", _refuse)):
        record_actions.carried_by(
            CustomerPlaceChange, code, run, moves_value=False, inside=True
        )


# Ids that are no key in the database, and what each one is.
for _model, _column, _word in (
    (
        CustomerPlaceChange,
        "area_id",
        reference(
            "New area",
            why="The area the correction proposes; empty leaves the area as it is.",
        ),
    ),
    (
        CustomerPlaceChange,
        "visit_id",
        reference(
            "Visit",
            why=(
                "The visit the correction was proposed on, where it came from one. "
                "Who may answer is asked by it, and what is still open is closed "
                "with the visit."
            ),
        ),
    ),
    (
        CustomerPlaceChange,
        "proposed_by",
        reference(
            "Proposed by",
            why=(
                "Who proposed the correction; it counts towards one person's "
                "address lookups in an hour."
            ),
        ),
    ),
    (
        CustomerPlaceChange,
        "decided_by",
        reference(
            "Decided by",
            why="Who accepted or refused it; the proposer's id when it needed nobody.",
        ),
    ),
):
    _model.__table__.c[_column].info.update(_word.column.info)

__all__ = [
    "HANGS_POINT",
    "RESOURCES",
    "VISIT_GATE_POINT",
    "WAITS",
    "CustomerPlaceChange",
    "PlaceHangs",
    "PlaceState",
    "close_place_requests",
    "map_point",
    "metres",
    "open_place_request",
    "propose_by_staff",
    "waits",
    "what_it_comes_to",
    "wire",
]
