"""Making a visit, finishing it, and taking its material out of stock."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, date, datetime, timedelta
from functools import partial
from typing import Any, Final, Protocol
from uuid import NAMESPACE_OID, UUID, uuid4, uuid5

from dotmac_kernel.audit_record import acting
from dotmac_kernel.commands import (
    Answer,
    Call,
    Command,
    Ground,
    Key,
    run_together,
)
from dotmac_kernel.contributions import CommandGround, partner
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from dotmac_kernel.lists import FieldErrors, ListContext
from dotmac_kernel.record_actions import Act, asked_command
from dotmac_kernel.record_forms import questionnaire_exists, record_forms_road
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_work_orders.field import crew, fill_place, starting, subject_of
from dotmac_work_orders.lifecycle import Status
from dotmac_work_orders.models import VisitMaterial, WorkOrder, WorkOrderEvent
from dotmac_work_orders.moments import APPROVAL_TAKEN_BACK

_CAUSE = "work_orders.visit"


class StockUse(Protocol):
    def prepare(
        self,
        db: Any,
        *,
        tenant_id: UUID,
        number: str,
        warehouse_id: UUID,
        day: date,
        cause_kind: str,
        cause_id: UUID,
        lines: Sequence[Any],
        project_id: UUID | None = None,
        sold_line: UUID | None = None,
        sold_order: UUID | None = None,
    ) -> tuple[Command, Act]: ...

    def prepare_reversal(
        self,
        db: Any,
        *,
        tenant_id: UUID,
        cause_kind: str,
        cause_id: UUID,
        day: date,
        reason: str,
    ) -> tuple[Command, Act] | None: ...

    def undoing(self, cause_kind: str, cause_id: UUID) -> Any: ...

    def with_record(
        self, ctx: ListContext, own: Any, stock: Any, **said: Any
    ) -> Any: ...

    def after_reversal(
        self,
        ctx: ListContext,
        document_id: UUID,
        *,
        key: Key,
        reason: str,
        day: date,
        ground: Ground,
    ) -> None: ...


#: ``(db, tenant_id, visit, now) -> person``: the rules' choice, or nobody.
Planner = Callable[[Any, UUID, WorkOrder, datetime], "UUID | None"]
_planner: Planner | None = None
_chosen: ContextVar[UUID | None] = ContextVar("visit_chosen", default=None)
_stock: StockUse | None = None
#: ``(visit, new start, reason)``: tells the customer and the installer.
_moved: Callable[[WorkOrder, datetime, str], None] | None = None


def bind_moved(port: Callable[[WorkOrder, datetime, str], None] | None) -> None:
    global _moved
    _moved = port


def moved(row: WorkOrder, start: datetime, reason: str) -> None:
    if _moved is not None:
        _moved(row, start, reason)


#: ``(visit, reason)``: the installer's finished work was not good.
_returned: Callable[[WorkOrder, str], None] | None = None


def bind_sent_back(port: Callable[[WorkOrder, str], None] | None) -> None:
    global _returned
    _returned = port


def told_sent_back(row: WorkOrder, reason: str) -> None:
    if _returned is not None:
        _returned(row, reason)


#: ``(visit)``: a technician was given to it without a new time.
_given: Callable[[WorkOrder], None] | None = None


def bind_given(port: Callable[[WorkOrder], None] | None) -> None:
    global _given
    _given = port


def given(row: WorkOrder) -> None:
    if _given is not None:
        _given(row)


#: ``(visit, time it had)``: its order waits for money again.
_held: Callable[[WorkOrder, datetime | None], None] | None = None


def bind_held(port: Callable[[WorkOrder, datetime | None], None] | None) -> None:
    global _held
    _held = port


def told_held(row: WorkOrder, planned: datetime | None) -> None:
    if _held is not None:
        _held(row, planned)


_finished: Callable[[WorkOrder], None] | None = None
_disputed: Callable[[WorkOrder], None] | None = None


def bind_answers(
    finished_port: Callable[[WorkOrder], None] | None,
    disputed_port: Callable[[WorkOrder], None] | None,
) -> None:
    global _finished, _disputed
    _finished, _disputed = finished_port, disputed_port


def finished(row: WorkOrder) -> None:
    if _finished is not None:
        _finished(row)


_choose: Callable[[WorkOrder], None] | None = None


_booked: Callable[[WorkOrder], None] | None = None


def bind_booked(port: Callable[[WorkOrder], None] | None) -> None:
    global _booked
    _booked = port


def booked(row: WorkOrder) -> None:
    if _booked is not None:
        _booked(row)


def bind_choose(port: Callable[[WorkOrder], None] | None) -> None:
    global _choose
    _choose = port


def asked_to_choose(row: WorkOrder) -> None:
    if _choose is not None:
        _choose(row)


def disputed(row: WorkOrder) -> None:
    if _disputed is not None:
        _disputed(row)


#: ``(db, tenant_id, sales order line) -> its order``; the application binds it.
_order_of_line: Callable[[Session, UUID, UUID], UUID | None] | None = None


def bind_order_of_line(
    port: Callable[[Session, UUID, UUID], UUID | None] | None,
) -> None:
    global _order_of_line
    _order_of_line = port


def _order_of(db: Session, row: WorkOrder) -> UUID | None:
    if row.order_id is not None or row.sold_line_id is None:
        return row.order_id
    if _order_of_line is None:
        return None
    return _order_of_line(db, row.tenant_id, row.sold_line_id)


def bind_stock(port: StockUse | None) -> None:
    global _stock
    _stock = port


def bind_planner(port: Planner | None) -> None:
    global _planner
    _planner = port


def planned_person(db: Any, row: WorkOrder, now: datetime) -> UUID | None:
    """Whom the planning rules would send then, unless something speaks against
    it."""
    if _planner is None:
        return None
    person = _planner(db, row.tenant_id, row, now)
    against = None if person is None else crew()
    if person is None or (against is not None and against.against(db, row, person)):
        return None
    return person


def chosen() -> UUID | None:
    return _chosen.get()


#: Why each person the rules looked at could not go, for the refusal.
_passed: ContextVar[list[str] | None] = ContextVar("visit_passed_over", default=None)


def nobody_because(reasons: list[str]) -> None:
    held = _passed.get()
    if held is not None:
        held.extend(reasons)


def assign_by_rules(actions: Mapping[str, Command]) -> Callable[..., Answer]:
    """The planning rules choose, unless a person already has: a person's
    choice is never replaced."""

    def run(
        ctx: ListContext,
        visit_id: UUID,
        *,
        key: Key,
        reason: str = "",
        day: date | None = None,
        values: Mapping[str, Any] | None = None,
    ) -> Answer:
        # the right before anything is read or decided
        if not ctx.can(actions["assign"].permission):
            raise ForbiddenError("You do not have the right to do this.")
        row = _visit(ctx, visit_id)
        if row.installer_id is not None:
            raise ConflictError("A person is chosen already.")
        if _planner is None:
            raise ConflictError("No planning rules are installed.")
        reasons: list[str] = []
        said = _passed.set(reasons)
        try:
            person = _planner(ctx.db, ctx.tenant_id, row, ctx.now)
        finally:
            _passed.reset(said)
        if person is None:
            raise ConflictError(
                " ".join(["No rule chose anyone.", "; ".join(reasons)]).strip()
            )
        speaks = crew()
        if speaks is not None and (why := speaks.against(ctx.db, row, person)):
            raise ConflictError(f"The one the rules chose cannot go: {', '.join(why)}.")
        token = _chosen.set(person)
        try:
            return run_together(ctx, [(actions["assign"], Act(visit_id), key)])[0]
        finally:
            _chosen.reset(token)

    return run


def visit_asked(event: Any, db: Any) -> None:
    """A project step asks for a visit: a draft one, once per task."""
    tenant_id = event.tenant_id
    task_id = UUID(str(event.payload["task_id"]))
    if db.scalar(
        select(WorkOrder.id).where(
            WorkOrder.tenant_id == tenant_id, WorkOrder.task_id == task_id
        )
    ):
        return
    line = event.payload.get("order_line_id")
    customer = event.payload.get("customer_id")
    record_id = uuid4()
    title = str(event.payload.get("title") or "Visit")[:200]
    visit = WorkOrder(
        id=record_id,
        tenant_id=tenant_id,
        status=Status.DRAFT.value,
        priority="normal",
        public_id=f"V-{record_id.hex[:10].upper()}",
        title=title,
        project_id=UUID(str(event.payload["project_id"])),
        task_id=task_id,
        task_title=title,
        sold_line_id=UUID(str(line)) if line else None,
        customer_id=UUID(str(customer)) if customer else None,
    )
    db.add(visit)
    db.flush()
    # imported here: ``sold`` stands on this module
    from dotmac_work_orders.sold import name_service

    name_service(db, visit)
    fill_place(db, visit)
    db.flush()


#: ``(db, visit) -> bool``: the visit swaps or fetches a customer's device, so
#: what happened to the old one is asked; the application binds it.
_old_device: Callable[[Session, WorkOrder], bool] | None = None


def bind_old_device(port: Callable[[Session, WorkOrder], bool] | None) -> None:
    global _old_device
    _old_device = port


def asks_old_device(db: Session, row: WorkOrder) -> bool:
    return _old_device is not None and _old_device(db, row)


def is_collection(db: Session, row: WorkOrder, device_ref: str) -> bool:
    """Whether the visit is one drafted to fetch this device."""
    return row.service_id is not None and any(
        held.id == row.id
        for held in _collections(db, row.tenant_id, row.service_id, device_ref)
    )


#: ``(db, tenant_id, change_request_id) -> (service, is it a move)``; the
#: application binds it.
ServiceOfChange = Callable[[Session, UUID, UUID], "tuple[UUID | None, bool]"]
_service_of_change: ServiceOfChange | None = None


def bind_service_of_change(port: ServiceOfChange | None) -> None:
    global _service_of_change
    _service_of_change = port


#: ``(db, tenant_id, change_request_ids) -> {id: address set aside}``.
VisitAddresses = Callable[[Session, UUID, "Sequence[UUID]"], "dict[UUID, str]"]
_visit_address: VisitAddresses | None = None


def bind_visit_address(port: VisitAddresses | None) -> None:
    global _visit_address
    _visit_address = port


def new_address(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    """The address the installer sets at a move."""
    if _visit_address is None:
        return {}
    asked = dict(
        db.execute(
            select(WorkOrder.id, WorkOrder.change_request_id).where(
                WorkOrder.tenant_id == scope.tenant_id,
                WorkOrder.id.in_(ids),
                WorkOrder.change_request_id.is_not(None),
            )
        ).all()
    )
    held = _visit_address(db, scope.tenant_id, list(asked.values()))
    return {visit: held[one] for visit, one in asked.items() if one in held}


#: ``(db, tenant_id, ticket_id) -> (person or company, service)``, each or
#: ``None``.
TICKET_POINT: Final = "work_orders.ticket_facts"


def _from_ticket(ctx: ListContext, ticket: UUID, given: dict[str, Any]) -> None:
    """A visit made from a ticket is for its customer, at its service. What was
    typed is kept."""
    asked = partner(TICKET_POINT)
    if asked is None:
        return
    customer, service = asked(ctx.db, ctx.tenant_id, ticket)
    if customer is not None and not given.get("customer_id"):
        given["customer_id"] = customer
    if service is not None and not given.get("service_id"):
        given["service_id"] = service
    if given.get("service_id"):
        # by this a later repair counts against the installation
        given.setdefault("service_ref", str(given["service_id"]))


def make_visit(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    given = {k: v for k, v in values.items() if v not in (None, "")}
    given.setdefault("public_id", f"V-{record_id.hex[:10].upper()}")
    if change := given.get("change_request_id"):
        # a visit for an agreed move installs its service
        if _service_of_change is not None:
            found, moving = _service_of_change(ctx.db, ctx.tenant_id, UUID(str(change)))
            given["moving"] = moving
            if found is not None and not given.get("service_id"):
                given["service_id"] = found
        given["work_type"] = "installation"
    sort = given.get("work_type")
    for name, value in starting(ctx.db, ctx.tenant_id, sort and str(sort)).items():
        given.setdefault(name, value)
    given.setdefault("priority", "normal")
    ticket = given.get("ticket_id")
    if ticket:
        _from_ticket(ctx, UUID(str(ticket)), given)
    visit = WorkOrder(
        id=record_id,
        tenant_id=ctx.tenant_id,
        status=Status.DRAFT.value,
        **given,
    )
    ctx.db.add(visit)
    ctx.db.flush()
    if ticket:
        fill_place(ctx.db, visit)
        ctx.db.flush()
    return record_id


def _collection_id(
    tenant_id: UUID, service_id: UUID, device_ref: str, again: int = 0
) -> UUID:
    said = f"collect:{tenant_id}:{service_id}:{device_ref}"
    return uuid5(NAMESPACE_OID, said if not again else f"{said}:{again}")


def _collections(
    db: Session, tenant_id: UUID, service_id: UUID, device_ref: str
) -> list[WorkOrder]:
    """The visits drafted to fetch it, the first first."""
    found: list[WorkOrder] = []
    while (
        held := db.get(
            WorkOrder, _collection_id(tenant_id, service_id, device_ref, len(found))
        )
    ) is not None:
        found.append(held)
    return found


def collection_done(
    db: Session, *, tenant_id: UUID, service_id: UUID, device_ref: str
) -> bool:
    done = (Status.COMPLETED.value, Status.APPROVED.value)
    # an older visit said nothing: done is fetched
    return any(
        held.status in done and held.old_device in (None, "taken_along")
        for held in _collections(db, tenant_id, service_id, device_ref)
    )


def _plain(text: str) -> str:
    return "".join(text.split()).casefold()


def drop_collections(db: Session, *, tenant_id: UUID, device_ref: str) -> int:
    """The device is back: drafts to fetch it that nobody took up are let go.
    A planned or retitled visit stays a person's to decide."""
    drafts = db.scalars(
        select(WorkOrder).where(
            WorkOrder.tenant_id == tenant_id,
            WorkOrder.status == Status.DRAFT.value,
            WorkOrder.work_type == "other",
            WorkOrder.service_id.is_not(None),
            WorkOrder.title.startswith("Collect device "),
        )
    ).all()
    # a serial number is one whatever its capitals and spaces
    wanted = _plain(f"Collect device {device_ref}"[:200])
    drafts = [row for row in drafts if _plain(row.title) == wanted]
    if drafts:
        # imported here: the manifest stands on this file
        from dotmac_work_orders.manifest import module
    for row in drafts:
        # nobody pressed "Cancel": the device is back
        with acting(db, module, WorkOrder, "cancel", cause="device_back"):
            row.status = Status.CANCELED.value
            row.outcome_reason = "device received back"
    db.flush()
    return len(drafts)


