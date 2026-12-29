"""The declared actions of a visit as commands."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_record import signed_in_person
from dotmac_kernel.commands import (
    DONE,
    Answer,
    Key,
    Locked,
    run_command,
    why_not,
)
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
)
from dotmac_kernel.lists import ListContext
from dotmac_kernel.messaging.outbox import enqueue_event
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.record_actions import (
    Act,
    Step,
    actions_of,
    asked_command,
    carried_by,
)
from dotmac_kernel.role_rights import roles_with
from dotmac_kernel.web_surfaces import CUSTOMER
from sqlalchemy.orm import Session, object_session

from dotmac_work_orders.billing import (
    anything_asked,
    ask_it_back,
    asked_back_words,
    fix_payee,
    held_by_bill,
    kept_there,
    leave_it,
    let_go,
    paid_elsewhere,
    say_approved,
    sent_elsewhere,
    stands_elsewhere,
)
from dotmac_work_orders.booking import (
    customers_choose,
    customers_move,
    take_time,
    too_late_to_move,
)
from dotmac_work_orders.day import (
    day_blocked,
    do_earlier,
    left,
    order_blocked,
    pressed,
    same_day,
)
from dotmac_work_orders.definitions import (
    _PLANNED,
    DONE_EVENT,
    EARNING_APPROVE,
    INSTALLER,
    SENT_BACK_EVENT,
    VISIT_CHANGE,
)
from dotmac_work_orders.field import (
    customer_answers,
    fill_place,
    from_own_place,
    hand_to,
    holds_own_material,
    record_material,
    refused_to_sign,
    same_party,
    sign_off,
    take_back,
)
from dotmac_work_orders.held import HELD_WHY, order_held
from dotmac_work_orders.lifecycle import Event, Status
from dotmac_work_orders.manifest import ASKED_BACK, CUSTOMER_WRITTEN, module
from dotmac_work_orders.models import WorkOrder
from dotmac_work_orders.moments import (
    ANSWERED,
    APPROVAL_TAKEN_BACK,
    SENT_BACK,
    US,
    WAITING,
    asked_by,
    keep,
)
from dotmac_work_orders.moments import CUSTOMER as BY_CUSTOMER
from dotmac_work_orders.ready import say_ready
from dotmac_work_orders.records import (
    approve_visit,
    asked_to_choose,
    asks_old_device,
    assign_by_rules,
    booked,
    chosen,
    disputed,
    finish_visit,
    finished,
    given,
    moved,
    planned_person,
    take_back_approval,
    told_sent_back,
)
from dotmac_work_orders.review import (
    follow_up,
    not_own_material,
    not_reviewed,
    open_follow_up,
    review,
)
from dotmac_work_orders.schemas import ExecutionEvent
from dotmac_work_orders.service import CompletionBlocked, _require_completion_evidence
from dotmac_work_orders.sold import name_service
from dotmac_work_orders.writing import writing_road

#: An event with no payload: no "signature not available" reason is given here.
_NOTHING_SAID = ExecutionEvent.model_construct(event=Event.COMPLETE, payload={})


def _worked(row: WorkOrder, now: datetime) -> None:
    """Adds the running stretch to the time worked; pauses stay out."""
    if row.resumed_at is not None:
        stretch = max(0, int((now - row.resumed_at).total_seconds()))
        row.total_active_seconds = (row.total_active_seconds or 0) + stretch
        row.resumed_at = None


def _start(locked: Locked, row: WorkOrder, value: Act, now: datetime) -> list[Any]:
    row.started_at = row.started_at or now
    row.resumed_at = now
    from_own_place(row)
    return []


def _pause(locked: Locked, row: WorkOrder, value: Act, now: datetime) -> list[Any]:
    _worked(row, now)
    row.paused_at = now
    return []


def _accepted(locked: Locked, row: WorkOrder) -> str | None:
    return "It is accepted already." if row.accepted_at else None


def _accept(locked: Locked, row: WorkOrder, value: Act, now: datetime) -> list[Any]:
    row.accepted_at = now
    return []


def _en_route(locked: Locked, row: WorkOrder, value: Act, now: datetime) -> list[Any]:
    row.en_route_at = now
    return []


def _arrived(locked: Locked, row: WorkOrder, value: Act, now: datetime) -> list[Any]:
    row.arrived_at = now
    if day_blocked(locked, row):
        return []
    return pressed(locked, row, "arrived", now)


def _assign(locked: Locked, row: WorkOrder, value: Act, now: datetime) -> list[Any]:
    if (person := chosen()) is None or row.installer_id is not None:
        raise ConflictError("Use the planning rules on a visit nobody is chosen for.")
    row.installer_id = person
    if row.status == Status.SCHEDULED.value:
        given(row)
    return []


def _say(row: WorkOrder, event_type: str, **more: str) -> None:
    """Ids only: whoever follows a visit reads it under their own rights."""
    db = object_session(row)
    assert db is not None
    enqueue_event(
        db,
        tenant_id=row.tenant_id,
        event_type=event_type,
        payload={
            "visit_id": str(row.id),
            # the project step that asked for it, where one did
            "task_id": str(row.task_id) if row.task_id else None,
            "ticket_id": str(row.ticket_id) if row.ticket_id else None,
            **more,
        },
    )


def _not_done(locked: Locked, row: WorkOrder, value: Act, now: datetime) -> list[Any]:
    _worked(row, now)
    row.outcome_reason = value.reason
    return []


def _cancelled(locked: Locked, row: WorkOrder, value: Act, now: datetime) -> list[Any]:
    row.outcome_reason = value.reason
    return []


def _done(locked: Locked, row: WorkOrder, value: Act, now: datetime) -> list[Any]:
    """An installation that is done says its service is ready; it switches
    nothing on."""
    said = str(value.values.get("old_device") or row.old_device or "")
    held = object_session(row)
    assert held is not None
    if not said and (row.moving or asks_old_device(held, row)):
        raise BadRequestError(
            "Say what happened to the old device: taken along, left there, "
            "lost or kept by the customer."
        )
    _worked(row, now)
    row.completed_at = now
    # the event may arrive late: what follows it dates the work by this moment
    _say(row, DONE_EVENT, done_at=now.isoformat())
    db = object_session(row)
    assert db is not None
    if row.service_id and not row.service_ref:
        row.service_ref = str(row.service_id)
    if row.order_line_id and not row.service_id:
        # drafted before the service existed: ask again what the line became
        held, row.service_ref = row.service_ref, None
        if not name_service(db, row):
            row.service_ref = held
    else:
        name_service(db, row)
    fill_place(db, row)  # the customer may sign it: it says who
    same_party(db, row)
    finished(row)
    row.old_device = said or None
    say_ready(db, row, checked=False)
    return []


def _evidence(locked: Locked, row: WorkOrder) -> str | None:
    """The completion evidence the record asks, as on the device road."""
    db = object_session(row)
    assert db is not None
    try:
        _require_completion_evidence(db, row.tenant_id, row, _NOTHING_SAID)
    except CompletionBlocked as refused:
        return str(refused)
    return None


def _when(value: Act) -> datetime:
    start = value.values.get("scheduled_start")
    if not isinstance(start, datetime):
        raise BadRequestError("Give the day and time it is planned for.")
    end = value.values.get("scheduled_end")
    if isinstance(end, datetime) and end < start:
        raise BadRequestError("It cannot end before it starts.")
    return start


def _asked_by(row: WorkOrder, value: Act) -> None:
    if who := value.values.get("asked_by"):
        asked_by(row, str(who))


def _not_offered(locked: Locked, row: WorkOrder) -> str | None:
    db = object_session(row)
    assert db is not None
    if not customers_choose(db, row.tenant_id):
        return "Times are not chosen online here."
    return None


def _not_held(locked: Locked, row: WorkOrder) -> str | None:
    """Asked of the order each time: a hold that was told late, or never, holds
    all the same."""
    db = object_session(row)
    assert db is not None
    line = row.order_line_id or row.sold_line_id
    return HELD_WHY if order_held(db, row.tenant_id, line) else None


def _by_sales(locked: Locked, row: WorkOrder) -> str:
    return "It is held by itself while the order waits for payment."


def _not_offerable(locked: Locked, row: WorkOrder) -> str | None:
    return _not_held(locked, row) or _not_offered(locked, row)


def _offer(locked: Locked, row: WorkOrder, value: Act, now: datetime) -> list[Any]:
    db = object_session(row)
    assert db is not None
    keep(db.connection(), row, WAITING, by=US, now=now)
    asked_to_choose(row)
    return []


def _choose_time(
    locked: Locked, row: WorkOrder, value: Act, now: datetime
) -> list[Any]:
    """A time that was offered just now (the question is checked again with the
    visit locked). Somebody is chosen by the planning rules where they find one
    who is free; else a planner does."""
    start = datetime.fromisoformat(str(value.values.get("time") or ""))
    db = object_session(row)
    assert db is not None
    if not take_time(db, row, start):
        raise ConflictError("That time has just been taken. Choose another.")
    row.scheduled_start = start
    row.scheduled_end = start + timedelta(minutes=row.estimated_duration_minutes or 60)
    asked_by(row, BY_CUSTOMER)
    fill_place(db, row)
    same_party(db, row)
    person = planned_person(db, row, now)
    if person is not None and row.installer_id is None:
        hand_to(row, person)
    keep(db.connection(), row, ANSWERED, by=BY_CUSTOMER, now=now)
    booked(row)  # the customer's choice is confirmed to them
    return []


def _not_movable(locked: Locked, row: WorkOrder) -> str | None:
    db = object_session(row)
    assert db is not None
    if not customers_move(db, row.tenant_id):
        return "Visits are not moved online here."
    if too_late_to_move(db, row, datetime.now(UTC)):
        return "It is too close to the visit to move it here. Ask us."
    return _not_held(locked, row)


def _move_time(locked: Locked, row: WorkOrder, value: Act, now: datetime) -> list[Any]:
    """The customer moves a planned visit: the same person, another time."""
    db = object_session(row)
    assert db is not None
    if too_late_to_move(db, row, now):
        raise ConflictError("It is too close to the visit to move it here. Ask us.")
    start = datetime.fromisoformat(str(value.values.get("time") or ""))
    if not take_time(db, row, start):
        raise ConflictError("That time has just been taken. Choose another.")
    row.scheduled_start = start
    row.scheduled_end = start + timedelta(minutes=row.estimated_duration_minutes or 60)
    asked_by(row, BY_CUSTOMER)
    moved(row, start, "The customer moved it")
    return []


def _plan(locked: Locked, row: WorkOrder, value: Act, now: datetime) -> list[Any]:
    start = _when(value)
    row.held_why = None  # not held, or this step would not have been offered
    _asked_by(row, value)
    if chosen := value.values.get("installer"):
        hand_to(row, UUID(str(chosen)))
    db = object_session(row)
    assert db is not None
    fill_place(db, row)
    same_party(db, row)
    from_own_place(row)
    # planned is said as moved is, with or without a technician yet
    moved(row, start, "")
    return []


def _use_material(
    locked: Locked, row: WorkOrder, value: Act, now: datetime
) -> list[Any]:
    record_material(row, value)
    return []


def _take_back(locked: Locked, row: WorkOrder, value: Act, now: datetime) -> list[Any]:
    take_back(row, value)
    return []


def _move(locked: Locked, row: WorkOrder, value: Act, now: datetime) -> list[Any]:
    """A planned visit moves with a reason; the customer and the installer are
    told, where the app composes messages."""
    start = _when(value)
    _asked_by(row, value)
    if chosen := value.values.get("installer"):
        hand_to(row, UUID(str(chosen)))
    moved(row, start, value.reason)
    return []


def _approved(locked: Locked, row: WorkOrder, value: Act, now: datetime) -> list[Any]:
    row.material_booked_at = now
    db = object_session(row)
    assert db is not None
    say_ready(db, row, checked=True)
    return []


def _approval_taken_back(
    locked: Locked, row: WorkOrder, value: Act, now: datetime
) -> list[Any]:
    """The checked service stays ready: that was said once and is not unsaid.
    The amount the installer earns is to be approved again, except where a
    booked bill holds it: that one stays approved (D-908)."""
    row.material_booked_at = None
    db = object_session(row)
    assert db is not None
    if not stands_elsewhere(row):
        row.earning_approved_at = None
    keep(db.connection(), row, APPROVAL_TAKEN_BACK, by=US, now=now, was="approved")
    return []


def _may_approve_amounts(locked: Locked, db: Session) -> bool:
    person: Any = signed_in_person(db)
    if person is None or str(person.id) != str(locked.actor_id):
        person = db.get(Party, UUID(locked.actor_id))
    tenant = db.get(Tenant, locked.tenant_id)
    if person is None or tenant is None:
        return False
    return authorize_party(db, tenant=tenant, party=person, code=EARNING_APPROVE)


def _amount_right(locked: Locked, row: WorkOrder) -> str | None:
    """An approved amount is taken off only by whoever may approve amounts,
    whichever press does it. Without one there is nothing to ask."""
    db = object_session(row)
    if db is None or not row.earning_approved_at:
        return None
    if not _may_approve_amounts(locked, db):
        who = ", ".join(roles_with(db, locked.tenant_id, EARNING_APPROVE))
        return (
            "The amount is approved: only somebody who may approve visit amounts "
            f"can do this ({who or 'no role has that right yet'})."
        )
    return None


def _not_sent_back(locked: Locked, row: WorkOrder) -> str | None:
    """Sending a visit back takes its amount with it: the bill is asked first."""
    return held_by_bill(row) or _amount_right(locked, row)


def _send_back(row: WorkOrder, now: datetime) -> None:
    """The visit is open again: it is not done, nobody has agreed to it and the
    installer's amount is not approved. Material stays recorded."""
    row.completed_at = row.earning_approved_at = None
    row.signoff = row.signoff_reason = row.signoff_by = None
    row.signed_name = row.signed_at = None
    db = object_session(row)
    assert db is not None
    keep(db.connection(), row, SENT_BACK, by=US, now=now, was="completed")
    # the event may arrive late: its moment says which tickets it is about
    _say(row, SENT_BACK_EVENT, sent_back_at=now.isoformat())


