"""A visitor asks on the website, gets a link, chooses a plan, pays, and has the
service.

The pages are not driven over HTTP: each step is what its page or button calls.
The mail server is made up; the relay's work is done here. Where the plan is
served is said by a coverage area drawn over the visitor's area, and VAT by a
made-up rule. Charging is switched on as a test installation may, and the plan
is charged by the run.

Known stop: the road is shut whatever the settings say while
``dotmac_sales.plan_link.NOT_READY`` names anything, so no link comes and the
walk stops at the first letter. Nothing is stood in for it. Written new, not run.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_billing.models import BillingAccount
from dotmac_kernel import access_links
from dotmac_kernel.outside_switches import link_switch
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.testing.money_checks import assert_money_whole
from dotmac_sales import plan_link
from dotmac_sales.models import Lead, SalesOrder
from dotmac_sales.public_address import PLACE, STREET
from dotmac_sales.public_intake import LEAD_HAND_IN
from dotmac_sales.settings import ORDER_TAX_CATEGORY, PLAN_CHOICE, PLAN_CHOICE_LIMIT
from dotmac_services.events import subscription_status
from dotmac_services.models import ServiceInstance
from dotmac_tax.forms import (
    create_authority,
    create_category_code,
    create_code,
    create_jurisdiction,
    publish_rule,
)
from sqlalchemy import select

from app.example.assembly import assembly
from tests.scenarios.books import (
    ACCOUNTANT,
    HEAD,
    book_sale_vat,
    open_account,
    open_books_hired,
)
from tests.scenarios.charging_pressed import charged_by_run, periods, run_charges
from tests.scenarios.equipment import StandIn, on, run, sends_to
from tests.scenarios.internet_service import _internet_plan, login_of
from tests.scenarios.invoiced import company_details
from tests.scenarios.journey import Held, Missing, gap, make
from tests.scenarios.outgoing_mail import MailServer, mail_server
from tests.scenarios.people import Cast, balance
from tests.scenarios.portal_link import app_address
from tests.scenarios.quoted import order_is_paid, sale_starts_the_service
from tests.scenarios.relaying import relay
from tests.scenarios.selling import _activate, _terms, an_area

#: The plan's price with its VAT of 7.5%.
TOTAL = "107.50"


__all__ = ["app_address"]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E10", part=True)
def test_a_visitor_chooses_a_plan_and_pays(
    cast: Cast,
    database: dict[str, str],
    reaches_nobody: None,
    app_address: None,
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    _the_company_sells(cast, held, key)
    email = f"chooser-{held.run[:8]}@example.com"

    with mail_server(cast, database, reaches="test") as mail:
        mail.deliver()  # what the setting up queued
        # 1. the visitor sends the public form, with their area
        with cast.staff("form", frozenset()) as ctx:
            LEAD_HAND_IN.take(
                ctx.db,
                tenant_id=ctx.tenant_id,
                actor=uuid.uuid4(),
                submission_id=uuid.uuid4(),
                form_name="contact",
                answers={
                    "name": "Walk Chooser",
                    "email": email,
                    "message": "Internet",
                    PLACE: held.ids["area"],
                    STREET: "3 Made-up Road",
                },
                consent="",
                received_at=datetime.now(UTC),
            )
        if plan_link.NOT_READY:
            raise Missing(
                gap(
                    "sales",
                    "choosing a plan by link is shut in code (plan_link.NOT_READY): "
                    "C7 and C9 are not built (D-791), and it waits for a yes (D-1373)",
                )
            )
        # 2. the link and its code, the plan chosen, the press
        said = _choose(cast, mail, email)
        assert "confirming" in said, said

    with cast.acting("the seller", "sales") as ctx:
        lead = ctx.db.scalars(select(Lead).where(Lead.tenant_id == ctx.tenant_id)).one()
        held.ids["lead"] = str(lead.id)

    # 3. the job accepts what was seen; the order waits for the whole of it
    cast.run_job("sales", "accept_plan_choices")
    with cast.acting("the seller", "sales") as ctx:
        order = ctx.db.scalars(
            select(SalesOrder).where(SalesOrder.tenant_id == ctx.tenant_id)
        ).one()
        assert order.status == "waiting_payment", order.status
        assert order.total == Decimal(TOTAL), order.total
        held.ids["order"] = str(order.id)
        held.ids["customer"] = str(order.customer_ref)

    # 4. the money is taken for the order
    with cast.acting("accountant", "accountant") as ctx:
        account = ctx.db.scalars(
            select(BillingAccount.id).where(
                BillingAccount.tenant_id == ctx.tenant_id,
                BillingAccount.customer_id == UUID(held.ids["customer"]),
            )
        ).one()
        held.ids["account_of_customer"] = str(account)
    order_is_paid(cast, held, key)
    with cast.acting("accountant", "accountant") as ctx:
        assert balance(ctx, held.ids["account:cash"]) == Decimal(TOTAL)
        assert balance(ctx, held.ids["account:customer_credit"]) == -Decimal(TOTAL)
        assert balance(ctx, held.ids["account:revenue"]) == 0

    # 5. sold, so the subscription is made; it is started and the service made
    sale_starts_the_service(cast, held)
    with cast.acting("desk", "agent") as ctx:
        _activate(ctx, held, f"{key}:activate")
    relay(cast, "subscriptions.contract.status.v1", subscription_status)
    sends_to(cast, held, key, "radius-1")
    cast.run_job("services", "run_services")
    with cast.acting("operator", "network_operator") as ctx:
        service = ctx.db.scalars(
            select(ServiceInstance.id).where(
                ServiceInstance.tenant_id == ctx.tenant_id,
                ServiceInstance.subscription_id == UUID(held.ids["subscription"]),
            )
        ).one()
        username = login_of(ctx, service).username
    far = StandIn()
    run(cast, far)
    sent = far.logins(username)
    assert sent and on(sent[-1]), "paid and active, and the server isn't told"

    # 6. charged: the money moves from credit to revenue and VAT
    charged_by_run(cast, held, key)

    def stands() -> tuple[Decimal, Decimal, Decimal, Decimal]:
        """Cash, unused credit, earned before VAT, owed."""
        with cast.acting("accountant", "accountant") as ctx:
            return (
                balance(ctx, held.ids["account:cash"]),
                -balance(ctx, held.ids["account:customer_credit"]),
                -balance(ctx, held.ids["account:revenue"]),
                balance(ctx, held.ids["account:receivable"]),
            )

    charged = (Decimal(TOTAL), 0, Decimal("100.00"), 0)
    assert stands() == charged
    [period] = periods(cast, held)
    run_charges(cast)
    assert stands() == charged, "the same period was charged twice"
    assert periods(cast, held) == [period]
    with cast.acting("accountant", "accountant") as ctx:
        assert_money_whole(ctx.db, ctx.tenant_id, expected={1, 2, 4, 7, 9, 12})


def _the_company_sells(cast: Cast, held: Held, key: str) -> None:
    """An area that is served, a plan with its price and VAT, and the settings of
    ordering by plan choice switched on."""
    company_details(cast)
    with cast.acting("administrator", "admin") as ctx:
        an_area(ctx, held, key)
    open_books_hired(cast, held, f"{key}:books")
    with cast.acting(*HEAD) as ctx:
        _terms(ctx, held, f"{key}:terms")
        _vat(ctx, held)
    with cast.acting(*ACCOUNTANT) as ctx:
        open_account(ctx, held, "vat_due", "owed")
    with cast.acting(*HEAD) as ctx:
        book_sale_vat(ctx, held, "std", key)
    with cast.acting("commercial manager", "commercial_manager") as ctx:
        # a visitor is offered only what customers may choose themselves
        _internet_plan(ctx, held, f"{key}:plan", customers_may_choose="true")
        make(
            ctx,
            held,
            f"{key}:served",
            "served",
            "coverage_area",
            given={
                "name": f"Made-up ring {held.run[:6]}",
                "place_id": held.ids["area"],
                "border_points": "",
                "serviceable": "true",
                "is_active": "true",
            },
        )
    access_links.check_link_purposes(assembly.modules)
    cast.switch_on(link_switch(plan_link.CHOICE))
    cast.switch_on(PLAN_CHOICE)
    # the settings page's other values
    with tenant_session(cast.engine, cast.organisation) as db:
        for domain, name, value in (
            (PLAN_CHOICE_LIMIT.domain, PLAN_CHOICE_LIMIT.key, 100000),
            (ORDER_TAX_CATEGORY.domain, ORDER_TAX_CATEGORY.key, "std"),
        ):
            upsert_by_key(db, domain, name, value, tenant_id=cast.organisation)


def _vat(ctx, held: Held) -> None:  # type: ignore[no-untyped-def]
    # tax's pages make these by these functions: they declare no create action
    authority = create_authority(ctx, uuid.uuid4(), {"code": "vat", "name": "Made up"})
    place = create_jurisdiction(
        ctx,
        uuid.uuid4(),
        {
            "authority_id": authority,
            "code": "vat",
            "name": "Made up",
            "country_code": "NG",
            "currency_code": "NGN",
        },
    )
    code = create_code(
        ctx,
        uuid.uuid4(),
        {
            "jurisdiction_id": place,
            "code": "std",
            "name": "Standard",
            "tax_kind_code": "vat",
        },
    )
    publish_rule(
        ctx,
        uuid.uuid4(),
        {
            "tax_code_id": code,
            "version": 1,
            "effective_from": ctx.now.date(),
            "priority": 1,
            "fact_kind": "sale",
            "recognition_basis_code": "invoice",
            "transaction_side": "output",
            "calculation_method": "percentage",
            "rate": Decimal("0.075"),
            "recoverable_rate": Decimal(0),
        },
    )
    create_category_code(
        ctx,
        uuid.uuid4(),
        {"category": "std", "starts_on": ctx.now.date(), "tax_code_id": code},
    )
    held.ids["tax_category"] = "std"


def _choose(cast: Cast, mail: MailServer, email: str) -> str:
    """The link page's own steps; the first plan it offers is chosen."""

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
        visit = access_links.take_code(
            db, token=token, browser="walk", code=code, fact="", **visitor
        )
    assert visit, "the code does not open the choice"
    with tenant_session(cast.engine, cast.organisation) as db:
        shown = access_links.open_link(db, value=visit, visit=True, **visitor)
        assert shown is not None and shown.choices, "no plan is offered"
        value, words = shown.choices["plan"][0]
        assert TOTAL in words and "VAT" in words, words
    with tenant_session(cast.engine, cast.organisation) as db:
        done = access_links.act_on(
            db, value=visit, visit=True, given={"plan": value}, **visitor
        )
    assert done is not None, "the plan could not be chosen"
    return done[1].message.default
