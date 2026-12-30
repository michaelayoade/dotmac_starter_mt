"""What shows a month is done, for a duty calendar. It reads and never acts."""

from __future__ import annotations

from datetime import date
from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import Partner
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_accounting.contracts import PeriodStatus
from dotmac_accounting.models import FiscalPeriod


def month_closed(
    db: Session, tenant_id: UUID, duty_id: UUID, start: date, end: date
) -> str:
    """done, not_done, or cant_tell when there is no month of these days."""
    months = db.scalars(
        select(FiscalPeriod.status).where(
            FiscalPeriod.tenant_id == tenant_id,
            FiscalPeriod.is_adjustment.is_(False),
            FiscalPeriod.start_date <= end,
            FiscalPeriod.end_date >= start,
        )
    ).all()
    if not months:
        return "cant_tell"
    shut = (PeriodStatus.SOFT_CLOSED, PeriodStatus.LOCKED)
    return "done" if all(status in shut for status in months) else "not_done"


class _Figures:
    """``compliance_reporting.figures_open``: what keeps the figures of some
    days from being complete."""

    def open_in(
        self, db: Session, tenant_id: UUID, first: date, last: date
    ) -> list[str]:
        from dotmac_accounting.month_end import standing

        found = standing(db, tenant_id, first, last)
        said = [f"{x.label}: {len(x.items)}" for x in found]
        # the duty's id is not used by the question
        if month_closed(db, tenant_id, tenant_id, first, last) != "done":
            said.insert(0, "the accounting months are not all closed")
        return said


FIGURES: Final = Partner("accounting", _Figures())


class _Proof:
    """What the duty calendar asks of a proof: a label and ``check``."""

    label: Final = "Month closed"
    check: Final = staticmethod(month_closed)


PROOF: Final = Partner("month_closed", _Proof())

__all__ = ["FIGURES", "PROOF", "month_closed"]
