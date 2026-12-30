"""A reseller brings a customer: the reseller and their person are set up, they
ask from their portal, staff handle the request to the end, and the reseller
sees that customer and no other's.

Written from the definitions and builder 6b's notes. No page is driven over
HTTP; the portal request is the module's own command, as its page sends it.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID

import pytest
from dotmac_billing.models import BillingDocument
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.testing.money_checks import assert_money_whole
from dotmac_reseller_management import definitions, service
from dotmac_reseller_management.contracts import BindMember
from dotmac_reseller_management.models import (
    ResellerAccount,
    ResellerCustomerAccountBinding,
    ResellerRequest,
)
from dotmac_services.models import ServiceInstance
from sqlalchemy import select

from tests.scenarios.books import open_books
from tests.scenarios.internet_service import _internet_plan
from tests.scenarios.invoiced import an_address, company_and_area
from tests.scenarios.journey import Held, Missing, carry_out, gap, make
from tests.scenarios.people import Cast, sees
from tests.scenarios.roles import (
    CHARGE,
    FINANCE,
    FRONT,
    RESELLER_DESK,
    SETUP,
    of,
)
from tests.scenarios.selling import (
    _account,
    _activate,
    _charge,
    _pay,
    _subscribe,
    _tax_code,
    _terms,
    new_customer,
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J10")
@pytest.mark.journey("J42")
def test_a_reseller_brings_a_customer(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    member = cast.person("reseller's person")

    with cast.staff("desk", RESELLER_DESK) as ctx:
        organisation = new_customer(
            ctx, company=f"Made-up Partner {held.run[:8]}"
        ).account.party_id
        make(
            ctx,
            held,
            f"{key}:reseller",
            "reseller",
            "reseller",
            given={
                "code": f"R-{held.run[:8]}",
                "name": "Made-up Partner",
                "organisation": str(organisation),
            },
        )

    def step(
        record: str, model: type, action: str, reason: str = "", **values: str
    ) -> None:
        with cast.staff("desk", RESELLER_DESK) as ctx:
            carry_out(
                ctx,
                model,
                action,
                UUID(held.ids[record]),
                key=f"{key}:{record}:{action}",
                values=values,
                reason=reason,
            )

    with cast.staff("desk", RESELLER_DESK) as ctx:
        row = ctx.db.get(ResellerAccount, UUID(held.ids["reseller"]))
        pending = str(getattr(row.status, "value", row.status)) != "active"
    if pending:
        step("reseller", ResellerAccount, "activate", why="Agreement signed")
    step("reseller", ResellerAccount, "may_do_all")
    with cast.staff("desk", RESELLER_DESK) as ctx:
        service.bind_member(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=BindMember(UUID(held.ids["reseller"]), str(member), "walk"),
            recorded_at=datetime.now(UTC),
        )

    # 1. the reseller asks, from their portal
    with cast.outside("reseller", member) as ctx:
        asked = service.send_request(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            member_ref=str(member),
            command=service.NewRequest(
                contact_name="Walk Referred",
                contact_email=f"referred-{held.run[:8]}@example.com",
                address="1 Made-up Road",
            ),
        )
        held.ids["request"] = str(asked.id)

    # 2. staff handle it
    with cast.staff("desk", RESELLER_DESK) as ctx:
        sees(ctx, "reseller_request", held.ids["request"])
    step("request", ResellerRequest, "review")
    step(
        "request",
        ResellerRequest,
        "make_customer",
        first_name="Walk",
        last_name=f"Referred {held.run[:8]}",
        email=f"referred-{held.run[:8]}@example.com",
        confirmed_new="true",
        address_street="",
    )
    step("request", ResellerRequest, "schedule")
    step("request", ResellerRequest, "complete")

    # at the end: the customer is the reseller's, and they see it as done
    with cast.staff("desk", RESELLER_DESK) as ctx:
        bound = ctx.db.scalars(
            select(ResellerCustomerAccountBinding).where(
                ResellerCustomerAccountBinding.tenant_id == ctx.tenant_id,
                ResellerCustomerAccountBinding.account_id == UUID(held.ids["reseller"]),
                ResellerCustomerAccountBinding.ended_at.is_(None),
            )
        ).all()
        assert len(bound) == 1, "the customer made is not bound to the reseller"
        row = ctx.db.get(ResellerRequest, UUID(held.ids["request"]))
        assert str(getattr(row.status, "value", row.status)) == "completed"
        held.ids["customer"] = str(bound[0].customer_id)

    # 3. that customer's service, invoice and payment
    for name, one in (
        ("books", open_books),
        ("terms", _terms),
        ("plan", _internet_plan),
        ("tax", _tax_code),
    ):
        with cast.staff("setup", SETUP | {"subscriptions.plan_family.write"}) as ctx:
            one(ctx, held, f"{key}:{name}")
    company_and_area(cast, held, f"{key}:company")
    an_address(cast, held, f"{key}:address")
    time.sleep(1.1)  # terms start a second after they are recorded
    for name, one in (
        ("account", _account),
        ("subscribe", _subscribe),
        ("activate", _activate),
    ):
        with cast.staff("front", FRONT) as ctx:
            one(ctx, held, f"{key}:{name}")
    cast.run_job("services", "run_services")
    with cast.staff("finance", FINANCE) as ctx:
        _pay(ctx, held, f"{key}:pay")
    with cast.staff("billing run", of(CHARGE)) as ctx:
        _charge(ctx, held, f"{key}:charge")
    with cast.staff("finance", FINANCE) as ctx:
        account = UUID(held.ids["account_of_customer"])
        invoices = ctx.db.scalars(
            select(BillingDocument).where(
                BillingDocument.tenant_id == ctx.tenant_id,
                BillingDocument.billing_account_id == account,
                BillingDocument.document_kind == "invoice",
            )
        ).all()
        assert invoices and all(i.issued_at for i in invoices), "no invoice"
        assert_money_whole(ctx.db, ctx.tenant_id, expected={1, 2, 4, 7, 9, 12})
    with cast.staff("desk", RESELLER_DESK | {"services.service.read"}) as ctx:
        assert ctx.db.scalars(
            select(ServiceInstance.id).where(
                ServiceInstance.tenant_id == ctx.tenant_id,
                ServiceInstance.subscription_id == UUID(held.ids["subscription"]),
            )
        ).all(), "no service for the reseller's customer"
    with cast.outside("reseller", member) as ctx:
        sees(ctx, "reseller_request", held.ids["request"])
        # their month, as their own page shows it
        shown = dict(
            definitions._month_figures(ctx, service.accounts_of_person(member)).figures
        )
        assert shown["Customers now"] == "1"
        assert shown["Came this month"] == "1"
        assert shown["Requests this month"] == "1"
    with cast.outside("reseller", cast.person("a stranger")) as ctx:
        found = ctx.db.scalars(service.portal_reach(cast.person("a stranger"))).all()
        assert not found, "somebody who is no member reaches a reseller"

    raise Missing(
        "a reseller and their customer, not fully played:\n"
        + "\n".join(
            (
                gap(
                    "sales (6b)",
                    "letting the person in: no pack role holds both rights the "
                    "action asks (D-548); bound by the module's function here",
                ),
                gap(
                    "reseller management",
                    "the reseller sees no bills, tickets, jobs or revenue of their "
                    "customers: their portal shows requests and month figures",
                ),
                gap(
                    "Michael",
                    "commission for the month: nothing works it out, approves or "
                    "pays it (left out as decided for the CRM's journey)",
                ),
            )
        )
    )
