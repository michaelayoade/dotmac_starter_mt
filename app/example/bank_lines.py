"""The bank statement's side of a transfer slip, for the example company: read
the line, and tie it to the money by banking's own commands."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from dotmac_banking import (
    CashObservationInput,
    MatchInput,
    StatementLineDirection,
    accept_match,
    locks_to_match,
    record_cash_observation,
)
from dotmac_banking.models import BankAccount, BankStatement, BankStatementLine
from dotmac_kernel.commands import Key, lock_together
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import Money, currency
from dotmac_money_flows.provider_money import BankLine, bind_bank_lines
from sqlalchemy import select


def _row(ctx: ListContext, line_id: UUID) -> Any:
    return ctx.db.execute(
        select(BankStatementLine, BankAccount)
        .join(BankStatement, BankStatement.id == BankStatementLine.statement_id)
        .join(BankAccount, BankAccount.id == BankStatement.account_id)
        .where(
            BankStatementLine.tenant_id == ctx.tenant_id,
            BankStatementLine.id == line_id,
        )
    ).one_or_none()


class _Lines:
    def line(self, ctx: ListContext, line_id: UUID) -> BankLine | None:
        found = _row(ctx, line_id)
        if found is None:
            return None
        line, account = found
        return BankLine(
            line.transaction_date,
            Money.of(line.amount, currency(account.currency_code)),
            str(line.direction) == "credit",
            line.is_matched,
        )

    def words(self, ctx: ListContext, line_id: UUID) -> tuple[str, str]:
        found = _row(ctx, line_id)
        if found is None:
            return "", ""
        line, _ = found
        said = " — ".join(
            part
            for part in (line.counterparty, line.description, line.reference)
            if part
        )
        return said, line.reference or ""

    def locks(self, ctx: ListContext, line_id: UUID) -> list[tuple[Any, Any, Any]]:
        found = _row(ctx, line_id)
        return [] if found is None else locks_to_match(found[1].id, line_id)

    def tie(self, ctx: ListContext, line_id: UUID, source_ref: str) -> None:
        line, account = _row(ctx, line_id)
        amount = Money.of(line.amount, currency(account.currency_code))
        # every row of banking before the first command of the save
        lock_together(ctx, locks_to_match(account.id, line_id))
        seen = record_cash_observation(
            ctx,
            CashObservationInput(
                account_id=account.id,
                effective_on=line.transaction_date,
                direction=StatementLineDirection("credit"),
                amount=amount,
                source_ref=source_ref,
                source_version="1",
                evidence_ref=source_ref,
                description="Transfer",
                reference=line.reference,
            ),
            key=Key("form", source_ref),
        )
        accept_match(
            ctx,
            MatchInput(line_id, ((seen.record_id, amount),)),
            key=Key("form", f"{source_ref}:match"),
        )


def install() -> None:
    bind_bank_lines(_Lines())
