"""What the visits of a project have cost: the installers' approved amounts."""

from __future__ import annotations

from decimal import Decimal
from typing import Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.lists import ListContext

from dotmac_work_orders.billing import billed_visits
from dotmac_work_orders.definitions import EARNING_APPROVE
from dotmac_work_orders.models import WorkOrder


class VisitEarnings:
    """An entry of ``projects.costs``. A visit on a booked supplier bill is
    counted there, and our own employee's amount stands apart."""

    label: Final = "Installers"
    right: Final = EARNING_APPROVE
    own_staff: Final[bool] = False

    def totals(self, ctx: ListContext, project_id: UUID) -> list[tuple[str, Decimal]]:
        where = [
            WorkOrder.tenant_id == ctx.tenant_id,
            WorkOrder.project_id == project_id,
            WorkOrder.earning_approved_at.is_not(None),
            WorkOrder.earning_own_staff.is_(self.own_staff),
        ]
        if billed := billed_visits(ctx.db, ctx.tenant_id):
            where.append(WorkOrder.id.not_in(billed))
        rows = ctx.db.execute(
            sa.select(WorkOrder.earning_currency, sa.func.sum(WorkOrder.earning_amount))
            .where(*where)
            .group_by(WorkOrder.earning_currency)
            .order_by(WorkOrder.earning_currency)
        ).all()
        return [(str(currency), Decimal(total)) for currency, total in rows]


class OwnStaffEarnings(VisitEarnings):
    label: Final = "Own installers, to be paid through salary"
    own_staff: Final = True
