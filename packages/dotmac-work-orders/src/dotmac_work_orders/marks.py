"""A visit that changes hands closes what was marked for the old customer, in
the same save, whatever road changed the customer."""

from __future__ import annotations

from typing import Any, Final

from dotmac_kernel.record_files import withdraw_marks
from dotmac_kernel.web_surfaces import CUSTOMER, RESELLER
from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from dotmac_work_orders.models import WorkOrder

_CHANGED: Final = "work_orders.customer_changed"


def _asked(target: Any, value: Any, old: Any, initiator: Any) -> None:
    """Nothing: listening this way makes the old customer known at the save."""


event.listen(WorkOrder.customer_id, "set", _asked, active_history=True)


@event.listens_for(Session, "after_flush")
def _noted(session: Session, context: object) -> None:
    for row in session.dirty:
        if not isinstance(row, WorkOrder):
            continue
        was = next(iter(inspect(row).attrs.customer_id.history.deleted or ()), None)
        if was is not None and was != row.customer_id:
            session.info.setdefault(_CHANGED, set()).add((row.tenant_id, row.id))


@event.listens_for(Session, "before_commit")
def _close(session: Session) -> None:
    session.flush()
    for tenant_id, visit in session.info.pop(_CHANGED, set()):
        for audience in (CUSTOMER, RESELLER):
            withdraw_marks(
                session, tenant_id, "work_orders.visit", [visit], audience, ""
            )


@event.listens_for(Session, "after_rollback")
def _dropped(session: Session) -> None:
    session.info.pop(_CHANGED, None)
