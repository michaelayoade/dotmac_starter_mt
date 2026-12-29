"""Staff add a customer: a business by the list's "New customer" with its contact
and address, and a person; the same one typed again is matched, a likely double
is said; then the map pin, the billing account, the reseller it belongs to and
the kind of its connection. Written new, not run.

The sale that ends in an installation is test_new_customer.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_billing.account_terms import get_effective_account_terms
from dotmac_billing.accounts import open_customer_account
from dotmac_customers import points
from dotmac_customers.addresses import set_pin
from dotmac_customers.contracts import CustomerCategory
from dotmac_customers.lists import LIST_SPEC
from dotmac_customers.models import CustomerAddress, CustomerContact
from dotmac_customers.records import find_customers
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.kind_conformance import World
from dotmac_reseller_management.models import (
    ResellerAccount,
    ResellerCustomerAccountBinding,
)
from dotmac_subscriptions.models import SubscriptionContract
from sqlalchemy import func, select

from tests.scenarios.books import open_books
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import FRONT, PLACES, RESELLER_DESK, SETUP
from tests.scenarios.selling import (
    _plan,
    _price_of,
    _tax_code,
    _terms,
    an_area,
)
from tests.scenarios.selling import new_customer as customer_by_the_list


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J14")
def test_the_desk_adds_a_customer(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    name = f"Made-up Traders {held.run[:8]}"
    for step, run in (
        ("books", open_books),
        ("terms", _terms),
        ("plan", _plan),
        ("tax", _tax_code),
    ):
        with cast.staff("setup", SETUP) as ctx:
            run(ctx, held, f"{key}:{step}")
    with cast.staff("places", PLACES) as ctx:
        an_area(ctx, held, key)

    reach = f"buyer-{held.run[:8]}@example.com"
    area = held.ids["area"]
    company = {
        "kind": "company",
        "category": next(iter(CustomerCategory)).value,
        "name": name,
        "email": reach,
    }

    def new_customer(press: str, values: dict[str, str]) -> UUID:
        """The list's "New customer", as the page presses it."""
        with cast.staff("desk", FRONT | PLACES) as ctx:
            made = run_action(
                ctx,
                LIST_SPEC,
                "create",
                "",
                values,
                None,
                key=f"{key}:{press}",
            )
        return UUID(str(made.record_id))

    # 1. a business with its contact and address, and a person beside it
    business = new_customer(
        "business",
        company
        | {
            "contact_first_name": "Made-up",
            "contact_last_name": "Buyer",
            "contact_email": f"contact-{held.run[:8]}@example.com",
            "address_use": sorted(points.by_code(points.ADDRESS_USES_POINT))[0],
            "address_area": area,
            "address_street": "Made-up Road",
            "address_house_number": "1",
        },
    )
    person = new_customer(
        "person",
        {
            "kind": "person",
            "category": next(iter(CustomerCategory)).value,
            "first_name": "Walk",
            "last_name": f"Owner {held.run[:8]}",
        },
    )
    assert business != person

    # 2. the same name and e-mail: the customer already held is the one given
    assert new_customer("matched", company) == business
    # the same name alone: the likely double is said first
    with pytest.raises(ActionRefused, match=r"customers\.refused\.double"):
        new_customer("double", company | {"email": ""})

    # 3. the pin on the address
    with cast.staff("desk", FRONT) as ctx:
        address_id = ctx.db.scalars(
            select(CustomerAddress.id).where(CustomerAddress.account_id == business)
        ).one()
        set_pin(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            actor=UUID(ctx.actor_id),
            address_id=address_id,
            latitude=Decimal("6.500000"),
            longitude=Decimal("3.300000"),
        )

    # 4. billing: prepaid, in the company's currency
    with cast.staff("desk", FRONT) as ctx:
        account = open_customer_account(ctx, business, "prepaid", f"{key}:account")
        held.ids["customer"] = str(business)
        held.ids["account_of_customer"] = str(account)

    # 5. the reseller the customer belongs to
    with cast.staff("reseller desk", RESELLER_DESK) as ctx:
        organisation = customer_by_the_list(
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
    reseller = UUID(held.ids["reseller"])
    with cast.staff("reseller desk", RESELLER_DESK) as ctx:
        row = ctx.db.get(ResellerAccount, reseller)
        pending = str(getattr(row.status, "value", row.status)) != "active"
    if pending:
        with cast.staff("reseller desk", RESELLER_DESK) as ctx:
            carry_out(
                ctx,
                ResellerAccount,
                "activate",
                reseller,
                key=f"{key}:activate",
                values={"why": "Agreement signed"},
                reason="Walk",
            )
    with cast.staff("reseller desk", RESELLER_DESK) as ctx:
        make(
            ctx,
            held,
            f"{key}:link",
            "link",
            "reseller_customer",
            given={"account_id": str(reseller), "customer_id": str(business)},
        )

    # 6. the service they take, with the kind of its connection
    with cast.staff("desk", FRONT) as ctx:
        make(
            ctx,
            held,
            f"{key}:subscription",
            "subscription",
            "subscription",
            given={
                "customer_id": str(business),
                "price": _price_of(ctx, held),
                "invoice_every": "month:1",
                "billed": "advance",
                "starts_on": ctx.now.date().isoformat(),
                "tax_category": "none",
                "price_includes_tax": "false",
                "agreed_amount": "",
                "connection_kind": "Fibre",
            },
        )

    # what the desk then reads
    with cast.staff("desk", FRONT) as ctx:
        scope = TenantScope(ctx.tenant_id)
        assert str(business) in [one.id for one in find_customers(ctx, name, 10)]
        terms = get_effective_account_terms(
            ctx.db, scope=scope, account_id=account, at=ctx.now + timedelta(seconds=2)
        )
        assert terms.contract_type.value == "prepaid"
        contacts = ctx.db.scalar(
            select(func.count())
            .select_from(CustomerContact)
            .where(CustomerContact.account_id == business)
        )
        assert contacts == 1
        stored = ctx.db.get(CustomerAddress, address_id)
        assert stored.latitude == Decimal("6.500000")
        bound = ctx.db.scalars(
            select(ResellerCustomerAccountBinding.account_id).where(
                ResellerCustomerAccountBinding.tenant_id == ctx.tenant_id,
                ResellerCustomerAccountBinding.customer_account_ref == str(business),
            )
        ).all()
        assert bound == [reseller]
        contract = ctx.db.get(SubscriptionContract, UUID(held.ids["subscription"]))
        assert contract.connection_kind == "Fibre"
