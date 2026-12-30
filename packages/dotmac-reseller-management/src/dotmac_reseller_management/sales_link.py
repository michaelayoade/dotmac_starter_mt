"""A lead a reseller brought becomes that reseller's customer at acceptance.

Read here because reseller management knows nothing of sales. Only somebody new
is bound by the word on a lead: who was a customer before the lead, who is
another reseller's, or a reseller who may not take one now, is left to a person,
and the order's history and the lead's owner say why.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from dotmac_customers import accounts_seen
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_record import record_type
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.lists import ListContext, SaidRefusal, Worked
from dotmac_kernel.modules import ModuleManifest
from dotmac_sales import (
    RESELLER_LINK_POINT,
    RESELLER_UNLINKED_POINT,
    RESELLER_WOULD_SEE_POINT,
    SOLD_TO_POINT,
)
from dotmac_sales.messages import not_linked
from dotmac_sales.models import Lead, Quote, SalesOrder
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from dotmac_reseller_management import service
from dotmac_reseller_management.contracts import BindCustomerAccount
from dotmac_reseller_management.models import (
    ResellerAccount,
    ResellerCustomerAccountBinding,
)

BROUGHT = "reseller_management.customer.brought"
KEPT = "reseller_management.customer.brought_kept"
_BY = "reseller_management.sales_link"
ALREADY = "they were a customer before the lead"
ENDED = "their link to a reseller was ended"
#: Said where no button offers them again.
BY_HAND = "to link them, add them under the reseller's customers"


def _was_ours(db: Session, tenant_id: UUID, account_id: Any, since: Any) -> bool:
    """Whether the party of this customer account had any account before
    ``since``. Binding shows the reseller all of a customer's services."""
    theirs = accounts_seen(tenant_id).subquery()
    this = accounts_seen(tenant_id).subquery()
    first = db.scalar(
        select(func.min(theirs.c.created_at))
        .join(this, this.c.party_id == theirs.c.party_id)
        .where(this.c.id == account_id)
    )
    return first is None or first < since


def _links(db: Session, tenant_id: UUID, customer: Any) -> list[Any]:
    """Every link there ever was of this person: ``(customer_id, ended_at)``."""
    bound = ResellerCustomerAccountBinding
    mine = accounts_seen(tenant_id).subquery()
    other = accounts_seen(tenant_id).subquery()
    same = or_(other.c.id == mine.c.id, other.c.party_id == mine.c.party_id)
    theirs = select(other.c.id).join(mine, same).where(mine.c.id == customer)
    return list(
        db.execute(
            select(bound.customer_id, bound.ended_at).where(
                bound.tenant_id == tenant_id, bound.customer_id.in_(theirs)
            )
        )
    )


def bring(db: Session, tenant_id: UUID, order: Any) -> None:
    said = db.execute(
        select(Lead.brought_by_id, Lead.created_at)
        .join(Quote, Quote.lead_id == Lead.id)
        .where(Lead.tenant_id == tenant_id, Quote.id == order.quote_id)
    ).first()
    if said is None or said[0] is None:
        return
    reseller, since = said
    links = _links(db, tenant_id, order.customer_ref)
    standing = any(
        ended is None and str(customer) == str(order.customer_ref)
        for customer, ended in links
    )
    # a link somebody ended never comes back without somebody pressing
    if not standing and any(ended is not None for _, ended in links):
        action, why = KEPT, ENDED
    elif _was_ours(db, tenant_id, order.customer_ref, since):
        action, why = KEPT, ALREADY
    else:
        action, why = _bind(db, tenant_id, order, reseller)
    if action == KEPT:
        not_linked(db, tenant_id, order, f"{why}; {BY_HAND}" if links else why)
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="service",
        actor_id=_BY,
        action=action,
        entity_type=record_type(SalesOrder.__table__),  # type: ignore[arg-type]
        entity_id=str(order.id),
        details={"reseller_account_id": str(reseller), "why": why},
    )


def _bind(db: Session, tenant_id: UUID, order: Any, reseller: UUID) -> tuple[str, str]:
    try:
        service.bind_customer_account(
            db,
            scope=TenantScope(tenant_id),
            command=BindCustomerAccount(
                reseller, str(order.customer_ref), f"sales:order:{order.number}"
            ),
            recorded_at=datetime.now(UTC),
        )
    except (service.ContractError, service.ResellerManagementError) as error:
        # the sale stands; who the customer belongs to is for a person
        return KEPT, str(error)
    return BROUGHT, ""


