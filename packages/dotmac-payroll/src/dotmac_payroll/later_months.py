"""Taking back a month when later ones are already made: what stands is shown,
and the person decides. Nothing later is changed by it."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from dotmac_kernel.lists import ListContext, Worked
from sqlalchemy import select

from dotmac_payroll.models import PayrollCalculation, PayrollRun
from dotmac_payroll.records import Payslip


def paid_after(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> Worked:
    slip = ctx.db.get(Payslip, UUID(str(record_id)))
    if slip is None or slip.tenant_id != ctx.tenant_id:
        return Worked()
    later = ctx.db.execute(
        select(Payslip.period_start, Payslip.period_end, PayrollCalculation.net_amount)
        .join(PayrollCalculation, PayrollCalculation.id == Payslip.calculation_id)
        .join(PayrollRun, PayrollRun.id == PayrollCalculation.run_id)
        .where(
            PayrollRun.status != "cancelled",
            Payslip.tenant_id == ctx.tenant_id,
            Payslip.employee_ref == slip.employee_ref,
            Payslip.period_start > slip.period_end,
            Payslip.reversed_at.is_(None),
        )
        .order_by(Payslip.period_start)
    ).all()
    if not later:
        return Worked()
    rows = tuple(
        (f"{start.isoformat()} to {end.isoformat()}", f"{net:,.2f}")
        for start, end, net in later
    )
    said = (
        "These stay as they are. Make this month again; a difference is settled "
        "on a later pay."
    )
    return Worked(
        columns=("Already made after this one", "Net pay"), rows=(*rows, (said, ""))
    )


__all__ = ["paid_after"]
