"""A new customer: from a public enquiry to a running, paid and installed
service. One person per job, each with only their own rights; the customer and
the installer act in their portals.

The pages are not driven over HTTP: each step is the command its page presses.
The plan is of a family that needs an internet service, so the services' own job
makes the service and drafts its login; the visit names that service. The
relay's work is done here, and the mail server is made up. Charging is switched on as a
test installation may, and the plan is charged by the run. A visitor choosing a plan and
paying by themselves is test_plan_choice.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_billing.models import BillingDocument
from dotmac_kernel import access_links, page_addresses
from dotmac_kernel.outside_switches import link_switch
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.testing.money_checks import assert_money_whole
from dotmac_sales import accept_link
from dotmac_sales.models import Lead, Quote, SalesOrder
from dotmac_sales.public_intake import LEAD_HAND_IN
from dotmac_services.acceptance import NEW_SERVICES_WAIT
from dotmac_services.events import installation_ready, subscription_status
from dotmac_services.models import ServiceInstance
from dotmac_work_orders.models import WorkOrder, WorkOrderEvent
from sqlalchemy import select

from app.example import quote_link
from app.example.assembly import assembly
from tests.scenarios.books import open_books
from tests.scenarios.charging_pressed import charged_by_run, periods, run_charges
from tests.scenarios.equipment import StandIn, on, run, sends_to
from tests.scenarios.internet_service import _internet_plan, login_of
from tests.scenarios.invoiced import an_address, company_and_area
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.outgoing_mail import MailServer, mail_server
from tests.scenarios.people import Cast, balance, pressable, sees
from tests.scenarios.quoted import order_is_paid, quoted, sale_starts_the_service
from tests.scenarios.relaying import relay
from tests.scenarios.roles import (
    DISPATCH,
    FINANCE,
    NETWORK,
    OFFICE,
    SALES,
    SETUP,
)
from tests.scenarios.selling import (
    PRICE,
    _activate,
    _tax_code,
    _terms,
)

#: The application's own address, a stand-in: entered once per installation.
APP = "https://app.example.net"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J7", "J20", "J24", "P1")
@pytest.mark.journey("E10", part=True)
def test_a_new_customer(
    cast: Cast, database: dict[str, str], reaches_nobody: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"

    def now() -> datetime:
        return datetime.now(UTC)

    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    with cast.staff("setup", SETUP) as ctx:
        _terms(ctx, held, f"{key}:terms")
    with cast.staff("setup", SETUP | {"subscriptions.plan_family.write"}) as ctx:
        _internet_plan(ctx, held, f"{key}:plan")
    with cast.staff("setup", SETUP) as ctx:
        _tax_code(ctx, held, f"{key}:tax")
    company_and_area(cast, held, f"{key}:company")

    # 1. a visitor sends the public form; sales sees a lead
    email = f"walk-{held.run[:8]}@example.com"
    with cast.staff("form", frozenset()) as ctx:
        LEAD_HAND_IN.take(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor=uuid.uuid4(),
            submission_id=uuid.uuid4(),
            form_name="contact",
            answers={"name": "Walk Prospect", "email": email, "message": "Internet"},
            consent="",
            received_at=now(),
        )
    with cast.staff("sales", SALES) as ctx:
        lead = ctx.db.scalars(
            select(Lead)
            .where(Lead.tenant_id == ctx.tenant_id)
            .order_by(Lead.created_at.desc())
            .limit(1)
        ).one()
        held.ids["lead"], party = str(lead.id), lead.party_id
        sees(ctx, "lead", lead.id)

    # 2. a quote with the plan on it, chosen from the plans, and sent. The
    #    company lets the quote's e-mail carry a link to accept (off at start)
    quote_link.install()
    access_links.check_link_purposes(assembly.modules)
    cast.switch_on(link_switch(accept_link.MAILED))
    quoted(cast, held, key)
    quote = UUID(held.ids["quote"])
    with (
        planted(page_addresses, "typed_address", lambda db: APP),
        mail_server(cast, database, reaches="test") as mail,
    ):
        mail.deliver()  # what earlier steps queued
        with cast.acting("the seller", "sales") as ctx:
            carry_out(ctx, Quote, "send", quote, key=f"{key}:send")
        # 3. accepted by the customer, with no sign-in: the link in the e-mail,
        #    a code to their address, their name, the press
        _accepted_by_link(cast, mail, email)
    with cast.staff("sales", SALES) as ctx:
        order = ctx.db.scalars(
            select(SalesOrder).where(
                SalesOrder.tenant_id == ctx.tenant_id,
                SalesOrder.quote_id == UUID(held.ids["quote"]),
            )
        ).one()
        sees(ctx, "order", order.id)
        assert order.customer_ref is not None, "accepting opened no customer"
        held.ids["customer"] = str(order.customer_ref)
        held.ids["order"] = str(order.id)
    an_address(cast, held, f"{key}:address")

    # 4. the billing account the sale opened when it was accepted; the
    #    subscription made from the sold line, and the service the services' job
    #    makes
    with cast.staff("office", OFFICE) as ctx:
        opened = ctx.db.scalars(_account_of(ctx, held)).one()
        held.ids["account_of_customer"] = str(opened)
    order_is_paid(cast, held, key)
    sale_starts_the_service(cast, held)
    sends_to(cast, held, key, "radius-1")
    cast.run_job("services", "run_services")
    with cast.staff("network", NETWORK | {"services.service.read"}) as ctx:
        service = ctx.db.scalars(
            select(ServiceInstance.id).where(
                ServiceInstance.tenant_id == ctx.tenant_id,
                ServiceInstance.subscription_id == UUID(held.ids["subscription"]),
            )
        ).one()
        username = login_of(ctx, service).username

    # 5. the visit installs that service: planned by dispatch, done by the
    #    installer, agreed by the customer
    installer = cast.contractor("installer")
    dispatch = DISPATCH | {"services.service.read"}
    with cast.staff("dispatch", dispatch) as ctx:
        make(
            ctx,
            held,
            f"{key}:visit",
            "visit",
            "visit",
            given={
                "work_type": "installation",
                "service_id": str(service),
                # a visit names the person; the service is their account's
                "customer_id": str(party),
                "warehouse_id": "",
            },
        )
    with cast.staff("dispatch", dispatch) as ctx:
        carry_out(
            ctx,
            WorkOrder,
            "plan",
            UUID(held.ids["visit"]),
            key=f"{key}:planned",
            values={
                "installer": str(installer),
                "scheduled_start": now().isoformat(),
                "scheduled_end": (now() + timedelta(hours=2)).isoformat(),
            },
        )
    with cast.outside("installer", installer) as ctx:
        sees(ctx, "visit", held.ids["visit"])
    for step, values in (
        ("arrived", {}),
        ("start", {}),
        ("sign_off", {"signer": "Walk Prospect", "agrees": "true"}),
        ("complete", {}),
    ):
        with cast.outside("installer", installer) as ctx:
            carry_out(
                ctx,
                WorkOrder,
                step,
                UUID(held.ids["visit"]),
                key=f"{key}:visit:{step}",
                values=values,
            )
    relay(cast, "work_orders.installation.ready.v1", installation_ready)
    with cast.outside("customer", party) as ctx:
        sees(ctx, "visit", held.ids["visit"])
        assert "agree" in pressable(ctx, "visit", held.ids["visit"])
    with cast.outside("customer", party) as ctx:
        carry_out(ctx, WorkOrder, "agree", UUID(held.ids["visit"]), key=f"{key}:agreed")

    # 6. switched on: the installed service starts, and waits for customer
    #    care, as this company has it
    cast.switch_on(NEW_SERVICES_WAIT)
    with cast.staff("office", OFFICE) as ctx:
        _activate(ctx, held, f"{key}:activate")
    relay(cast, "subscriptions.contract.status.v1", subscription_status)
    care = frozenset({"services.service.read", "services.service.accept"})
    with cast.staff("customer care", care) as ctx:
        assert ctx.db.get(ServiceInstance, service).acceptance == "waiting"
        carry_out(ctx, ServiceInstance, "accept", service, key=f"{key}:accepted")

    # 7. the order's money, then charged by the run

    def stands() -> tuple[Decimal, Decimal, Decimal, Decimal]:
        """Cash, unused credit, earned, owed."""
        with cast.staff("finance", FINANCE) as ctx:
            return (
                balance(ctx, held.ids["account:cash"]),
                -balance(ctx, held.ids["account:customer_credit"]),
                -balance(ctx, held.ids["account:revenue"]),
                balance(ctx, held.ids["account:receivable"]),
            )

    assert stands() == (Decimal(PRICE), Decimal(PRICE), 0, 0)
    charged_by_run(cast, held, key)
    charged = (Decimal(PRICE), 0, Decimal(PRICE), 0)
    assert stands() == charged
    run_charges(cast)
    assert stands() == charged, "the same period was charged twice"
    [period] = periods(cast, held)
    invoice = period.invoice_id
    with cast.outside("customer", party) as ctx:
        sees(ctx, "subscription", held.ids["subscription"])
        sees(ctx, "billing_invoice", invoice)
    # the invoice is made into its paper and sent
    send = frozenset({"billing.invoice.read", "billing.invoice.issue"})
    with mail_server(cast, database, reaches="test") as mail:
        mail.deliver()  # what earlier steps queued
        for step in ("pdf", "send"):
            with cast.staff("finance", send) as ctx:
                carry_out(
                    ctx, BillingDocument, step, invoice, key=f"{key}:invoice:{step}"
                )
        assert email in {one.address for one in mail.deliver()}, "no invoice came"

    # the moments of fulfilment, for the measures
    with cast.staff("dispatch", DISPATCH) as ctx:
        visit = ctx.db.get(WorkOrder, UUID(held.ids["visit"]))
        assert visit.started_at and visit.completed_at, "work not timed"
        assert visit.arrived_at, "arrival is not kept"
    with cast.staff("network", NETWORK) as ctx:
        row = ctx.db.get(ServiceInstance, service)
        assert row.activated_at, "when it became active is not kept"
    with cast.staff("dispatch", DISPATCH) as ctx:
        agreed = ctx.db.scalars(
            select(WorkOrderEvent).where(
                WorkOrderEvent.tenant_id == ctx.tenant_id,
                WorkOrderEvent.work_order_id == UUID(held.ids["visit"]),
                WorkOrderEvent.event == "agreed",
            )
        ).all()
        assert agreed and agreed[0].payload.get("for"), "the agreed day is not kept"

    # at the end: the money is whole, and the visit is no longer open
    with cast.staff("finance", FINANCE) as ctx:
        assert_money_whole(ctx.db, ctx.tenant_id, expected={1, 2, 4, 7, 9, 12})
    with cast.staff("sales", SALES) as ctx:
        status = ctx.db.scalar(
            select(Lead.status).where(Lead.id == UUID(held.ids["lead"]))
        )
        assert str(status) == "won", f"the lead is left {status}"
    # the line: the server is told to let the new login in
    far = StandIn()
    cast.run_job("services", "run_services")
    run(cast, far)
    said = far.logins(username)
    assert said and on(said[-1]), "paid and active, and the server isn't told"


def _accepted_by_link(cast: Cast, mail: MailServer, email: str) -> None:
    """The page's own steps: each is what its button calls."""

    def letter(mark: str) -> str:
        found = [
            one.text
            for one in mail.deliver()
            if one.address == email and re.search(mark, one.text)
        ]
        assert len(found) == 1, f"not one letter with {mark}"
        return re.search(mark, found[0])[1]  # type: ignore[index]

    token = letter(r"#([A-Za-z0-9_-]{20,})")
    visitor = {"tenant_id": cast.organisation, "client": "walk"}
    with tenant_session(cast.engine, cast.organisation) as db:
        access_links.send_code(db, token=token, browser="walk", **visitor)
    code = letter(r"Your code: ([0-9]{6})")
    with tenant_session(cast.engine, cast.organisation) as db:
        seen = access_links.take_code(
            db, token=token, browser="walk", code=code, fact="", **visitor
        )
    assert seen, "the code does not open the quote"
    with tenant_session(cast.engine, cast.organisation) as db:
        done = access_links.act_on(
            db, value=seen, visit=True, given={"name": "Walk Prospect"}, **visitor
        )
    assert done is not None, "the quote could not be accepted"


def _account_of(ctx, held: Held):  # type: ignore[no-untyped-def]
    from dotmac_billing.models import BillingAccount

    return select(BillingAccount.id).where(
        BillingAccount.tenant_id == ctx.tenant_id,
        BillingAccount.customer_id == UUID(held.ids["customer"]),
    )
