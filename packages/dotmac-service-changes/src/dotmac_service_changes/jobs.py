"""Carry out the agreed changes whose day has come, one save each. A wait is
kept on the request and tried again."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.audit_record import running_job
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.jobs import JobOutcome
from sqlalchemy import or_, select

from dotmac_service_changes.contracts import ServiceChangeStatus
from dotmac_service_changes.events import VISITS_POINT, mark_visit_done
from dotmac_service_changes.models import ServiceChangeRequest
from dotmac_service_changes.requests import (
    _subscription_first,
    carry,
    keep_hold,
)


def _keep_holds(sessions: Any, tenant_id: UUID) -> None:
    """The addresses held for moves follow the requests: kept while agreed,
    freed when withdrawn or the visit failed."""
    with sessions.transaction() as db:
        watched = list(
            db.scalars(
                select(ServiceChangeRequest.id).where(
                    ServiceChangeRequest.tenant_id == tenant_id,
                    ServiceChangeRequest.new_site.is_not(None),
                    ServiceChangeRequest.status != ServiceChangeStatus.APPLIED,
                    ServiceChangeRequest.status != ServiceChangeStatus.PENDING,
                )
            )
        )
    for request_id in watched:
        with sessions.transaction() as db:
            row = db.get(ServiceChangeRequest, request_id, with_for_update=True)
            if row is not None:
                keep_hold(db, row, datetime.now(UTC))


def carry_changes(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    actor = running_job()
    if actor is None:
        raise RuntimeError("this run is started by the job runner only")
    now = datetime.now(UTC)
    with sessions.transaction() as db:
        due = list(
            db.scalars(
                select(ServiceChangeRequest.id).where(
                    ServiceChangeRequest.tenant_id == tenant_id,
                    ServiceChangeRequest.status == ServiceChangeStatus.APPROVED,
                    or_(
                        ServiceChangeRequest.effective_from.is_(None),
                        ServiceChangeRequest.effective_from <= now,
                    ),
                )
            )
        )
    done, failed, codes = 0, 0, set()
    _keep_holds(sessions, tenant_id)
    for request_id in due:
        try:
            with sessions.transaction() as db:
                row = _subscription_first(db, tenant_id, request_id)
                if row is None or row.status != ServiceChangeStatus.APPROVED:
                    continue
                carry(db, row, actor_ref=actor, now=now)
                done += 1
        except Exception as error:  # listed; the others are done
            failed += 1
            codes.add(str(getattr(error, "code", type(error).__name__)))
    return JobOutcome(
        detail=" ".join(sorted(codes)) or None,
        counters={"done": done, "failed": failed},
    )


def catch_up_visits(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """Moves whose visit is done and was not heard of."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    marked = 0
    with sessions.transaction() as db:
        waiting = list(
            db.scalars(
                select(ServiceChangeRequest.id).where(
                    ServiceChangeRequest.tenant_id == tenant_id,
                    ServiceChangeRequest.status == ServiceChangeStatus.APPROVED,
                    ServiceChangeRequest.requested_offer_reference.is_(None),
                    ServiceChangeRequest.visit_done_at.is_(None),
                )
            )
        )
        done: dict[UUID, tuple[str, datetime]] = {}
        for entry in active_contributions(VISITS_POINT) if waiting else ():
            done.update(
                entry.target.done(db, tenant_id, waiting)  # type: ignore[attr-defined]
            )
    for request_id, (old_device, finished) in done.items():
        with sessions.transaction() as db:
            mark_visit_done(db, tenant_id, request_id, old_device, finished)
        marked += 1
    return JobOutcome(counters={"marked": marked})


__all__ = [
    "VISITS_POINT",
    "carry_changes",
    "catch_up_visits",
]
