"""Closes the access of people whose last day has passed, and takes on again
those whose day has come."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.audit_record import running_job
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import DomainError
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.lists import STAFF, ListContext
from dotmac_kernel.record_actions import carry_out
from sqlalchemy.orm import Session

from dotmac_people import grievance, planning, rota
from dotmac_people.leaving import HOURLY_WORK, HourlyWork
from dotmac_people.records import RotaShift
from dotmac_people.staff_standing import follow_standing
from dotmac_people.work import close_due, follow_day, return_due

_LOG = logging.getLogger(__name__)


def _cancel_shifts(session: Session, tenant_id: UUID, now: datetime) -> None:
    """Nobody is due on a shift after their last day: each is cancelled by the
    shift's own action, as anybody cancels one."""
    ctx = ListContext(
        session, tenant_id, None, running_job() or "", now, audience=STAFF
    )
    for shift, last in rota.shifts_after_the_end(session, tenant_id):
        try:
            with session.begin_nested():
                row = session.get(RotaShift, shift)
                if row is None:
                    continue
                # its last change is in the key: brought back, it is taken off
                # again, also when the ending returns to a day it had before
                stamp = row.updated_at.isoformat()
                carry_out(
                    ctx,
                    RotaShift,
                    "cancel",
                    shift,
                    key=Key("job", f"shift-ended:{shift}:{last}:{stamp}"),
                )
                session.refresh(row)
                if row.status == "cancelled":
                    row.dropped_with_ending = True
        except DomainError as refused:
            _LOG.warning("shift %s not cancelled: %s", shift, refused)


def close_due_job(session: Session, scope: Any, run_context: Any) -> JobOutcome:
    done = failed = back_done = 0
    if isinstance(scope, TenantScope):
        on = company_day(session, scope.tenant_id, run_context.started_at)
        back = return_due(session, tenant_id=scope.tenant_id, on=on)
        found = close_due(session, tenant_id=scope.tenant_id, on=on)
        done, failed = found.done, found.failed + back.failed
        back_done = back.done
        follow_day(session, tenant_id=scope.tenant_id, on=on)
        # apart from closing access, which may fail and be tried again
        try:
            with session.begin_nested():
                follow_standing(session, scope.tenant_id, on)
        except Exception:
            _LOG.exception("the standing of staff was not brought up to date")
            failed += 1
        planning.apply_due(session, tenant_id=scope.tenant_id, on=on)
        planning.propose_absences(session, tenant_id=scope.tenant_id, on=on)
        _cancel_shifts(session, scope.tenant_id, run_context.started_at)
        try:
            with session.begin_nested():
                grievance.tell_unread(session, scope.tenant_id, run_context.started_at)
        except Exception:
            _LOG.exception("grievances without a reader were not told")
            failed += 1
        for extra in active_contributions(HOURLY_WORK):
            if not isinstance(extra, HourlyWork):
                continue
            # closing access never waits for a mail: its own savepoint
            try:
                with session.begin_nested():
                    extra.run(session, scope.tenant_id, run_context.started_at)
            except Exception:
                _LOG.exception("hourly work %s failed", extra.code)
                failed += 1
    return JobOutcome(
        detail=f"closed {done}, failed {failed}, back {back_done}",
        counters={"closed": done, "failed": failed, "back": back_done},
    )
