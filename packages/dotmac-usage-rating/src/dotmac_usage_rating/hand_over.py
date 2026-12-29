"""The allowance of a service that goes to another customer counts theirs from
here on; past months stay the former customer's."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from dotmac_kernel.display import company_day
from dotmac_kernel.lists import ListContext
from sqlalchemy import select

from dotmac_usage_rating.models import UsageAllowance


class HandOver:
    def preview(
        self, ctx: ListContext, service_id: UUID, subscription_id: UUID
    ) -> Sequence[tuple[str, str]]:
        return ()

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
        today = company_day(ctx.db, ctx.tenant_id, ctx.now)
        allowances = ctx.db.scalars(
            select(UsageAllowance)
            .where(
                UsageAllowance.tenant_id == ctx.tenant_id,
                UsageAllowance.service_id == service_id,
            )
            .order_by(UsageAllowance.effective_from)
        ).all()
        begun = [row for row in allowances if row.effective_from <= today]
        for row in [*begun[-1:], *allowances[len(begun) :]]:
            row.customer_id = new_customer
        ctx.db.flush()


__all__ = ["HandOver"]
