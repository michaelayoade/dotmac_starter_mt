"""From an enquiry to money received, for the walks of starter-ad-to-sale.md.

Every entrance ends in the same road: quote, acceptance, order and customer,
billing account, service, payment, charge. The chain is then followed back from
the money to the enquiry by relationships alone.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from dotmac_kernel.testing.kind_conformance import World
from dotmac_sales.intake import capture_enquiry
from dotmac_sales.models import Lead, LeadEnquiry, LeadMoment, Quote, SalesOrder
from dotmac_services.models import ServiceInstance
from sqlalchemy import select

from tests.scenarios.books import open_books
from tests.scenarios.internet_service import _internet_plan
from tests.scenarios.invoiced import an_address, company_and_area
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast, balance, sees
from tests.scenarios.quoted import order_is_paid, quoted, sale_starts_the_service
from tests.scenarios.roles import (
    CHARGE,
    ENQUIRIES,
    FINANCE,
    OFFICE,
    SALES,
    SERVICE_DESK,
    SETUP,
    of,
)
from tests.scenarios.selling import (
    PRICE,
    _account,
    _activate,
    _charge,
    _tax_code,
    _terms,
)


@contextmanager
def company(world: World, database: dict[str, str]) -> Iterator[tuple[Cast, Held]]:
    """Books, terms, a plan and a tax code, once for a file of walks."""
    cast = Cast(world, database)
    held = Held()
    for name, step in (
        ("books", open_books),
        ("terms", _terms),
        ("plan", _internet_plan),
        ("tax", _tax_code),
    ):
        with cast.staff("setup", SETUP | {"subscriptions.plan_family.write"}) as ctx:
            step(ctx, held, f"walk:{held.run}:{name}")
    try:
        company_and_area(cast, held, f"walk:{held.run}:company")
        yield cast, held
    finally:
        cast.close()


def fresh(setup: Held) -> Held:
    """A new walk over the same company."""
    held = Held()
    held.ids.update(setup.ids)
    return held


def arrives(cast: Cast, held: Held, **said: str) -> tuple[UUID, UUID]:
    """What a connector or a public page hands to sales: the lead and person."""
    fields = {
        "name": f"Walk Prospect {held.run[:8]}",
        "email": f"walk-{held.run[:8]}@example.com",
        "phone": "",
        "message": "I want internet",
        "method": "form",
        "source_kind": "contact",
        "source_ref": uuid4().hex,
        "consent_how": "public-form",
        **said,
    }
    with cast.staff("intake", frozenset()) as ctx:
        enquiry = capture_enquiry(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor=UUID(ctx.actor_id),
            enquiry_id=uuid4(),
            received_at=datetime.now(UTC),
            actor_type="user",
            **fields,
        )
        held.ids["enquiry"] = str(enquiry)
        return lead_of(ctx, held)


def lead_of(ctx, held: Held) -> tuple[UUID, UUID]:  # type: ignore[no-untyped-def]
    row = ctx.db.get(LeadEnquiry, UUID(held.ids["enquiry"]))
    lead = ctx.db.get(Lead, row.lead_id)
    held.ids["lead"] = str(lead.id)
    return lead.id, lead.party_id


def to_money(cast: Cast, held: Held) -> None:
    """The lead of ``held`` to a customer who has paid, followed back."""
    key = f"walk:{held.run}"
    with cast.staff("finance", FINANCE) as ctx:
        cash = balance(ctx, held.ids["account:cash"])
    with cast.staff("enquiries", ENQUIRIES) as ctx:
        carry_out(
            ctx,
            Lead,
            "contacted",
            UUID(held.ids["lead"]),
            key=f"{key}:contacted",
        )
    with cast.staff("sales", SALES) as ctx:
        lead_row = ctx.db.get(Lead, UUID(held.ids["lead"]))
        assert lead_row.last_contact_at, "the contact is not timed"
        first = ctx.db.scalars(
            select(LeadMoment).where(
                LeadMoment.tenant_id == ctx.tenant_id,
                LeadMoment.lead_id == lead_row.id,
                LeadMoment.moment == "contacted",
                LeadMoment.is_first.is_(True),
            )
        ).one()
        assert first.by_id and first.since_at, "the time to first contact is lost"
        sees(ctx, "lead", held.ids["lead"])
    quoted(cast, held, key)
    quote = UUID(held.ids["quote"])
    with cast.staff("sales", SALES) as ctx:
        carry_out(ctx, Quote, "send", quote, key=f"{key}:send")
    with cast.staff("sales", SALES) as ctx:
        carry_out(
            ctx,
            Quote,
            "accept",
            quote,
            key=f"{key}:accept",
            values={"how_agreed": "phone", "somebody_else": "true"},
        )
    with cast.staff("sales", SALES) as ctx:
        order = ctx.db.scalars(
            select(SalesOrder).where(SalesOrder.quote_id == quote)
        ).one()
        assert order.customer_ref is not None, "accepting opened no customer"
        held.ids["customer"] = str(order.customer_ref)
        held.ids["order"] = str(order.id)
    an_address(cast, held, f"{key}:address")
    for name, rights, step in (
        ("account", OFFICE, _account),
        ("sold", None, None),
        ("activate", OFFICE, _activate),
        ("charge", of(CHARGE), _charge),
    ):
        if name == "sold":  # the sale made the subscription
            order_is_paid(cast, held, key)
            sale_starts_the_service(cast, held)
            continue
        with cast.staff(f"walk {name}", rights) as ctx:
            step(ctx, held, f"{key}:{name}")
    # the services'' own job makes the service: the plan's family needs one
    cast.run_job("services", "run_services")
    with cast.staff("service desk", SERVICE_DESK) as ctx:
        ctx.db.scalars(
            select(ServiceInstance).where(
                ServiceInstance.tenant_id == ctx.tenant_id,
                ServiceInstance.subscription_id == UUID(held.ids["subscription"]),
            )
        ).one()

    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, held.ids["account:cash"]) - cash == Decimal(PRICE), (
            "the money received is not the price"
        )
    with cast.staff("sales", SALES) as ctx:
        order = ctx.db.scalars(
            select(SalesOrder).where(SalesOrder.quote_id == quote)
        ).one()
        lead = ctx.db.get(Quote, order.quote_id).lead_id
        assert str(lead) == held.ids["lead"], "the order does not lead back"
        kept = ctx.db.scalars(
            select(LeadEnquiry).where(LeadEnquiry.lead_id == lead)
        ).all()
        assert held.ids["enquiry"] in {str(row.id) for row in kept}, (
            "the sale does not find where it came from"
        )
