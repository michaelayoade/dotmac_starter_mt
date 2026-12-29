"""What an installer records on their own visit, what is worth a look before a
visit goes out, and what a visit of each sort starts with. Stock, skills, leave
and shifts are other modules' and are asked through what the application binds."""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final, Protocol
from uuid import UUID

from dotmac_kernel.audit_record import acting
from dotmac_kernel.contributions import partner
from dotmac_kernel.display import company_day, settings_display
from dotmac_kernel.exceptions import (
    BadRequestError,
    ConflictError,
)
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party, PortalAccess
from dotmac_kernel.record_actions import Act
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_kernel.suggestions import Suggestion
from dotmac_kernel.web_surfaces import INSTALLER as INSTALLER_AUDIENCE
from sqlalchemy import func, select
from sqlalchemy.orm import Session, object_session

from dotmac_work_orders.models import VisitMaterial, WorkOrder, WorkOrderEvent
from dotmac_work_orders.moments import SENT_BACK
from dotmac_work_orders.settings import CONTRACTORS_SEE, STARTING

#: Contractors the Planner may send by hand: another module says who.
OUTSIDE_INSTALLERS_POINT: Final = "work_orders.outside_installers"


class Carried(Protocol):
    """What the place a visit takes its material from holds."""

    def find(
        self,
        db: Session,
        tenant_id: UUID,
        warehouse_id: UUID,
        code: str,
        quantity: Decimal,
    ) -> UUID | None:
        """The item of that code, where the place holds that many."""
        ...

    def names(
        self, db: Session, tenant_id: UUID, items: Sequence[UUID]
    ) -> Mapping[UUID, str]: ...

    def place_of(self, db: Session, tenant_id: UUID, installer: UUID) -> UUID | None:
        """The stock place that names this installer."""
        ...


@dataclass(frozen=True)
class Place:
    """Where a visit happens, as the service or the customer's address says."""

    address: str = ""
    notes: str = ""
    customer: UUID | None = None
    #: Latitude and longitude, where the address has them.
    point: tuple[float, float] | None = None


#: ``(db, visit) -> Place``; bound by the application.
_PLACE: list[Callable[[Session, WorkOrder], Place]] = []


def bind_place(port: Callable[[Session, WorkOrder], Place] | None) -> None:
    _PLACE[:] = [] if port is None else [port]


def fill_place(db: Session, row: WorkOrder) -> None:
    """What is empty on the visit is taken over; nothing typed is changed."""
    if not _PLACE:
        return
    found = _PLACE[0](db, row)
    row.address = row.address or found.address[:255] or None
    row.access_notes = row.access_notes or found.notes or None
    row.customer_id = row.customer_id or found.customer


def place_point(db: Session, row: WorkOrder) -> tuple[float, float] | None:
    """Where the visit is on the map; nothing where the visit names another
    address than the one that has the point."""
    if not _PLACE:
        return None
    found = _PLACE[0](db, row)
    if row.address and row.address != found.address[:255]:
        return None
    return found.point


def same_party(db: Session, row: WorkOrder) -> None:
    """A visit that names somebody else than its service would be seen and
    signed by the wrong person."""
    if not _PLACE or row.customer_id is None:
        return
    held = _PLACE[0](db, row).customer
    if held is None or held == row.customer_id:
        return
    # no names: who saves the visit may have no right to see the service's holder
    raise ConflictError(
        "The visit and its service are for two different customers. "
        "Correct the customer or the service."
    )


def from_own_place(row: WorkOrder) -> None:
    """Material comes from the installer's own stock place unless one is said."""
    db = object_session(row)
    if db is None or not _CARRIED or row.warehouse_id or row.installer_id is None:
        return
    found = _CARRIED[0].place_of(db, row.tenant_id, row.installer_id)
    row.warehouse_id = None if found is None else str(found)


def holds_own_material(row: WorkOrder) -> bool:
    """Material is recorded from what the installer carries."""
    db = object_session(row)
    if db is None or not _CARRIED or row.installer_id is None:
        return False
    own = _CARRIED[0].place_of(db, row.tenant_id, row.installer_id)
    theirs = own is not None and row.warehouse_id == str(own)
    # lines name no place of their own: approving books them from the visit's
    used = any(line.quantity > 0 for line in row.materials)  # not one taken back
    return (theirs or row.warehouse_id is None) and used


