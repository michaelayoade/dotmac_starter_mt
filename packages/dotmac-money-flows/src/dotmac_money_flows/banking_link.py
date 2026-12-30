"""Money-flows with Banking: the statement line, the notes of money and the
match. Banking's rules stay Banking's."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Any
from uuid import UUID

from dotmac_banking import (
    CashObservationInput,
    MatchInput,
    StatementLineDirection,
    accept_match,
    locks_to_match,
    locks_to_unmatch,
    money_line,
    record_cash_observation,
    standing_observation,
    undo_match,
    withdraw_cash_observation,
)
from dotmac_billing import PROVIDER_MONEY_TABLES_OF_BILLING
from dotmac_kernel.commands import Key
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.lists import ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.money import Money
from dotmac_kernel.money_checks import MoneyCheck, register_money_checks
from dotmac_payments import PROVIDER_MONEY_TABLES_OF_PAYMENTS
from sqlalchemy.orm import Session

from dotmac_money_flows.bank import BANK
from dotmac_money_flows.ledger_compare import differing_rows


class _Banking:
    def line(self, ctx: ListContext, line_id: UUID) -> Any:
        return money_line(ctx, line_id)

    def noted(self, db: Session, tenant_id: UUID, source_ref: str) -> bool:
        return standing_observation(db, tenant_id, source_ref) is not None

    def locks_to_match(self, account_id: UUID, line_id: UUID) -> list[Any]:
        return list(locks_to_match(account_id, line_id))

    def locks_to_unmatch(self, decision_id: UUID, notes: Sequence[UUID]) -> list[Any]:
        return list(locks_to_unmatch(decision_id, notes))

    def note_money_in(
        self,
        ctx: ListContext,
        *,
        account_id: UUID,
        on: date,
        amount: Money,
        source_ref: str,
        source_version: str,
        description: str,
        reference: str | None,
        key: Key,
    ) -> UUID:
        return record_cash_observation(
            ctx,
            CashObservationInput(
                account_id=account_id,
                effective_on=on,
                direction=StatementLineDirection("credit"),
                amount=amount,
                source_ref=source_ref,
                source_version=source_version,
                evidence_ref=source_ref,
                description=description,
                reference=reference,
            ),
            key=key,
        ).record_id

    def accept(
        self,
        ctx: ListContext,
        line_id: UUID,
        allocations: Sequence[tuple[UUID, Money]],
        *,
        key: Key,
    ) -> UUID:
        return accept_match(
            ctx, MatchInput(line_id, tuple(allocations)), key=key
        ).record_id

    def undo_match(
        self, ctx: ListContext, decision_id: UUID, *, reason: str, key: Key
    ) -> None:
        undo_match(ctx, decision_id, reason=reason, key=key)

    def withdraw(
        self, ctx: ListContext, observation_id: UUID, *, reason: str, key: Key
    ) -> None:
        withdraw_cash_observation(ctx, observation_id, reason=reason, key=key)


#: Its right is Banking's, so it is there only with this link.
register_money_checks(
    MoneyCheck(
        "money_flows.provider_ledger_differs",
        0,
        "money_flows",
        "banking.reconciliation.prepare",
        "Look at a bank account's page: the provider's figures and causes are there.",
        rows=differing_rows,
        tables=(
            *PROVIDER_MONEY_TABLES_OF_PAYMENTS,
            *PROVIDER_MONEY_TABLES_OF_BILLING,
        ),
    ),
)


module = ModuleManifest(
    code="money_flows_banking",
    version="0.1.0",
    joins=("money_flows", "banking"),
    effects=("none",),
    contributions=(Contribution(BANK, Partner("money_flows_banking", _Banking())),),
)

__all__ = ["module"]