def _sent_back(locked: Locked, row: WorkOrder, value: Act, now: datetime) -> list[Any]:
    let_go(row)
    _send_back(row, now)
    told_sent_back(row, value.reason)
    return []


def _billed_still(locked: Locked, row: WorkOrder) -> str | None:
    return held_by_bill(row) or None


def _planner_still(locked: Locked, row: WorkOrder) -> str | None:
    return _material_stays(locked, row) or _billed_still(locked, row)


def _back_to_planner(
    locked: Locked, row: WorkOrder, value: Act, now: datetime
) -> list[Any]:
    # who did it stays named until the planner plans again: what was recorded
    # from their own stock is still theirs
    let_go(row)  # before anything of the visit is changed
    row.scheduled_start = row.scheduled_end = None
    _send_back(row, now)
    return []


def _not_back_to_planner(locked: Locked, row: WorkOrder) -> str | None:
    return _material_stays(locked, row) or _not_sent_back(locked, row)


def _material_stays(locked: Locked, row: WorkOrder) -> str | None:
    """A visit that goes back to the planner may get another installer, who
    can't take over material out of this one's own stock."""
    if holds_own_material(row):
        return (
            "Material from the installer's own stock is recorded: approve this "
            "visit and make a new one."
        )
    return None


def _earning(locked: Locked, row: WorkOrder) -> str | None:
    if row.earning_approved_at:
        return "The amount is approved."
    return None


