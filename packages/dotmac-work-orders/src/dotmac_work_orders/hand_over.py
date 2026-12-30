"""What a visit owes when its service goes to another customer: one not begun is
called off, so nobody fetches or moves a device that now serves somebody else; a
begun one refuses the take-over until it is closed."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final
from uuid import UUID

from dotmac_kernel.commands import Key
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.record_actions import carry_out
from sqlalchemy import or_, select

from dotmac_work_orders.lifecycle import Status
from dotmac_work_orders.models import WorkOrder

_WHY: Final = "The service was taken over by another customer"
_BEGUN: Final = (
    Status.DISPATCHED.value,
    Status.IN_PROGRESS.value,
    Status.PAUSED.value,
)
#: How a visit that has not begun is called off, by where it stands.
_CALL_OFF: Final = {
    Status.DRAFT.value: "cancel",
    Status.OFFERED.value: "cancel",
    Status.SCHEDULED.value: "not_done",
}
#: A visit the former customer had heard of.
_PLANNED_WITH_THEM: Final = (Status.OFFERED.value, Status.SCHEDULED.value)


def _visits(
    ctx: ListContext, service_id: UUID, subscription_id: UUID
) -> list[WorkOrder]:
    """Visits of the service that are not finished."""
    return list(
        ctx.db.scalars(
            select(WorkOrder)
            .where(
                WorkOrder.tenant_id == ctx.tenant_id,
                WorkOrder.status.in_((*_CALL_OFF, *_BEGUN)),
                or_(
                    WorkOrder.service_id == service_id,
                    WorkOrder.service_ref.in_((str(service_id), str(subscription_id))),
                ),
            )
            .order_by(WorkOrder.public_id)
        )
    )


class HandOver:
    def preview(
        self, ctx: ListContext, service_id: UUID, subscription_id: UUID
    ) -> Sequence[tuple[str, str]]:
        return [
            (
                f"Visit {visit.public_id}: {visit.title}",
                "Has begun: close it first" if visit.status in _BEGUN else "Cancelled",
            )
            for visit in _visits(ctx, service_id, subscription_id)
        ]

    def told(
        self, ctx: ListContext, service_id: UUID, subscription_id: UUID
    ) -> Sequence[str]:
        """Asked before anything is called off."""
        visits = _visits(ctx, service_id, subscription_id)
        if any(visit.status in _PLANNED_WITH_THEM for visit in visits):
            return ("The visit planned for it is cancelled.",)
        return ()

    def carry(
        self,
        ctx: ListContext,
        service_id: UUID,
        subscription_id: UUID,
        new_customer: UUID,
        *,
        key: str,
    ) -> None:
        """Each by the visit's own action, which asks its own right."""
        visits = _visits(ctx, service_id, subscription_id)
        if any(visit.status in _BEGUN for visit in visits):
            raise ActionRefused("A visit of this service has begun: close it first")
        for visit in visits:
            carry_out(
                ctx,
                WorkOrder,
                _CALL_OFF[visit.status],
                visit.id,
                key=Key("form", f"{key}:visit:{visit.id}"),
                reason=_WHY,
            )


__all__ = ["HandOver"]