def draft_collection(
    db: Session,
    *,
    tenant_id: UUID,
    service_id: UUID,
    device_ref: str,
    address: str,
    customer: UUID | None = None,
    again_days: int = 0,
) -> None:
    """A draft visit to fetch the device of a service that ended; a person plans
    it or lets it go. Made once for a service and device; one let go is drafted
    again ``again_days`` later (0: never)."""
    held = _collections(db, tenant_id, service_id, device_ref)
    if held:
        last = held[-1]
        if last.status != Status.CANCELED.value or again_days <= 0:
            return
        # visits let go before the day was kept: their last change stands for it
        since = last.canceled_at or last.updated_at
        if since.tzinfo is None:
            since = since.replace(tzinfo=UTC)
        if since > datetime.now(UTC) - timedelta(days=again_days):
            return
    record_id = _collection_id(tenant_id, service_id, device_ref, len(held))
    db.add(
        WorkOrder(
            id=record_id,
            tenant_id=tenant_id,
            status=Status.DRAFT.value,
            **{"priority": "normal", **starting(db, tenant_id, "other")},
            public_id=f"V-{record_id.hex[:10].upper()}",
            title=f"Collect device {device_ref}"[:200],
            work_type="other",
            service_id=service_id,
            service_ref=str(service_id),
            address=address[:255] or None,
            customer_id=customer,
        )
    )
    db.flush()


