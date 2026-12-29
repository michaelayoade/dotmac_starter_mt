"""Whether the bank is reconciled for a period. It reads and never acts."""

from __future__ import annotations

from datetime import date
from typing import Final
from uuid import UUID

from dotmac_kernel.contributions import Partner
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_banking.models import BankStatement, BankStatementLine, Reconciliation


def month_reconciled(
    db: Session, tenant_id: UUID, duty_id: UUID, start: date, end: date
) -> str:
    """done: every statement of the days has an approved reconciliation and no
    unmatched line. cant_tell: there is no statement."""
    statements = db.scalars(
        select(BankStatement.id).where(
            BankStatement.tenant_id == tenant_id,
            BankStatement.period_start <= end,
            BankStatement.period_end >= start,
        )
    ).all()
    if not statements:
        return "cant_tell"
    unmatched = db.scalar(
        select(BankStatementLine.id)
        .where(
            BankStatementLine.tenant_id == tenant_id,
            BankStatementLine.statement_id.in_(statements),
            BankStatementLine.is_matched.is_(False),
            BankStatementLine.check_state != "double",
        )
        .limit(1)
    )
    approved = set(
        db.scalars(
            select(Reconciliation.statement_id).where(
                Reconciliation.tenant_id == tenant_id,
                Reconciliation.statement_id.in_(statements),
                Reconciliation.status == "approved",
            )
        )
    )
    done = unmatched is None and approved == set(statements)
    return "done" if done else "not_done"


class _Proof:
    """What the duty calendar asks of a proof: a label and ``check``."""

    label: Final = "Month reconciled"
    check: Final = staticmethod(month_reconciled)


PROOF: Final = Partner("month_reconciled", _Proof())

__all__ = ["PROOF", "month_reconciled"]