def give_back(row: WorkOrder) -> None:
    """A planned visit goes back to the planner with nobody chosen: it must not
    look as if somebody has it. Work that has started needs a colleague."""
    if row.status in ("in_progress", "paused"):
        raise ConflictError("Work has started: give the visit to a colleague.")
    hand_to(row, None)
    if row.status == "dispatched":  # nobody is on the way
        _to_planner(row)
        row.en_route_at = row.arrived_at = None


def _to_planner(row: WorkOrder) -> None:
    db = object_session(row)
    if db is None:  # a record on no session: nothing guards it
        row.status = "scheduled"
        return
    # imported here: the manifest stands on this file
    from dotmac_work_orders.manifest import module

    with acting(db, module, WorkOrder, "back_to_planner", cause="installer_gone"):
        row.status = "scheduled"


def hand_to(row: WorkOrder, person: UUID | None) -> None:
    """Another installer takes the visit, or none. Where material came from the last
    one's own stock place, it now comes from this one's."""
    db = object_session(row)
    before = row.installer_id
    if before == person:
        return
    if db is not None and _CARRIED and before is not None:
        own = _CARRIED[0].place_of(db, row.tenant_id, before)
        theirs = own is not None and row.warehouse_id == str(own)
        if holds_own_material(row):
            raise ConflictError(
                "Material is recorded from what this installer carries: the visit "
                "can't be handed to somebody else."
            )
        if theirs:
            row.warehouse_id = None
    row.installer_id = person
    from_own_place(row)
    if before is not None and row.status in ("scheduled", "dispatched", "paused"):
        row.accepted_at = None  # whoever takes over has not accepted it
        if _HANDED:
            _HANDED[0](row, before)


class Crew(Protocol):
    """Who can be sent, and what speaks against it."""

    def people(self, db: Session, tenant_id: UUID) -> Sequence[tuple[UUID, str]]: ...

    def against(self, db: Session, visit: WorkOrder, person: UUID) -> Sequence[str]: ...

    def loaded(
        self,
        db: Session,
        visit: WorkOrder,
        people: Sequence[UUID],
        first: datetime | None,
        last: datetime | None,
    ) -> Callable[[Any, UUID], Sequence[str]]:
        """``against`` for these people and any time from first to last, read
        once: the answer asks the database nothing."""
        ...


_HANDED: list[Callable[[WorkOrder, UUID], None]] = []


def bind_handed(port: Callable[[WorkOrder, UUID], None] | None) -> None:
    """Told whom a planned visit was taken from."""
    _HANDED[:] = [] if port is None else [port]


_CARRIED: list[Carried] = []
_CREW: list[Crew] = []


#: ``(db, tenant_id, visit_id) -> pictures added on the visit's pages``.
_PICTURES: list[Callable[[Session, UUID, UUID], int]] = []


def bind_pictures(count: Callable[[Session, UUID, UUID], int] | None) -> None:
    _PICTURES[:] = [] if count is None else [count]


def pictures_on(db: Session, tenant_id: UUID, visit_id: UUID) -> int:
    return _PICTURES[0](db, tenant_id, visit_id) if _PICTURES else 0


def asked_of_installer(ctx: ListContext, row: Any) -> tuple[str, str] | None:
    """The visit's questionnaire, answered once, in the portal or by staff."""
    if not row.questionnaire:
        return None
    return row.questionnaire, subject_of(row.id)


