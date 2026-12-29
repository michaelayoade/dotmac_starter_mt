"""The pay link for an order, and the money on its way by it. A link: it runs only
where sales, billing, money-flows and payments all run; without it an order
says in the company's words how to pay.
"""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

import dotmac_money_flows.pay_link  # noqa: F401 - the order page's two functions
from dotmac_customers import party_of
from dotmac_customers.money_people import money_parties
from dotmac_kernel.access_links import LinkError, make_link
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.channels import known_emails
from dotmac_kernel.contributions import link_on
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.page_addresses import outside_address
from dotmac_money_flows import accounts_of
from dotmac_payments.contracts import PaymentIntentStatus, TransferProofState
from dotmac_payments.models import PaymentIntent, PaymentTransferProof
from dotmac_payments.provider import waiting_money
from sqlalchemy import select

from dotmac_sales import billed, paid
from dotmac_sales.billed import ORDER_PAY
from dotmac_sales.models import SalesOrder
from dotmac_sales.settings import ORDER_PAY_LINK

CODE: Final = "sales_pay_link"


def _pay_link(db: Any, tenant_id: UUID, order: SalesOrder) -> str | None:
    """A new link as a whole address; None without a payment connection,
    something to pay, or the application's address."""
    if not link_on(db, tenant_id, CODE):
        return None
    if ORDER_PAY.show(db, tenant_id, order.id) is None:
        return None
    try:
        path = make_link(
            db,
            tenant_id=tenant_id,
            purpose=ORDER_PAY.code,
            record_id=order.id,
            by=None,
        )
    except LinkError:
        return None
    address = outside_address(db, tenant_id, path)
    return address if address.startswith("http") else None


def _money_coming(db: Any, tenant_id: UUID, order: SalesOrder) -> bool:
    """A payment started for the order (open, or confirmed and not yet booked)
    or a transfer proof nobody has judged: the order must not end by itself."""
    return (
        db.scalar(
            select(PaymentIntent.id)
            .outerjoin(
                PaymentTransferProof,
                (PaymentTransferProof.tenant_id == PaymentIntent.tenant_id)
                & (PaymentTransferProof.intent_id == PaymentIntent.id),
            )
            .where(
                PaymentIntent.tenant_id == tenant_id,
                PaymentIntent.target_reference == f"order:{order.id}",
                PaymentIntent.status.in_(
                    (PaymentIntentStatus.PENDING, PaymentIntentStatus.CONFIRMED)
                )
                | (PaymentTransferProof.state == TransferProofState.SUBMITTED),
            )
            .limit(1)
        )
        is not None
    )


def _waiting_on_account(db: Any, tenant_id: UUID, order: SalesOrder) -> bool:
    """A slip or a provider's money on the customer's account that names no
    order: it may well be for this one."""
    found = tuple(
        # money-flows names a payer by the billing account
        f"account:{account_id}"
        for account_id, code in accounts_of(db, tenant_id, order.customer_ref)
        if code == order.currency
    )
    return bool(
        found
        and waiting_money(db, scope=TenantScope(tenant_id), payer_references=found)
    )


def _addresses_of(db: Any, tenant_id: UUID, customer_id: UUID) -> tuple[str, ...]:
    """The e-mail addresses the customer is known by, lower case."""
    person = party_of(db, tenant_id, customer_id)
    people = set(money_parties(db, tenant_id, customer_id))
    if person is not None:
        people.add(person)
    return tuple(sorted(known_emails(db, tenant_id, people)))


billed.PAYER_ADDRESSES[:] = [_addresses_of]
paid.PAY_LINK[:] = [_pay_link]
# never held back by the switch: these only stop an order from ending
paid.MONEY_COMING.extend([_money_coming, _waiting_on_account])

module: Final = ModuleManifest(
    code="sales_pay_link",  # CODE, written out: the edge rule reads it
    version="1.0.0",
    joins=("sales", "billing", "money_flows", "payments", "integration"),
    effects=("sends_outside",),
    switch=ORDER_PAY_LINK,
    link_purposes=(ORDER_PAY,),
    job_package="dotmac_sales",
)

__all__ = ["CODE", "module"]
