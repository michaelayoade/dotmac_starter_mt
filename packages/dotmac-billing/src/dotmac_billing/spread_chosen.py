"""Unused money of an account on the invoices a person picks: oldest first, never
more on one than is open, the rest stays unused. Shown before it is done; all of
them or none.

No screen: the framework has no question answered by ticking several records."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.action_preview import Worked, confirm_worked
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ActionRefused, ListContext

from dotmac_billing import holds, models, money_buttons, service
from dotmac_billing.commands import ApplyAvailableCreditCommand


def unused_money(ctx: ListContext, account_id: UUID) -> Decimal:
    """What of the account's money nothing holds and no invoice has used."""
    scope = TenantScope(ctx.tenant_id)
    if holds.held_total(ctx.db, scope, account_id):
        return holds.free_money(ctx.db, scope=scope, account_id=account_id)
    return money_buttons._unused_lane(ctx, account_id)


def open_to_pay(ctx: ListContext, invoice: Any) -> tuple[Decimal, Decimal]:
    """``(open, what money may be put on it)``: less expected withholding and
    what waits to be credited."""
    scope = TenantScope(ctx.tenant_id)
    open_now = service._document_outstanding(ctx.db, scope=scope, document=invoice)
    room = open_now - service._undischarged_frozen_withholding(
        ctx.db, scope=scope, document_id=invoice.id
    )
    return open_now, room - service._awaiting_credit(ctx.db, scope, invoice.id)


def _plan(
    ctx: ListContext, account_id: UUID, invoice_ids: Sequence[UUID]
) -> tuple[list[tuple[Any, Decimal, Decimal]], Decimal]:
    """``(invoice, open, put on it)`` oldest first, and the unused money left."""
    invoices = [
        money_buttons._row(ctx, models.BillingDocument, each)
        for each in dict.fromkeys(invoice_ids)
    ]
    if not invoices:
        raise ActionRefused(money_buttons._NOT_POSSIBLE)
    if any(
        i.billing_account_id != account_id
        or i.document_kind != "invoice"
        or i.issued_at is None
        for i in invoices
    ):
        raise ActionRefused(money_buttons._NOT_POSSIBLE)
    # money is in one currency per press
    if len({i.currency for i in invoices}) != 1:
        raise ActionRefused(money_buttons._NOT_POSSIBLE)
    left = unused_money(ctx, account_id)
    if left <= 0:
        raise ActionRefused(money_buttons._NOTHING_UNUSED)
    found = []
    for invoice in sorted(invoices, key=lambda i: (i.issued_at, str(i.id))):
        open_now, room = open_to_pay(ctx, invoice)
        put = max(min(room, left), Decimal(0))
        left -= put
        found.append((invoice, open_now, put))
    if not any(put for _, _, put in found):
        raise ActionRefused(money_buttons._AMOUNT)
    return found, left


def chosen_works(
    ctx: ListContext, account_id: UUID, invoice_ids: Sequence[UUID]
) -> Worked:
    found, left = _plan(ctx, account_id, invoice_ids)
    places = found[0][0].minor_units
    code = found[0][0].currency
    return Worked(
        columns=("Invoice", "Put on it", "Left open"),
        rows=(
            *(
                (
                    invoice.document_number,
                    money_buttons._said(put, places),
                    money_buttons._said(open_now - put, places),
                )
                for invoice, open_now, put in found
            ),
            ("Unused money left", money_buttons._said(left, places), ""),
        ),
        totals=((f"Used {code}", sum((p for _, _, p in found), Decimal(0))),),
    )


def use_on_chosen(
    ctx: ListContext,
    account_id: UUID,
    invoice_ids: Sequence[UUID],
    *,
    right: str = "",
    press: str = "",
) -> None:
    money_buttons._lock(ctx, account_id)
    found, _ = _plan(ctx, account_id, invoice_ids)
    confirm_worked()
    for invoice, _, put in found:
        if not put:
            continue
        money_buttons._run(
            ctx,
            "billing.payment.spread",
            ApplyAvailableCreditCommand(
                billing_account_id=account_id,
                document_id=invoice.id,
                amount=money_buttons._money(put, invoice),
                occurred_at=ctx.now,
                source_ref=f"form:{press or ctx.key}:{invoice.id.hex}",
            ),
            part=invoice.id.hex,
            right=right,
            press=press,
        )


__all__ = ["chosen_works", "open_to_pay", "unused_money", "use_on_chosen"]