def you_earn(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    """The reader's own amount: only where they are the visit's installer."""
    rows = db.execute(
        select(
            WorkOrder.id, WorkOrder.earning_currency, WorkOrder.earning_amount
        ).where(
            WorkOrder.tenant_id == scope.tenant_id,
            WorkOrder.id.in_(ids),
            WorkOrder.installer_id == viewer.person_id,
            WorkOrder.earning_amount.is_not(None),
        )
    ).all()
    return {visit: f"{currency} {amount:,}" for visit, currency, amount in rows}


def subject_of(visit_id: UUID) -> str:
    """What an answered questionnaire of a visit names as its subject."""
    return f"work_orders.visit:{visit_id}"


def bind_carried(port: Carried | None) -> None:
    _CARRIED[:] = [] if port is None else [port]


def crew() -> Crew | None:
    return _CREW[0] if _CREW else None


def bind_crew(port: Crew | None) -> None:
    _CREW[:] = [] if port is None else [port]


def record_material(row: WorkOrder, act: Act) -> None:
    """One material line, by the code on the box. No price is shown or taken;
    stock is booked when staff approve the visit, as for any line."""
    db = object_session(row)
    assert db is not None
    from_own_place(row)
    try:
        source = UUID(row.warehouse_id or "")
    except ValueError:
        raise ConflictError("Nothing is carried for this visit: ask staff.") from None
    if not _CARRIED:
        raise ConflictError("Stock is not installed: material cannot be recorded.")
    code = str(act.values.get("item_code") or "").strip()
    quantity = Decimal(str(act.values.get("quantity") or 0))
    if quantity <= 0:
        raise BadRequestError("Say how many.")
    # what this visit already lists is not carried a second time
    item = _CARRIED[0].find(db, row.tenant_id, source, code, quantity)
    if item is not None:
        listed = db.scalar(
            select(func.sum(VisitMaterial.quantity)).where(
                VisitMaterial.tenant_id == row.tenant_id,
                VisitMaterial.work_order_id == row.id,
                VisitMaterial.item_id == str(item),
            )
        )
        if listed:
            item = _CARRIED[0].find(
                db, row.tenant_id, source, code, quantity + Decimal(listed)
            )
    if item is None:
        raise ConflictError("That is not in what you carry, or not that many.")
    last = db.scalar(
        select(func.max(VisitMaterial.line)).where(
            VisitMaterial.tenant_id == row.tenant_id,
            VisitMaterial.work_order_id == row.id,
        )
    )
    db.add(
        VisitMaterial(
            tenant_id=row.tenant_id,
            work_order_id=row.id,
            line=(last or 0) + 1,
            item_id=str(item),
            quantity=quantity,
            serial_numbers=str(act.values.get("serial_numbers") or "").strip() or None,
        )
    )
    db.flush()


def take_back(row: WorkOrder, act: Act) -> None:
    """Material recorded and not used after all. Nothing has left stock before
    staff approve the visit, so the line is lowered and kept."""
    db = object_session(row)
    assert db is not None
    number = str(act.values.get("material") or "")
    line = db.scalar(
        select(VisitMaterial).where(
            VisitMaterial.tenant_id == row.tenant_id,
            VisitMaterial.work_order_id == row.id,
            VisitMaterial.line == (int(number) if number.isdigit() else 0),
            VisitMaterial.quantity > 0,
        )
    )
    if line is None:
        raise ConflictError("There is no such material on this visit.")
    said = act.values.get("how_many")
    back = line.quantity if said in (None, "") else Decimal(str(said))
    if not 0 < back <= line.quantity:
        raise BadRequestError("Say how many of those recorded.")
    if line.serial_numbers and back != line.quantity:
        raise ConflictError(
            "A line with serial numbers is taken back whole; record what stays."
        )
    line.quantity -= back
    db.flush()


def taken_lines(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    """The visit's material that can still be taken back."""
    lines = ctx.db.scalars(
        select(VisitMaterial)
        .where(
            VisitMaterial.tenant_id == ctx.tenant_id,
            VisitMaterial.work_order_id == record_id,
            VisitMaterial.quantity > 0,
        )
        .order_by(VisitMaterial.line)
    ).all()
    names = _names(ctx.db, ctx.tenant_id, lines)
    return [Suggestion(str(line.line), _said(line, names), "") for line in lines]


def _names(
    db: Session, tenant_id: UUID, lines: Sequence[VisitMaterial]
) -> Mapping[UUID, str]:
    wanted = [UUID(line.item_id) for line in lines if _is_id(line.item_id)]
    return _CARRIED[0].names(db, tenant_id, wanted) if _CARRIED else {}


def _said(line: VisitMaterial, names: Mapping[UUID, str]) -> str:
    name = names.get(UUID(line.item_id)) if _is_id(line.item_id) else None
    said = f"{line.quantity.normalize():f} x {name or line.item_id}"
    if line.serial_numbers:
        said += f" ({line.serial_numbers})"
    return said


def sign_off(row: WorkOrder, act: Act, now: datetime) -> None:
    """The name of who signs and their yes, on the screen in front of them."""
    name = str(act.values.get("signer") or "").strip()
    _not_answered_by_customer(row)
    if row.signoff == "signed":
        raise ConflictError("It is signed already.")
    if not name or act.values.get("agrees") not in (True, "true", "on", "1", "yes"):
        raise BadRequestError("Take their name and their confirmation.")
    row.signoff, row.signed_name, row.signed_at = "signed", name[:120], now
    row.signoff_reason, row.signoff_by = None, "typed_in"


def refused_to_sign(row: WorkOrder, act: Act, now: datetime) -> None:
    _not_answered_by_customer(row)
    if row.signoff == "signed":
        raise ConflictError("It is signed already.")
    row.signoff, row.signed_name, row.signed_at = "refused", None, now
    row.signoff_reason = act.reason.strip()[:255]
    row.signoff_by = "typed_in"


def _not_answered_by_customer(row: WorkOrder) -> None:
    if row.signoff_by == "customer_portal":
        raise ConflictError("The customer answered in their own portal.")


def customer_answers(row: WorkOrder, act: Act, now: datetime, agrees: bool) -> None:
    """Their own answer stands over a typed one. A "no" may later become a
    "yes"; a "yes" stays."""
    if row.signoff_by == "customer_portal" and (row.signoff == "signed" or not agrees):
        raise ConflictError("You have answered already.")
    reason = act.reason.strip()
    if not agrees and not reason:
        raise BadRequestError("Say what you do not agree with.")
    row.signoff = "signed" if agrees else "refused"
    row.signed_name, row.signed_at = None, now
    row.signoff_reason = None if agrees else reason[:255]
    row.signoff_by = "customer_portal"


def material_used(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    lines = db.scalars(
        select(VisitMaterial)
        .where(
            VisitMaterial.tenant_id == scope.tenant_id,
            VisitMaterial.work_order_id.in_(ids),
            VisitMaterial.quantity > 0,
        )
        .order_by(VisitMaterial.work_order_id, VisitMaterial.line)
    ).all()
    if not lines:
        return {}
    names = _names(db, scope.tenant_id, lines)
    out: dict[UUID, list[str]] = {}
    for line in lines:
        out.setdefault(line.work_order_id, []).append(_said(line, names))
    return {visit: "; ".join(said) for visit, said in out.items()}


def times_sent_back(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, int]:
    """A figure of the visit's quality; it is nobody's score."""
    rows = db.execute(
        select(WorkOrderEvent.work_order_id, func.count())
        .where(
            WorkOrderEvent.tenant_id == scope.tenant_id,
            WorkOrderEvent.work_order_id.in_(ids),
            WorkOrderEvent.event == SENT_BACK,
        )
        .group_by(WorkOrderEvent.work_order_id)
    ).all()
    return dict(rows)


def _is_id(value: str) -> bool:
    try:
        UUID(value)
    except ValueError:
        return False
    return True


#: ``(db, tenant_id, viewer, person) -> the viewer leads that person's team``.
_LEADS: list[Callable[[Session, UUID, UUID, UUID], bool]] = []


def bind_leads(port: Callable[[Session, UUID, UUID, UUID], bool] | None) -> None:
    """Unbound, nobody leads anybody."""
    _LEADS[:] = [] if port is None else [port]


def _pressed(db: Any, scope: Any, ids: Any, viewer: Any, what: str) -> dict[UUID, str]:
    """The latest press of each visit: the presser's and their lead's to see;
    staff see every one."""
    rows = db.scalars(
        select(WorkOrderEvent)
        .where(
            WorkOrderEvent.tenant_id == scope.tenant_id,
            WorkOrderEvent.work_order_id.in_(ids),
            WorkOrderEvent.event == what,
        )
        .order_by(WorkOrderEvent.occurred_at)
    )
    latest = {row.work_order_id: row for row in rows}
    zone = settings_display(db, scope.tenant_id).timezone
    out = {}
    for visit, row in latest.items():
        if viewer.audience == INSTALLER_AUDIENCE and row.actor_id != viewer.person_id:
            if not (
                _LEADS
                and _LEADS[0](db, scope.tenant_id, viewer.person_id, row.actor_id)
            ):
                continue
        at = row.occurred_at
        at = at if at.tzinfo else at.replace(tzinfo=UTC)
        out[visit] = f"{at.astimezone(zone):%Y-%m-%d %H:%M}"
    return out


def press_arrived(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    return _pressed(db, scope, ids, viewer, "arrived")


def press_left(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    return _pressed(db, scope, ids, viewer, "left")


def hours(seconds: int) -> str:
    minutes = seconds // 60
    return f"{minutes // 60} h {minutes % 60:02d} min"


def time_worked(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    """Pauses stay out; a visit being worked counts up to now."""
    rows = db.execute(
        select(
            WorkOrder.id, WorkOrder.total_active_seconds, WorkOrder.resumed_at
        ).where(WorkOrder.tenant_id == scope.tenant_id, WorkOrder.id.in_(ids))
    ).all()
    now = datetime.now(UTC)
    out = {}
    for visit, seconds, resumed in rows:
        total = seconds or 0
        if resumed is not None:
            since = resumed if resumed.tzinfo else resumed.replace(tzinfo=UTC)
            total += max(0, int((now - since).total_seconds()))
        if total:
            out[visit] = hours(total)
    return out


class OutsideInstallers(Protocol):
    """Contractors, who have no leave, shift or calendar here: only a person
    planning or moving a visit is offered them, never the rules or a customer."""

    def people(
        self, db: Session, tenant_id: UUID, day: date
    ) -> Sequence[tuple[UUID, str, str]]:
        """``(person, name, supplier or "")`` who may be planned for that day."""
        ...

    def why_not(self, db: Session, tenant_id: UUID, person: UUID, day: date) -> str:
        """What speaks against a contractor already planned, or ""."""
        ...


def _day_of(db: Session, visit: WorkOrder) -> date:
    """The visit's day, today while none is planned."""
    at = visit.scheduled_start or datetime.now(UTC)
    return company_day(db, visit.tenant_id, at)


def _contractors(db: Session, visit: WorkOrder) -> list[tuple[UUID, str, str]]:
    """``(person, name, words)``; nobody while contractors don't see visits."""
    asked: OutsideInstallers | None = partner(OUTSIDE_INSTALLERS_POINT)
    if asked is None or not resolve_value(
        db, CONTRACTORS_SEE.domain, CONTRACTORS_SEE.key, tenant_id=visit.tenant_id
    ):
        return []
    return [
        (person, name, f"Contractor, {firm}" if firm else "Contractor")
        for person, name, firm in asked.people(db, visit.tenant_id, _day_of(db, visit))
    ]


def people_for(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    """Everybody who can be sent, ours first and then contractors, each with what
    speaks against it. Nobody is chosen for the person planning."""
    visit = ctx.db.get(WorkOrder, record_id)
    if visit is None or visit.tenant_id != ctx.tenant_id or not _CREW:
        return []
    crew = _CREW[0]
    people = list(crew.people(ctx.db, ctx.tenant_id))
    ours = {person for person, _ in people}
    words: dict[UUID, str] = {}
    for person, name, said_of in _contractors(ctx.db, visit):
        if person not in ours:
            words[person] = said_of
            people.append((person, name))
    start = visit.scheduled_start
    end = visit.scheduled_end
    if start is not None and end is None:
        end = start + timedelta(minutes=visit.estimated_duration_minutes or 60)
    said = crew.loaded(ctx.db, visit, [person for person, _ in people], start, end)
    # a suggestion is not told the time being typed: it says which it judged
    of = "" if start is None else "At the time planned now: "
    out = []
    for person, name in people:
        found = said(visit, person)
        why = [words[person]] if person in words else []
        if found:
            why.append(of + ", ".join(found))
        out.append(Suggestion(str(person), name, ". ".join(why)))
    return out


def _contractor_sign_ins(db: Session, tenant_id: UUID) -> set[UUID]:
    """Who holds a contractor's sign-in, live or not: that is what tells a
    contractor from a colleague who left the teams."""
    return set(
        db.scalars(
            select(PortalAccess.party_id).where(
                PortalAccess.tenant_id == tenant_id,
                PortalAccess.audience == INSTALLER_AUDIENCE,
            )
        )
    )


def outside_on_visits(
    db: Session, tenant_id: UUID, ours: Collection[UUID]
) -> list[tuple[UUID, str]]:
    """Whoever is on a visit and is not one of ``ours``, by name, a contractor
    with the word. For the planning page, which gives a row only to who is on a
    card its reader sees."""
    on_one = select(WorkOrder.installer_id).where(
        WorkOrder.tenant_id == tenant_id, WorkOrder.installer_id.is_not(None)
    )
    found = db.execute(
        select(Party.id, Party.display_name)
        .where(
            Party.tenant_id == tenant_id,
            Party.id.in_(on_one),
            Party.id.not_in(ours),
        )
        .order_by(Party.display_name, Party.id)
    ).all()
    contractors = _contractor_sign_ins(db, tenant_id)
    return [
        (person, f"{name} (Contractor)" if person in contractors else name)
        for person, name in found
    ]


def before_it_goes(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    """A missing skill, leave, shift or a second visit at that time, and a
    contractor who may not do it that day: said, never a refusal."""
    if not _CREW:
        return {}
    rows = db.scalars(
        select(WorkOrder).where(
            WorkOrder.tenant_id == scope.tenant_id,
            WorkOrder.id.in_(ids),
            WorkOrder.installer_id.is_not(None),
            WorkOrder.status.in_(
                ("draft", "offered", "scheduled", "dispatched", "paused")
            ),
        )
    )
    out = {}
    outside: OutsideInstallers | None = partner(OUTSIDE_INSTALLERS_POINT)
    ours: set[UUID] | None = None
    sign_ins: set[UUID] | None = None
    for row in rows:
        said = list(_CREW[0].against(db, row, row.installer_id))
        if outside is not None:
            if ours is None:
                ours = {p for p, _ in _CREW[0].people(db, scope.tenant_id)}
            if row.installer_id not in ours:
                if why := outside.why_not(
                    db, row.tenant_id, row.installer_id, _day_of(db, row)
                ):
                    said.insert(0, why)
                if not resolve_value(
                    db,
                    CONTRACTORS_SEE.domain,
                    CONTRACTORS_SEE.key,
                    tenant_id=row.tenant_id,
                ):
                    if sign_ins is None:
                        sign_ins = _contractor_sign_ins(db, scope.tenant_id)
                    if row.installer_id in sign_ins:
                        said.insert(0, "Contractors don't see visits now")
        if said:
            out[row.id] = ", ".join(said)
    return out


def starting(db: Session, tenant_id: UUID, work_type: str | None) -> dict[str, Any]:
    """What a new visit of this sort starts with, from its setting, written as
    ``priority=high; minutes=90; photos=2; questionnaire=x; skills=a, b``."""
    spec = STARTING.get(str(work_type or ""))
    if spec is None:
        return {}
    held = str(resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id) or "")
    out: dict[str, Any] = {}
    for part in held.split(";"):
        name, _, value = (bit.strip() for bit in part.partition("="))
        if not value:
            continue
        if name == "priority":
            out["priority"] = value[:20]
        elif name == "minutes" and value.isdigit():
            out["estimated_duration_minutes"] = int(value)
        elif name == "photos" and value.isdigit():
            out["minimum_photo_count"] = int(value)
        elif name == "questionnaire":
            out["questionnaire"] = value[:80]
        elif name == "skills":
            out["skills"] = value[:255]
        elif name == "signoff" and value == "needed":
            out["customer_signoff_required"] = True
    return out


__all__ = [
    "Carried",
    "Crew",
    "bind_carried",
    "bind_crew",
    "outside_on_visits",
    "record_material",
]
