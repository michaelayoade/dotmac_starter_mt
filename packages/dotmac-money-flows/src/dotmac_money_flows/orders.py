"""Money for one order, by a signed-in person: money set aside, used on the
invoice, given back, and what stands.

Each call is billing's commands one after another in the caller's save, so each
right asked is the person's. ``key`` is the screen's command key.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Final
from uuid import UUID

from dotmac_billing import (
    AcceptSettlementV1,
    AllocationCommand,
    BillingPorts,
    CreditInvoice,
    SaleMoneyV1,
    money_of_sale,
)
from dotmac_kernel.audit_record import signed_in_person
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_zone
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import Money

from dotmac_money_flows._billing_road import actor_of, run_billing
from dotmac_money_flows._order_hold import SOURCE, hold_for_order
from dotmac_money_flows.charging import _documents
from dotmac_money_flows.jobs import settle_ports
from dotmac_money_flows.pay_back import ask_for_order

#: A person's own word that the money arrived. Not in the general policy: it is
#: accepted here alone, where billing's command asks the person the right to
#: record payments.
BY_HAND: Final = "MANUAL"


def take_order_deposit(
    ctx: ListContext,
    order_id: UUID,
    received: AcceptSettlementV1,
    key: str,
    *,
    source_kind: str = "order",
) -> UUID:
    """Receive a deposit and set all of it aside for the order. Returns the
    settlement id; its number is the receipt's.

    A deposit recorded by hand (``BY_HAND``) is a signed-in person's; no job
    may say that money arrived."""
    scope = TenantScope(ctx.tenant_id)
    accepted = (
        settle_ports().policy.read(ctx.db, scope=scope).accepted_confirmation_sources
    )
    if (
        received.confirmation_evidence == BY_HAND
        and signed_in_person(ctx.db) is not None
    ):
        accepted = accepted | {BY_HAND}
    settlement_id = run_billing(
        ctx.db,
        scope,
        "billing.payment.receive",
        received,
        key=f"{key}:receive",
        at=ctx.now,
        ports=BillingPorts(confirmation_evidence=accepted),
    )
    hold_for_order(
        ctx.db,
        scope,
        received.billing_account_id,
        settlement_id,
        received.amount,
        order_id,
        key=f"{key}:hold",
        at=ctx.now,
        source_kind=source_kind,
    )
    return settlement_id


def use_order_deposit(
    ctx: ListContext, settlement_id: UUID, invoice_id: UUID, amount: Money, key: str
) -> UUID:
    """Use the money set aside on the order's invoice, which may be bigger."""
    scope = TenantScope(ctx.tenant_id)
    return run_billing(
        ctx.db,
        scope,
        "billing.earmark.use",
        AllocationCommand(
            settlement_id=settlement_id,
            document_id=invoice_id,
            amount=amount,
            occurred_at=ctx.now,
            source_ref=key,
        ),
        key=key,
        at=ctx.now,
    )


def refund_order(
    ctx: ListContext,
    invoice_id: UUID,
    settlement_id: UUID,
    amount: Money,
    reason: str,
    key: str,
    *,
    at: datetime | None = None,
    order_id: UUID | None = None,
    source_kind: str = "order",
) -> tuple[UUID, UUID]:
    """A credit note on the order's invoice and that money back, both or
    neither. Returns (credit note, refund). ``at`` is the day asked for; asking
    again must give the same one. ``order_id``: the order that is cancelled;
    money set aside for it alone then needs no further right."""
    scope = TenantScope(ctx.tenant_id)
    when = at or ctx.now
    documents = _documents()
    ports = BillingPorts(numbering=documents.numbering)
    actor = actor_of(ctx.db)
    note = run_billing(
        ctx.db,
        scope,
        "billing.invoice.credit",
        CreditInvoice(
            invoice_id=invoice_id,
            total=amount,
            occurred_at=when,
            source_ref=f"{key}:credit",
            reason=reason,
            actor_ref=actor,
        ),
        key=f"{key}:credit",
        at=ctx.now,
        ports=ports,
    )
    # owed to them now; gone only when a person records how it was sent
    refund = ask_for_order(
        ctx,
        settlement_id,
        amount,
        reason,
        f"{key}:refund",
        of_order=None if order_id is None else (SOURCE, source_kind, str(order_id)),
        at=when,
    )
    return note, refund


def give_back_order_money(
    ctx: ListContext,
    order_id: UUID,
    settlement_id: UUID,
    amount: Money,
    reason: str,
    key: str,
    *,
    source_kind: str = "order",
) -> UUID:
    """A deposit no invoice has used is owed back, without a credit note: free
    money first, the order's own set-aside money without a further right. Money
    that pays an invoice is refused (``refund_order`` credits it). The same key
    asks once. Returns billing's "asked" step."""
    # the day, not the moment: what is stored is the same however often asked
    today = ctx.now.astimezone(company_zone(ctx.db, ctx.tenant_id))
    return ask_for_order(
        ctx,
        settlement_id,
        amount,
        reason,
        f"{key}:refund",
        of_order=(SOURCE, source_kind, str(order_id)),
        at=today.replace(hour=0, minute=0, second=0, microsecond=0),
    )


def order_money(
    ctx: ListContext,
    order_id: UUID,
    currency: str,
    minor_units: int,
    line_ids: Sequence[UUID] = (),
) -> SaleMoneyV1 | None:
    """Charged, paid, given back and still set aside for one order: its money is
    set aside under the order, its charges are each under a line (``line_ids``).
    None: not known, an invoice of it also asks for something else."""
    return money_of_sale(
        ctx.db,
        ctx.tenant_id,
        (SOURCE, str(order_id), [str(line) for line in line_ids]),
        currency=currency,
        minor_units=minor_units,
    )