def unlinked(tenant_id: UUID, ours: bool | None = None) -> Any:
    """Orders a reseller brought, not cancelled, whose customer was never a
    reseller's: a link somebody ended is not offered again. ``ours``: only those
    who were customers before the lead (False: only those who were not)."""
    bound = ResellerCustomerAccountBinding
    mine = accounts_seen(tenant_id).subquery()
    other = accounts_seen(tenant_id).subquery()
    # the customer's account and every other one of the same party
    same = or_(other.c.id == mine.c.id, other.c.party_id == mine.c.party_id)
    theirs = (
        select(other.c.id).join(mine, same).where(mine.c.id == SalesOrder.customer_ref)
    )
    found = (
        select(SalesOrder.id)
        .join(Quote, Quote.id == SalesOrder.quote_id)
        .join(Lead, Lead.id == Quote.lead_id)
        .where(
            SalesOrder.tenant_id == tenant_id,
            SalesOrder.status != "cancelled",
            SalesOrder.customer_ref.is_not(None),
            Lead.brought_by_id.is_not(None),
            ~select(bound.id)
            .where(
                bound.tenant_id == tenant_id,
                bound.customer_id.in_(theirs.correlate(SalesOrder)),
            )
            .exists(),
        )
    )
    if ours is None:
        return found
    # as `_was_ours` answers it
    known = (
        select(mine.c.id)
        .where(mine.c.id == SalesOrder.customer_ref, mine.c.party_id.is_not(None))
        .correlate(SalesOrder)
        .exists()
    )
    older = theirs.where(other.c.created_at < Lead.created_at).correlate(
        SalesOrder, Lead
    )
    new = and_(known, ~older.exists())
    return found.where(~new if ours else new)


def would_see(ctx: ListContext, order_id: UUID) -> Worked:
    """Before anybody presses: who gets the customer, and what they then see.
    Nothing to who may not link."""
    if not ctx.can("reseller_management.customer.change"):
        return Worked()
    said = ctx.db.execute(
        select(
            ResellerAccount.id,
            ResellerAccount.name,
            SalesOrder.customer_ref,
            Lead.created_at,
        )
        .select_from(SalesOrder)
        .join(Quote, Quote.id == SalesOrder.quote_id)
        .join(Lead, Lead.id == Quote.lead_id)
        .join(ResellerAccount, ResellerAccount.id == Lead.brought_by_id)
        .where(SalesOrder.tenant_id == ctx.tenant_id, SalesOrder.id == order_id)
    ).first()
    if said is None:
        return Worked()
    reseller, name, customer, since = said
    before = _was_ours(ctx.db, ctx.tenant_id, customer, since)
    sees: tuple[tuple[str, str], ...] = (
        ("The reseller will see", "Name, phone, e-mail, place"),
        ("", "Orders, quotes, services and tickets, from before too"),
        ("", "Invoices and payments from today"),
    )
    if not service.may_see_customers(
        ctx.db, scope=TenantScope(ctx.tenant_id), account_id=reseller
    ):
        sees = (
            (
                "The reseller will see",
                "Nothing yet: this reseller may not see customers",
            ),
        )
    return Worked(
        columns=("", ""),
        rows=(
            ("Reseller", name),
            ("Was a customer before the lead", "Yes" if before else "No"),
            *sees,
        ),
    )


def link(ctx: ListContext, order_id: UUID) -> None:
    """By a person with the right, so also a customer who was already ours."""
    if not ctx.can("reseller_management.customer.change"):
        raise SaidRefusal("You may not link a customer to a reseller.")
    order = ctx.db.scalar(
        unlinked(ctx.tenant_id).where(SalesOrder.id == order_id).with_for_update()
    )
    if order is None:
        raise SaidRefusal("This order's customer has nothing to be linked to.")
    order = ctx.db.get(SalesOrder, order_id)
    reseller = ctx.db.scalar(
        select(Lead.brought_by_id)
        .join(Quote, Quote.lead_id == Lead.id)
        .where(Lead.tenant_id == ctx.tenant_id, Quote.id == order.quote_id)
    )
    action, why = _bind(ctx.db, ctx.tenant_id, order, reseller)
    if action == KEPT:
        raise SaidRefusal(f"Not linked: {why}")
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_type="user",
        actor_id=str(ctx.actor_id),
        action=BROUGHT,
        entity_type=record_type(SalesOrder.__table__),  # type: ignore[arg-type]
        entity_id=str(order.id),
        details={"reseller_account_id": str(reseller), "why": "linked by hand"},
    )


module = ModuleManifest(
    code="reseller_sales",
    version="0.1.0",
    joins=("reseller_management", "sales"),
    effects=("none",),
    contributions=tuple(
        Contribution(point, Partner("reseller_sales", call))
        for point, call in (
            (SOLD_TO_POINT, bring),
            (RESELLER_UNLINKED_POINT, unlinked),
            (RESELLER_WOULD_SEE_POINT, would_see),
            (RESELLER_LINK_POINT, link),
        )
    ),
)

__all__ = ["BROUGHT", "KEPT", "bring", "module"]
