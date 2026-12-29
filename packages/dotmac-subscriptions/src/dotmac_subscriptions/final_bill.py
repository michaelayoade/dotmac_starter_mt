"""Subscriptions' part of a customer's final bill (``billing.final_bill``): what
ended services used and nobody has asked, one-time prices included. A person
presses it after seeing it, so it does not wait for charging to be on."""

from __future__ import annotations

from datetime import timedelta
from typing import Final
from uuid import UUID

from dotmac_kernel.commands import Key
from dotmac_kernel.display import company_day
from dotmac_kernel.lists import ListContext

from dotmac_subscriptions.charges import final_charges, hold_ended
from dotmac_subscriptions.money import (
    Charge,
    ask_for_charges,
    charged_here,
    may_have_been_billed,
)


def _words(ctx: ListContext, charge: Charge) -> str:
    if charge.starts_at is None or charge.ends_at is None:
        return charge.description
    first = company_day(ctx.db, ctx.tenant_id, charge.starts_at)
    # the end is the moment after the last day
    last = company_day(
        ctx.db, ctx.tenant_id, charge.ends_at - timedelta(microseconds=1)
    )
    return f"{charge.description}, {first:%d %b %Y} to {last:%d %b %Y}"


class _FinalBill:
    def hold(self, ctx: ListContext, account_id: UUID) -> None:
        """The services before the account, the order the charge run takes."""
        hold_ended(ctx.db, ctx.tenant_id, account_id)

    def lines(self, ctx: ListContext, account_id: UUID) -> list[tuple[str, str]]:
        """By reading only."""
        skipped: list[tuple[str, str]] = []
        charges = final_charges(ctx, account_id, saving=False, skipped=skipped)
        return [
            (
                _words(ctx, charge),
                f"{charge.price.currency.code} {charge.price.amount:,.2f}"
                + ("" if charge.price_includes_tax else " before tax")
                + (
                    ". Waits: it may have been billed before the restore"
                    if may_have_been_billed(ctx.db, ctx.tenant_id, charge)
                    else ""
                ),
            )
            for charge in charges
        ] + [(what, f"not billed: {why}") for what, why in skipped]

    def bill(self, ctx: ListContext, account_id: UUID) -> None:
        charges = final_charges(ctx, account_id, saving=True)
        if charges:
            ask_for_charges(
                ctx,
                charges,
                Key("form", f"final_bill:{account_id}:{ctx.now.isoformat()}"),
            )


    def still_waiting(self, ctx: ListContext, account_id: UUID) -> list[str]:
        """Asked after every part has billed: what would be missing from the
        closing statement and no waiting charge names (D-1903)."""
        if not charged_here():
            return []  # another system bills: nothing here says what it did
        left: list[tuple[str, str]] = []
        final_charges(ctx, account_id, saving=False, blocking=left)
        return [f"{what}: {why}" for what, why in left]


FINAL_BILL: Final = _FinalBill()

__all__ = ["FINAL_BILL"]
