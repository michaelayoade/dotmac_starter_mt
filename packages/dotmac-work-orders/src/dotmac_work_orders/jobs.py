"""Work orders' own jobs."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any, Final

from dotmac_kernel.audit_record import running_job
from dotmac_kernel.commands import Key, run_command
from dotmac_kernel.exceptions import DomainError
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.lists import ListContext
from dotmac_kernel.person_now import person_now
from dotmac_kernel.record_actions import Act, asked_command
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_kernel.web_surfaces import STAFF
from sqlalchemy import exists, or_, select
from sqlalchemy.exc import DBAPIError

from dotmac_work_orders.billing import press_done, press_failed, presses_to_finish
from dotmac_work_orders.definitions import EARNING_APPROVE, MATERIAL_BOOK
from dotmac_work_orders.lifecycle import Status
from dotmac_work_orders.models import WorkOrder, WorkOrderEvent
from dotmac_work_orders.ready import READY, say_ready
from dotmac_work_orders.settings import KEPT_PRESS_TRIES
from dotmac_work_orders.sold import name_service

_LOG = logging.getLogger(__name__)


def name_services(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """A service made after its visit was drafted, or done, is named on it; a
    finished installation says it is ready, once."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    named = 0
    with sessions.transaction() as db:
        found = db.scalars(
            select(WorkOrder)
            .where(
                WorkOrder.tenant_id == tenant_id,
                or_(
                    WorkOrder.order_line_id.is_not(None),
                    WorkOrder.sold_line_id.is_not(None),
                ),
                WorkOrder.service_ref.is_(None),
                WorkOrder.status != Status.CANCELED.value,
                WorkOrder.order_cancelled_at.is_(None),
            )
            .with_for_update(skip_locked=True)
        ).all()
        for visit in found:
            named += bool(name_service(db, visit))
        # finished and never said: named late, checked before it was named, or
        # the setting changed in between
        unsaid = db.scalars(
            select(WorkOrder)
            .where(
                WorkOrder.tenant_id == tenant_id,
                WorkOrder.work_type == "installation",
                WorkOrder.service_ref.is_not(None),
                WorkOrder.status.in_((Status.COMPLETED.value, Status.APPROVED.value)),
                WorkOrder.order_cancelled_at.is_(None),
                ~exists().where(
                    WorkOrderEvent.tenant_id == tenant_id,
                    WorkOrderEvent.work_order_id == WorkOrder.id,
                    WorkOrderEvent.event == READY,
                ),
            )
            .with_for_update(skip_locked=True)
        ).all()
        for visit in unsaid:
            say_ready(db, visit, checked=visit.status == Status.APPROVED.value)
    return JobOutcome(counters={"named": named})


_SENDS_BACK: Final = ("send_back", "send_back_to_planner")
_APPROVED_AGAIN: Final = (
    "The visit was finished or approved again since this was pressed: press "
    "again if it is still wanted"
)
_NO_RIGHT: Final = "Whoever pressed it may no longer do this"


def _aware(at: datetime) -> datetime:
    return at if at.tzinfo else at.replace(tzinfo=UTC)


def _may(db: Any, tenant_id: Any, person: Any, right: str) -> bool:
    """The person as they stand now: nobody under any hold, a suspended or
    leaving one too, whatever roles are still there."""
    found = None if person is None else person_now(db, tenant_id, person, STAFF)
    return found is not None and (found.all_permissions or right in found.permissions)


def _finish(db: Any, tenant_id: Any, kept: Any, now: datetime, limit: int) -> str:
    """One kept press, judged again where it is done: ``done``, ``gone`` (nothing
    of it is left to do) or why not. It only repeats what a person pressed."""
    row = db.get(WorkOrder, kept.visit_id, with_for_update=True)
    if row is None or row.tenant_id != tenant_id:
        return "gone"
    # asked again with the visit held: "Leave it approved", or another asking,
    # pressed since the job made its list stands
    if kept not in presses_to_finish(db, tenant_id, now, limit):
        return "gone"
    if kept.press in _SENDS_BACK:
        left = row.status in (Status.COMPLETED.value, Status.APPROVED.value)
        rights = [MATERIAL_BOOK]
        if row.earning_approved_at is not None:
            rights.append(EARNING_APPROVE)
    else:
        left = row.earning_approved_at is not None
        rights = [EARNING_APPROVE]
    if not left:
        press_done(db, tenant_id, row.id)
        return "gone"
    anew = (
        row.earning_approved_at is not None
        and _aware(row.earning_approved_at) != _aware(kept.approved_at)
    ) or (
        row.completed_at is not None
        and _aware(row.completed_at) > _aware(kept.asked_at)
    )
    if anew:
        press_failed(db, tenant_id, row.id, _APPROVED_AGAIN, now, limit, True)
        return _APPROVED_AGAIN
    if not all(_may(db, tenant_id, kept.asked_by, right) for right in rights):
        press_failed(db, tenant_id, row.id, _NO_RIGHT, now, limit, False)
        return _NO_RIGHT
    ctx = ListContext(db, tenant_id, None, running_job() or "", now, audience=STAFF)
    # each step as a whole word: the lifecycle register reads who takes it
    if kept.press == "send_back":
        command = asked_command(ctx, WorkOrder, "finish_send_back", row.id)
    elif kept.press == "send_back_to_planner":
        command = asked_command(ctx, WorkOrder, "finish_send_back_to_planner", row.id)
    else:
        command = asked_command(ctx, WorkOrder, "finish_take_back_earning", row.id)
    run_command(
        ctx,
        command,
        Act(row.id, kept.why),
        Key("job", f"kept:{row.id}:{kept.asked}:{now.isoformat()}"),
    )
    press_done(db, tenant_id, row.id)
    return "done"


def _for_anothers_sake(error: BaseException) -> bool:
    """The database ended this save for another one: nothing is wrong with the
    press, so it is not counted."""
    if not isinstance(error, DBAPIError):
        return False
    state = getattr(error.orig, "sqlstate", None)
    return error.connection_invalidated or state in ("40001", "40P01", "55P03")


def _counted(
    sessions: Any, tenant_id: Any, kept: Any, why: str, now: datetime, limit: int
) -> None:
    with sessions.transaction() as db:
        press_failed(db, tenant_id, kept.visit_id, why, now, limit, False)


def kept_presses(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """A press made while another application had the visit, done once it is
    released: each in a save of its own, tried again with growing waits, then
    left on the line with its reason."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    now = datetime.now(UTC)
    with sessions.transaction() as db:
        spec = KEPT_PRESS_TRIES
        limit = int(resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id))
        waiting = presses_to_finish(db, tenant_id, now, limit)
    done = failed = 0
    for kept in waiting:
        try:
            with sessions.transaction() as db:
                said = _finish(db, tenant_id, kept, now, limit)
        except DomainError as refused:
            said = str(refused)
            _counted(sessions, tenant_id, kept, said, now, limit)
        except Exception as error:
            if _for_anothers_sake(error):
                raise  # the runner tries again
            # the type only: a message can carry the record
            said = f"It could not be done ({type(error).__name__})"
            _LOG.error("kept press of visit %s: %s", kept.visit_id, said)
            try:
                _counted(sessions, tenant_id, kept, said, now, limit)
            except Exception as again:
                if _for_anothers_sake(again):
                    raise
                # even the line can't be written: the others still go on
                _LOG.error("visit %s: %s", kept.visit_id, type(again).__name__)
        done += said == "done"
        failed += said not in ("done", "gone")
    return JobOutcome(counters={"finished": done, "not_finished": failed})