def draft_move(
    db: Session,
    *,
    tenant_id: UUID,
    request_id: UUID,
    service_id: UUID,
    title: str,
    address: str,
    customer: UUID | None,
) -> None:
    """The visit of an agreed move, filled in; a person plans it."""
    record_id = uuid4()
    db.add(
        WorkOrder(
            id=record_id,
            tenant_id=tenant_id,
            status=Status.DRAFT.value,
            **{"priority": "normal", **starting(db, tenant_id, "installation")},
            public_id=f"V-{record_id.hex[:10].upper()}",
            title=title[:200],
            work_type="installation",
            service_id=service_id,
            service_ref=str(service_id),
            change_request_id=request_id,
            moving=True,
            address=address[:255] or None,
            customer_id=customer,
        )
    )
    db.flush()


#: ``(db, tenant_id, [(visit, service, day)]) -> {visit: plan and speed}``.
VisitPlans = Callable[[Session, UUID, "list[Any]"], "dict[UUID, str]"]
_visit_plan: VisitPlans | None = None


def bind_visit_plan(port: VisitPlans | None) -> None:
    global _visit_plan
    _visit_plan = port


def plan_on_the_day(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[UUID, str]:
    """What the installer sets up: the plan and speed that will apply."""
    if _visit_plan is None:
        return {}
    rows = db.execute(
        select(WorkOrder.id, WorkOrder.service_id, WorkOrder.scheduled_start).where(
            WorkOrder.tenant_id == scope.tenant_id,
            WorkOrder.id.in_(ids),
            WorkOrder.service_id.is_not(None),
        )
    ).all()
    return _visit_plan(
        db,
        scope.tenant_id,
        [
            (visit, service, None if start is None else start.date())
            for visit, service, start in rows
        ],
    )


def _visit(ctx: ListContext, visit_id: UUID) -> WorkOrder:
    row = ctx.db.get(WorkOrder, visit_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise NotFoundError("The visit is not there.")
    return row


def unanswered(ctx: ListContext, row: WorkOrder) -> str | None:
    if not row.questionnaire:
        return None
    road = record_forms_road()
    if road is None or not road.answered(ctx, row.questionnaire, subject_of(row.id)):
        return "Answer the questionnaire first."
    return None


def _material_draft(
    ctx: ListContext, row: WorkOrder
) -> Callable[[], tuple[Command, Act]] | None:
    """What drafts the movement of the visit's material; None: none was used."""
    lines = ctx.db.scalars(
        select(VisitMaterial)
        .where(
            VisitMaterial.tenant_id == ctx.tenant_id,
            VisitMaterial.work_order_id == row.id,
            # a line taken back whole moves nothing
            VisitMaterial.quantity > 0,
        )
        .order_by(VisitMaterial.line)
    ).all()
    if not lines:
        return None
    if _stock is None:
        raise ConflictError("Stock is not installed: material cannot be booked.")
    try:
        warehouse = UUID(row.warehouse_id or "")
    except ValueError:
        raise BadRequestError("Choose where the material is taken from.") from None
    return partial(
        _stock.prepare,
        ctx.db,
        tenant_id=ctx.tenant_id,
        number=_movement_number(ctx, row),
        warehouse_id=warehouse,
        day=company_day(ctx.db, ctx.tenant_id, ctx.now),
        cause_kind=_CAUSE,
        cause_id=row.id,
        lines=lines,
        project_id=row.project_id,
        sold_line=row.order_line_id or row.sold_line_id,
        sold_order=_order_of(ctx.db, row),
    )


def _movement_number(ctx: ListContext, row: WorkOrder) -> str:
    """A visit approved again books a new movement under a number of its own."""
    before = ctx.db.scalar(
        select(func.count(WorkOrderEvent.id)).where(
            WorkOrderEvent.tenant_id == ctx.tenant_id,
            WorkOrderEvent.work_order_id == row.id,
            WorkOrderEvent.event == APPROVAL_TAKEN_BACK,
        )
    )
    if not before:
        return f"VM-{row.public_id}"[:40]
    again = f"-{before + 1}"
    return f"VM-{row.public_id}"[: 40 - len(again)] + again


def finish_visit(
    ctx: ListContext,
    visit_id: UUID,
    *,
    key: Key,
    reason: str = "",
    day: date | None = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    """Done, once the questionnaire is answered; an installer says it on their
    own visit under their own right."""
    row = _visit(ctx, visit_id)
    if why := unanswered(ctx, row):
        raise ConflictError(why)
    done = asked_command(ctx, WorkOrder, "complete", visit_id)
    return run_together(ctx, [(done, Act(visit_id), key)])[0]


def approve_visit(actions: Mapping[str, Command]) -> Callable[..., Answer]:
    """Staff approve a finished visit, and its material goes out of stock in the
    same save."""

    def run(
        ctx: ListContext,
        visit_id: UUID,
        *,
        key: Key,
        reason: str = "",
        day: date | None = None,
        values: Mapping[str, Any] | None = None,
    ) -> Answer:
        row = _visit(ctx, visit_id)
        own = Call(actions["approve"], Act(visit_id), key)
        draft = None if row.material_booked_at else _material_draft(ctx, row)
        if draft is None:
            return run_together(ctx, [own])[0]
        assert _stock is not None
        # the visit's step under its own right; the stock follows on its ground
        return _stock.with_record(
            ctx,
            own,
            draft,
            key=Key(key.kind, f"{key.value}:stock"),
            proof=partial(_proof, _approving, _APPROVED_GROUND, row.id),
        )

    return run


_GROUND = "work_orders.approval_taken_back"
_APPROVED_GROUND = "work_orders.visit_approved"
#: The visit being approved, or whose approval is being taken back, while its
#: stock follows, and the stock steps the press needs.
_Pressed = ContextVar[tuple[UUID, frozenset[str]] | None]
_approving: _Pressed = ContextVar("visit_approving", default=None)
_taking: _Pressed = ContextVar("visit_taking_back", default=None)


@contextmanager
def _proof(
    pressed: _Pressed, ground: str, visit_id: UUID, commands: frozenset[str]
) -> Iterator[Ground]:
    token = pressed.set((visit_id, commands))
    try:
        yield Ground(ground, visit_id)
    finally:
        pressed.reset(token)


def _covering(pressed: _Pressed) -> Callable[..., None]:
    def check(
        db: Any,
        *,
        tenant_id: UUID,
        run_id: UUID,
        command: str,
        subject_id: str,
        content_digest: str,
        refused: str,
        acted_by: UUID | None,
        act_key: str,
    ) -> None:
        """Only this visit's own movement, only while the visit is pressed and
        only the steps that press needs: no other code, page or request can say
        so."""
        said = pressed.get()
        if (
            said is None
            or said[0] != run_id
            or command not in said[1]
            or content_digest != f"{_CAUSE}:{run_id}"
            or refused
        ):
            raise ForbiddenError("You do not have the right to do this.")

    return check


def _hold_visit(db: Any, tenant_id: UUID, run_id: UUID) -> object:
    return db.scalar(
        select(WorkOrder.id)
        .where(WorkOrder.tenant_id == tenant_id, WorkOrder.id == run_id)
        .with_for_update()
    )


APPROVAL_GROUND = CommandGround(_GROUND, _covering(_taking), _hold_visit)
APPROVED_GROUND = CommandGround(_APPROVED_GROUND, _covering(_approving), _hold_visit)

_AMOUNT_STAYS = LocalizedText(
    "work_orders.refused.amount_approved",
    "The amount is approved. Take the visit's approval back to change it.",
)


def approved_amount_stays(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """D-720: an approved amount is not changed by an edit."""
    row = ctx.db.get(WorkOrder, record_id)
    if row is None or row.earning_approved_at is None:
        return
    changed = {
        name: _AMOUNT_STAYS
        for name in ("earning_amount", "earning_currency")
        if name in values and values[name] != getattr(row, name)
    }
    if changed:
        raise FieldErrors(changed)


_NO_SUCH_QUESTIONNAIRE = LocalizedText(
    "work_orders.refused.no_such_questionnaire",
    "There is no such questionnaire. Choose one of those there are.",
)


def visit_check(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """A visit's refusals, asked of every road that writes its fields. A code
    already held is left as it is until somebody chooses another."""
    approved_amount_stays(ctx, record_id, values)
    if code := values.get("questionnaire"):
        row = ctx.db.get(WorkOrder, record_id)
        held = None if row is None else row.questionnaire
        if code != held and not questionnaire_exists(str(code)):
            raise FieldErrors({"questionnaire": _NO_SUCH_QUESTIONNAIRE})


def take_back_approval(actions: Mapping[str, Command]) -> Callable[..., Answer]:
    """The approval goes back, and the material it took out of stock comes back
    by the stock module's ordinary reversal, in the same save."""

    def run(
        ctx: ListContext,
        visit_id: UUID,
        *,
        key: Key,
        reason: str = "",
        day: date | None = None,
        values: Mapping[str, Any] | None = None,
    ) -> Answer:
        row = _visit(ctx, visit_id)
        visit = (actions["take_back_approval"], Act(visit_id, reason), key)
        moved_out = row.status == Status.APPROVED.value and bool(
            ctx.db.scalar(
                select(VisitMaterial.id)
                .where(
                    VisitMaterial.tenant_id == ctx.tenant_id,
                    VisitMaterial.work_order_id == row.id,
                )
                .limit(1)
            )
        )
        if not moved_out:
            return run_together(ctx, [visit])[0]
        if _stock is None:
            raise ConflictError("Stock is not installed: material cannot come back.")
        today = company_day(ctx.db, ctx.tenant_id, ctx.now)
        found = _stock.prepare_reversal(
            ctx.db,
            tenant_id=ctx.tenant_id,
            cause_kind=_CAUSE,
            cause_id=row.id,
            day=today,
            reason=reason,
        )
        assert found is not None
        stock = _stock
        # The visit's step under its own right; the stock follows on its
        # ground, so no right of the stock module is asked of this person.
        with stock.undoing(_CAUSE, row.id):
            return stock.with_record(
                ctx,
                Call(*visit),
                lambda: found,
                key=Key(key.kind, f"{key.value}:stock"),
                proof=partial(_proof, _taking, _GROUND, row.id),
                after=lambda ground: stock.after_reversal(
                    ctx,
                    found[1].record_id,
                    key=key,
                    reason=reason,
                    day=today,
                    ground=ground,
                ),
            )

    return run


__all__ = [
    "APPROVAL_GROUND",
    "APPROVED_GROUND",
    "StockUse",
    "approve_visit",
    "approved_amount_stays",
    "assign_by_rules",
    "bind_booked",
    "bind_moved",
    "bind_planner",
    "bind_stock",
    "booked",
    "chosen",
    "finish_visit",
    "make_visit",
    "moved",
    "subject_of",
    "take_back_approval",
    "unanswered",
    "visit_asked",
    "visit_check",
]


def member_visits(
    db: Session, tenant_id: UUID, person_id: UUID, ids: tuple[str, ...] = ()
) -> list[tuple[str, str]]:
    """``(id, title)`` of the visits a person installs: what
    they may name on a claim or the like without the right to read visits."""
    query = select(WorkOrder.id, WorkOrder.public_id, WorkOrder.title).where(
        WorkOrder.tenant_id == tenant_id,
        WorkOrder.active.is_(True),
        WorkOrder.installer_id == person_id,
    )
    if ids:
        query = query.where(WorkOrder.id.in_([UUID(item) for item in ids]))
    newest = query.order_by(WorkOrder.created_at.desc()).limit(200)
    return [(str(row.id), f"{row.public_id} {row.title}") for row in db.execute(newest)]
