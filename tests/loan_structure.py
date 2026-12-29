"""A pay structure that takes loan instalments, for a walk that lends: money
is lent only where a payslip will take it back."""

from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import UUID, uuid4

from dotmac_kernel.money import Currency
from dotmac_payroll import service
from dotmac_payroll.contracts import PayComponentInput, PayRuleInput
from dotmac_payroll.records import ComponentSource, Source
from sqlalchemy.orm import Session


def takes_instalments(
    db: Session,
    *,
    tenant_id: UUID,
    person: str,
    first: date,
    currency: Currency | None = None,
) -> None:
    code = f"loans-{uuid4().hex[:8]}"
    component = service.create_pay_component(
        db,
        tenant_id=tenant_id,
        command=PayComponentInput(
            component_code=code,
            name=code,
            kind="deduction",
            expense_account_ref=None,
            liability_account_ref="made-up",
            liability_destination_ref="made-up",
        ),
    )
    structure = service.create_pay_structure(
        db,
        tenant_id=tenant_id,
        code=code,
        name=code,
        currency=currency or Currency("NGN", 2),
    )
    revision = service.publish_pay_structure_revision(
        db,
        tenant_id=tenant_id,
        structure_id=structure.id,
        version=1,
        effective_from=first,
        effective_to=None,
        net_payable_account_ref="made-up",
        rules=(
            PayRuleInput(
                component_id=component.id,
                sequence=1,
                calculation_method="input",
                fixed_amount=None,
                rate=None,
                basis_component_ids=(),
                prorates=False,
                settlement_mode="internal_recovery",
            ),
        ),
        published_by_id=uuid4(),
        published_at=datetime.now(UTC),
    )
    service.assign_employee_pay_structure(
        db,
        tenant_id=tenant_id,
        employee_ref=person,
        revision_id=revision.id,
        effective_from=first,
        effective_to=None,
        source_ref="made-up",
        source_version="1",
    )
    db.add(
        ComponentSource(tenant_id=tenant_id, component_code=code, source=Source.LOANS)
    )
    db.flush()
