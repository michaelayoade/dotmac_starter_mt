"""Money recorded for one named invoice: that invoice first, in the same save.
What it doesn't take stays unused money."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key, run_command
from dotmac_kernel.money import Money
from sqlalchemy import select

from dotmac_billing import models, service
from dotmac_billing.commands import ApplyAvailableCreditCommand

NO_SUCH_INVOICE = "No open invoice with that number on this account"


def put_on_invoice(
    ctx: Any,
    command: Any,
    *,
    account_id: UUID,
    number: str,
    amount: Money,
    paid_at: datetime,
    source_ref: str,
) -> Money | None:
    """Put as much of ``amount`` on invoice ``number`` as it still asks, by
    ``command`` (``billing.payment.spread``) under the person's own right.
    Money that covers all that is open pays it whole, and then nothing is
    expected to be withheld. Less than that leaves the expected part open.
    ``None``: no such open invoice on this account; nothing is done."""
    scope = TenantScope(ctx.tenant_id)
    document = models.BillingDocument
    found = ctx.db.execute(
        select(document.id, document.issued_at).where(
            document.tenant_id == ctx.tenant_id,
            document.billing_account_id == account_id,
            document.document_kind == "invoice",
            document.lifecycle == "issued",
            document.document_number == number.strip(),
        )
    ).first()
    if found is None:
        return None
    # the figures billing.payment.spread itself judges the amount by
    row = ctx.db.get(document, found.id)
    open_now = service._document_outstanding(ctx.db, scope=scope, document=row)
    open_now -= service._awaiting_credit(ctx.db, scope, found.id)
    if open_now <= 0 or row.currency != amount.currency.code:
        return None
    expected = service._undischarged_frozen_withholding(
        ctx.db, scope=scope, document_id=found.id
    )
    whole = expected > 0 and amount.amount >= open_now
    part = open_now if whole else min(open_now - expected, amount.amount)
    if part <= 0:  # all of it is expected to be withheld: the money stays unused
        return Money(Decimal(0), amount.currency)
    put = Money(part, amount.currency)
    run_command(
        ctx,
        command,
        ApplyAvailableCreditCommand(
            billing_account_id=account_id,
            document_id=found.id,
            amount=put,
            occurred_at=max(found.issued_at, paid_at),
            source_ref=source_ref,
            named_payment=whole,
        ),
        Key("form", source_ref),
    )
    return put


__all__ = ["NO_SUCH_INVOICE", "put_on_invoice"]