def _agreed(locked: Locked, row: WorkOrder, value: Act, now: datetime) -> list[Any]:
    fix_payee(row, value.values.get("paid_company"), now)
    row.earning_approved_at = now
    say_approved(row, now)
    return []


def _not_asked_back(locked: Locked, row: WorkOrder) -> str | None:
    db = object_session(row)
    if db is None or not kept_there(db, row.tenant_id, row.id):
        return "It was not asked back."
    return None


def _leave_it(locked: Locked, row: WorkOrder, value: Act, now: datetime) -> list[Any]:
    leave_it(row)
    return []


def _paid_from_elsewhere(ctx: ListContext) -> bool:
    """Also after the money came back, while a visit still waits."""
    return bool(paid_elsewhere(ctx.db, ctx.tenant_id)) or anything_asked(
        ctx.db, ctx.tenant_id
    )


def _ask_back_now(ctx: ListContext, row: WorkOrder, press: str, reason: str) -> None:
    """The press is kept and finished when they release it: nothing of the visit
    changes here meanwhile."""
    ask_it_back(row, press, reason, ctx.actor.id, ctx.now)
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_party_id=ctx.actor.id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action=ASKED_BACK,
        entity_type=WorkOrder.__kind__.code,
        entity_id=str(row.id),
        occurred_at=ctx.now,
    )


