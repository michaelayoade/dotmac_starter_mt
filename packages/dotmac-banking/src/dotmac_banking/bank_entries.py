"""Money another module says reached an account, kept as an entry the bank line
is matched with; and that entry taken back. Contributed to
``money_flows.bank_entries``; the person needs banking's own right."""

from __future__ import annotations

from datetime import date
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.commands import Key
from dotmac_kernel.contributions import Partner
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import Money

from dotmac_banking.contracts import CashObservationInput, StatementLineDirection


class _BankEntries:
    def record_in(
        self,
        ctx: ListContext,
        account_id: UUID,
        *,
        day: date,
        amount: Money,
        source_ref: str,
        description: str,
        reference: str,
    ) -> None:
        # here, not at the top: the commands load the manifest, which loads this
        from dotmac_banking.commands import record_cash_observation

        record_cash_observation(
            ctx,
            CashObservationInput(
                account_id=account_id,
                effective_on=day,
                direction=StatementLineDirection("credit"),
                amount=amount,
                source_ref=source_ref,
                source_version="1",
                evidence_ref=source_ref,
                description=description,
                reference=reference,
            ),
            key=Key("form", source_ref),
        )

    def has_entry(self, ctx: ListContext, source_ref: str) -> bool:
        from dotmac_banking.commands import standing_observation

        return standing_observation(ctx.db, ctx.tenant_id, source_ref) is not None

    def account_of_entry(self, ctx: ListContext, source_ref: str) -> UUID | None:
        """The bank account the source's standing entry is on."""
        from dotmac_banking.commands import standing_observation
        from dotmac_banking.models import CashAccountObservation

        entry = standing_observation(ctx.db, ctx.tenant_id, source_ref)
        if entry is None:
            return None
        row = ctx.db.get(CashAccountObservation, entry)
        return None if row is None else row.account_id

    def locks_to_take_back(self, ctx: ListContext, source_ref: str) -> list[Any]:
        """What `take_back` will lock, for `lock_together`."""
        from dotmac_banking.commands import locks_to_withdraw, standing_observation

        entry = standing_observation(ctx.db, ctx.tenant_id, source_ref)
        return [] if entry is None else locks_to_withdraw(entry)

    def named(self, ctx: ListContext, account_id: UUID) -> tuple[str, str]:
        """(its code, its account in these books or "")."""
        from dotmac_banking.models import BankAccount

        row = ctx.db.get(BankAccount, account_id)
        if row is None or row.tenant_id != ctx.tenant_id:
            raise ValueError("there is no such bank account")
        return row.account_code, row.cash_account_ref or ""

    def taken_otherwise(
        self,
        ctx: ListContext,
        account_id: UUID,
        *,
        day: date,
        amount: Money,
        source_ref: str,
    ) -> bool:
        """A line of this account for that sum, around that day, is matched
        with something else than the source's own entry: the bank's side of it
        is accounted for already."""
        from dotmac_banking.commands import line_taken_otherwise

        return line_taken_otherwise(
            ctx.db,
            ctx.tenant_id,
            account_id,
            day=day,
            amount=amount.amount,
            source_ref=source_ref,
        )

    def take_back(self, ctx: ListContext, source_ref: str, why: str) -> None:
        """Banking refuses while something is matched with the entry."""
        from dotmac_banking.commands import (
            standing_observation,
            withdraw_cash_observation,
        )

        entry = standing_observation(ctx.db, ctx.tenant_id, source_ref)
        if entry is not None:
            withdraw_cash_observation(
                ctx, entry, reason=why, key=Key("form", f"{source_ref}:back")
            )


PARTNER: Final = Partner("banking", _BankEntries())
