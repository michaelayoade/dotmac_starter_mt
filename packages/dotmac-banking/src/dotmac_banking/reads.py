"""Two reads another module asks of banking, so it never reads the tables."""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_banking.models import (
    BankAccount,
    BankStatement,
    BankStatementLine,
    CashAccountObservation,
    MatchAllocation,
    MatchDecision,
)


def line_with_account(
    db: Session, tenant_id: UUID, line_id: UUID
) -> tuple[Any, Any] | None:
    """A statement line and the account it stands on. Asks no right: the caller
    asks `ask_private` before it says anything of the line."""
    found = db.execute(
        select(BankStatementLine, BankAccount)
        .join(BankStatement, BankStatement.id == BankStatementLine.statement_id)
        .join(BankAccount, BankAccount.id == BankStatement.account_id)
        .where(
            BankStatementLine.tenant_id == tenant_id,
            BankStatementLine.id == line_id,
        )
    ).one_or_none()
    return None if found is None else (found[0], found[1])


def payout_waits(
    db: Session, tenant_id: UUID, account_id: UUID, amount: Decimal
) -> bool:
    """A payout noted on this account, of this amount, that no standing match
    has taken."""
    taken = (
        select(MatchAllocation.observation_id)
        .join(MatchDecision, MatchDecision.id == MatchAllocation.decision_id)
        .where(
            MatchAllocation.tenant_id == tenant_id,
            MatchDecision.status == "accepted",
        )
    )
    noted = CashAccountObservation
    return (
        db.scalar(
            select(noted.id)
            .where(
                noted.tenant_id == tenant_id,
                noted.account_id == account_id,
                noted.source_ref.like("payments.payout:%"),
                noted.status == "standing",
                noted.direction == "credit",
                noted.amount == amount,
                noted.id.not_in(taken),
            )
            .limit(1)
        )
        is not None
    )


__all__ = ["line_with_account", "payout_waits"]