#: The outcome of a press that only asked the finance application for the visit.
ASKED = "asked"


def _or_asks_back(code: str) -> None:
    """The same press: where another application has the visit, it asks for it
    back and changes nothing."""

    def run(
        ctx: ListContext,
        record_id: UUID,
        *,
        key: Key,
        reason: str,
        day: object,
        values: Mapping[str, Any],
    ) -> Answer:
        command = asked_command(ctx, WorkOrder, code, record_id)
        value = Act(record_id, reason)
        if not sent_elsewhere(ctx.db, ctx.tenant_id, record_id):
            return run_command(ctx, command, value, key)
        if said := why_not(ctx, command, value):
            raise ConflictError(said, code="blocked")
        if not reason.strip():
            raise ConflictError("Say why.", code="blocked")
        row = ctx.db.get(WorkOrder, record_id, with_for_update=True)
        assert row is not None
        _ask_back_now(ctx, row, code, reason)
        # nothing was done yet: whatever follows the press must not run
        return Answer(ASKED, record_id, str(ctx.actor.id), ctx.now, row.status)

    def offered(
        ctx: ListContext, record_id: UUID, plain: Callable[[], str | None]
    ) -> str | None:
        return asked_back_words(ctx.db, ctx.tenant_id, record_id) or plain()

    carried_by(WorkOrder, code, run, why_not=offered)


