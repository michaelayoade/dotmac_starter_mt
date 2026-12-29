"""What a change request owes when its service goes to another customer: what
one customer asked is called off, in the take-over's own save."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final
from uuid import UUID

from dotmac_kernel.commands import Key
from dotmac_kernel.lists import ListContext
from dotmac_kernel.record_actions import carry_out
from sqlalchemy import select

from dotmac_service_changes.contracts import ServiceChangeStatus
from dotmac_service_changes.models import ServiceChangeRequest

_WHY: Final = "The service was taken over by another customer"


def _open(ctx: ListContext, service_id: UUID) -> list[ServiceChangeRequest]:
    return list(
        ctx.db.scalars(
            select(ServiceChangeRequest).where(
                ServiceChangeRequest.tenant_id == ctx.tenant_id,
                ServiceChangeRequest.service_id == service_id,
                ServiceChangeRequest.status.in_(
                    (ServiceChangeStatus.PENDING, ServiceChangeStatus.APPROVED)
                ),
            )
        )
    )


class HandOver:
    def preview(
        self, ctx: ListContext, service_id: UUID, subscription_id: UUID
    ) -> Sequence[tuple[str, str]]:
        return [
            (f"Request: {row.label or 'change'}", "Cancelled")
            for row in _open(ctx, service_id)
        ]

    def told(
        self, ctx: ListContext, service_id: UUID, subscription_id: UUID
    ) -> Sequence[str]:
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
        """Each by the request's own action, which asks its own right."""
        for row in _open(ctx, service_id):
            carry_out(
                ctx,
                ServiceChangeRequest,
                "cancel",
                row.id,
                key=Key("form", f"{key}:request:{row.id}"),
                reason=_WHY,
            )


__all__ = ["HandOver"]
