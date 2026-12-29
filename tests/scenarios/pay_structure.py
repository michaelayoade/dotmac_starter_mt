"""A pay structure published and given to a person: every component's amount
is the one agreed for the person."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime
from uuid import UUID

from dotmac_kernel.lists import ListContext
from dotmac_payroll import service
from dotmac_payroll.contracts import PayRuleInput
from dotmac_payroll.models import PayStructureRevision
from sqlalchemy import select


def publish(
    ctx: ListContext,
    structure_id: UUID,
    first: date,
    net_payable_account_ref: str,
    component_ids: Sequence[UUID],
) -> None:
    service.publish_pay_structure_revision(
        ctx.db,
        tenant_id=ctx.tenant_id,
        structure_id=structure_id,
        version=1,
        effective_from=first,
        effective_to=None,
        net_payable_account_ref=net_payable_account_ref,
        rules=tuple(
            PayRuleInput(
                component_id=component_id,
                sequence=order,
                calculation_method="input",
                fixed_amount=None,
                rate=None,
                basis_component_ids=(),
                prorates=False,
            )
            for order, component_id in enumerate(component_ids, 1)
        ),
        published_by_id=UUID(ctx.actor_id),
        published_at=datetime.now(UTC),
    )


def assign(ctx: ListContext, person: UUID, first: date) -> None:
    """Gives ``person`` the organisation's one published revision."""
    service.assign_employee_pay_structure(
        ctx.db,
        tenant_id=ctx.tenant_id,
        employee_ref=str(person),
        revision_id=ctx.db.scalars(
            select(PayStructureRevision.id).where(
                PayStructureRevision.tenant_id == ctx.tenant_id
            )
        ).one(),
        effective_from=first,
        effective_to=None,
        source_ref="walk",
        source_version="1",
    )