def _approval_back(run: Callable[..., Answer]) -> Callable[..., Answer]:
    """Taking the approval back keeps an amount that is elsewhere, and asks for
    that amount back in the same save."""

    def both(ctx: ListContext, visit_id: UUID, **said: Any) -> Answer:
        answer = run(ctx, visit_id, **said)
        if (
            answer.outcome == DONE
            and sent_elsewhere(ctx.db, ctx.tenant_id, visit_id)
            # asked already: that asking stands
            and not asked_back_words(ctx.db, ctx.tenant_id, visit_id)
        ):
            row = ctx.db.get(WorkOrder, visit_id, with_for_update=True)
            assert row is not None
            _ask_back_now(ctx, row, "take_back_earning", said.get("reason") or "")
        return answer

    return both


def _not_taken_back(locked: Locked, row: WorkOrder) -> str | None:
    if not row.earning_approved_at:
        return "The amount isn't approved."
    return held_by_bill(row) or None


def _take_back_earning(
    locked: Locked, row: WorkOrder, value: Act, now: datetime
) -> list[Any]:
    let_go(row)
    row.earning_approved_at = None
    row.earning_payee_id = None
    row.earning_own_staff = False
    return []


def _sign_off(locked: Locked, row: WorkOrder, value: Act, now: datetime) -> list[Any]:
    sign_off(row, value, now)
    return []


def _agree(locked: Locked, row: WorkOrder, value: Act, now: datetime) -> list[Any]:
    customer_answers(row, value, now, True)
    return []


def _disagree(locked: Locked, row: WorkOrder, value: Act, now: datetime) -> list[Any]:
    customer_answers(row, value, now, False)
    disputed(row)
    return []


_NOT_YOURS = "Only on your own visit, where the customer can be written to."
_ONLY_THEM = "The customer answers this in their own portal."


def _theirs_only(code: str) -> None:
    def run(
        ctx: ListContext,
        record_id: UUID,
        *,
        key: Key,
        reason: str,
        day: object,
        values: Mapping[str, Any],
    ) -> Answer:
        if ctx.audience != CUSTOMER:
            raise ConflictError(_ONLY_THEM, code="blocked")
        command = asked_command(ctx, WorkOrder, code, record_id)
        return run_command(ctx, command, Act(record_id, reason), key)

    carried_by(
        WorkOrder,
        code,
        run,
        why_not=lambda ctx, record_id, plain: (
            plain() if ctx.audience == CUSTOMER else _ONLY_THEM
        ),
        moves_value=False,
        audiences=(CUSTOMER,),
    )


def _write_customer(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str,
    day: object,
    values: Mapping[str, Any],
) -> Answer:
    # carried by us: the right, whose visit it is and that it is open are
    # asked here, with the visit locked
    if not ctx.can(VISIT_CHANGE):
        raise ForbiddenError(_NOT_YOURS)
    row = ctx.db.get(WorkOrder, record_id, with_for_update=True)
    road = writing_road()
    message = str(values.get("message") or "").strip()
    if (
        row is None
        or row.tenant_id != ctx.tenant_id
        or row.installer_id != ctx.actor.id
        or row.status not in _PLANNED
        or row.customer_id is None
        or road is None
        or not message
    ):
        raise ConflictError(_NOT_YOURS, code="blocked")
    sent = road.write(
        ctx.db,
        ctx.tenant_id,
        row.customer_id,
        row.ticket_id,
        message,
        f"{row.id}:{key.value}",
        ctx.actor.id,
        ctx.now,
        row.contact_phone or "",
    )
    if not sent:
        raise ConflictError(_NOT_YOURS, code="blocked")
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_party_id=ctx.actor.id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action=CUSTOMER_WRITTEN,
        entity_type=WorkOrder.__kind__.code,
        entity_id=str(row.id),
        occurred_at=ctx.now,
    )
    return Answer(DONE, record_id, str(ctx.actor.id), ctx.now, row.status)


