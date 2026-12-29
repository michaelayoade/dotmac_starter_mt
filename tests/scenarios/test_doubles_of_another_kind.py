"""On each customer, reseller and supplier-offer page a supplier already held is
named as a likely double, and somebody who is also a supplier can still be
changed by who holds every right (D-1456). Written new, not run."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from uuid import uuid4

import pytest
from dotmac_customers import lists, pages
from dotmac_customers.resource import ACCOUNT
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.doctype_resource import loaded_resources
from dotmac_kernel.lists import ListSpec
from dotmac_kernel.models import PartyType
from dotmac_kernel.testing.kind_conformance import World
from dotmac_party import directory, openers
from dotmac_payables.models import SupplierOffer
from dotmac_reseller_management.definitions import REQUEST

from tests.scenarios.journey import Held, kind, make
from tests.scenarios.live_page import as_page
from tests.scenarios.people import Cast

PAGES: dict[str, Callable[[], ListSpec]] = {
    "customers": lambda: lists.LIST_SPEC,
    "account": lambda: ACCOUNT.kind.declared.spec,
    "contacts": lambda: pages.CONTACTS.declared.spec,
    "persons": lambda: pages.PERSONS.declared.spec,
    "reseller request": lambda: REQUEST.kind.declared.spec,
    "supplier offer": lambda: (
        next(
            item for item in loaded_resources() if item.model is SupplierOffer
        ).kind.declared.spec
    ),
}


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.parametrize("page_of", PAGES.values(), ids=PAGES.keys())
def test_a_supplier_is_known_on_the_page(
    cast: Cast, page_of: Callable[[], ListSpec]
) -> None:
    held = Held()
    name = f"Ducts {uuid4().hex[:8]}"
    with cast.acting("boss", "admin") as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}",
            "supplier",
            "supplier",
            given={"name": name, "payment_days": "30"},
        )
        company = ctx.db.get(kind("supplier").model, held.ids["supplier"]).supplier
        page = as_page(ctx, page_of())
        scope = TenantScope(ctx.tenant_id)
        found = directory.find_doubles(
            ctx.db, scope=scope, can=page.can, kind=PartyType.organization, name=name
        )
        assert company in {party for party, _ in found}
        through = openers.through_any(ctx.db, ctx.tenant_id, company, page.can)
        openers.require_change(
            ctx.db, scope=scope, party_id=company, through=through, can=page.can
        )