def _may_write(
    ctx: ListContext, record_id: UUID, plain: Callable[[], str | None]
) -> str | None:
    if (said := plain()) is not None:
        return said
    row = ctx.db.get(WorkOrder, record_id)
    road = writing_road()
    if (
        row is None
        or row.installer_id != ctx.actor.id
        or row.customer_id is None
        or road is None
        or not road.can(ctx.db, ctx.tenant_id, row.customer_id, row.ticket_id, ctx.now)
    ):
        return _NOT_YOURS
    return None


def _refused(locked: Locked, row: WorkOrder, value: Act, now: datetime) -> list[Any]:
    refused_to_sign(row, value, now)
    return []


def _unapprovable(locked: Locked, row: WorkOrder) -> str | None:
    return not_reviewed(locked, row) or not_own_material(locked, row)


ACTIONS = actions_of(
    WorkOrder,
    module=module,
    steps={
        "accept": Step(rule=_accept, blocked=_accepted),
        "plan": Step(rule=_plan, blocked=_not_held),
        "move": Step(rule=_move, blocked=_not_held),
        "offer": Step(rule=_offer, blocked=_not_offerable),
        "put_on_hold": Step(blocked=_by_sales),
        "choose_time": Step(rule=_choose_time, blocked=_not_offerable),
        "move_time": Step(rule=_move_time, blocked=_not_movable),
        "use_material": Step(rule=_use_material),
        "take_back": Step(rule=_take_back),
        "sign_off": Step(rule=_sign_off),
        "refused_to_sign": Step(rule=_refused),
        "agree": Step(rule=_agree),
        "disagree": Step(rule=_disagree),
        "en_route": Step(rule=_en_route),
        "arrived": Step(rule=_arrived),
        "left": Step(rule=left, blocked=day_blocked),
        "do_earlier": Step(rule=do_earlier, blocked=order_blocked, also=same_day),
        "assign": Step(rule=_assign, person_only=True),
        "start": Step(rule=_start),
        "pause": Step(rule=_pause),
        "complete": Step(rule=_done, blocked=_evidence),
        "not_done": Step(rule=_not_done),
        "cancel": Step(rule=_cancelled),
        "review": Step(rule=review, person_only=True),
        "follow_up": Step(rule=follow_up, blocked=open_follow_up),
        "approve": Step(rule=_approved, blocked=_unapprovable, person_only=True),
        "take_back_approval": Step(
            rule=_approval_taken_back, blocked=_amount_right, person_only=True
        ),
        "send_back": Step(rule=_sent_back, blocked=_not_sent_back, person_only=True),
        "send_back_to_planner": Step(
            rule=_back_to_planner, blocked=_not_back_to_planner, person_only=True
        ),
        "approve_earning": Step(rule=_agreed, blocked=_earning, person_only=True),
        "take_back_earning": Step(
            rule=_take_back_earning, blocked=_not_taken_back, person_only=True
        ),
        "leave_it_approved": Step(
            rule=_leave_it,
            blocked=_not_asked_back,
            offered=_paid_from_elsewhere,
            person_only=True,
        ),
        # the person's right and the asking are checked by the job itself
        "finish_send_back": Step(rule=_sent_back, blocked=_billed_still),
        "finish_send_back_to_planner": Step(
            rule=_back_to_planner, blocked=_planner_still
        ),
        "finish_take_back_earning": Step(
            rule=_take_back_earning, blocked=_billed_still
        ),
    },
)
_theirs_only("agree")
_theirs_only("disagree")
_theirs_only("choose_time")
_theirs_only("move_time")
carried_by(WorkOrder, "complete", finish_visit, audiences=(INSTALLER,))
carried_by(WorkOrder, "approve", approve_visit(ACTIONS))
carried_by(WorkOrder, "take_back_approval", _approval_back(take_back_approval(ACTIONS)))
_or_asks_back("send_back")
_or_asks_back("send_back_to_planner")
_or_asks_back("take_back_earning")
carried_by(
    WorkOrder,
    "write_customer",
    _write_customer,
    why_not=_may_write,
    moves_value=False,
)
carried_by(WorkOrder, "assign", assign_by_rules(ACTIONS), moves_value=False)

__all__: list[str] = []
