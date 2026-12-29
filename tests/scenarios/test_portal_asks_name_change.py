"""A customer asks for another name and a person decides. What was invoiced
before keeps the old name.

Written new, not run. Until D-524 is repaired in the kernel the create road
refuses every request.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID, uuid4

import pytest
from dotmac_billing import models
from dotmac_customers.models import CustomerAccount
from dotmac_customers.name_change import ASKS, CHANGE, NameChange
from dotmac_kernel.doctype_resource import create_own
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.outside_switches import LISTS_DOMAIN
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def test_the_name_changes_only_once_a_person_accepts(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    account_id = UUID(held.ids["customer"])
    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            LISTS_DOMAIN,
            "outside_customers.name_change.customer.create",
            "true",
            tenant_id=ctx.tenant_id,
        )
        account = ctx.db.get(CustomerAccount, account_id)
        party, before = account.party_id, account.display_name
    with cast.outside("customer", party) as ctx:
        with pytest.raises(ActionRefused):  # the name they have
            create_own(ctx, ASKS, {"new_name": before}, uuid4().hex)
        made = create_own(ctx, ASKS, {"new_name": "Lake  Traders"}, uuid4().hex)
        with pytest.raises(ActionRefused):  # one waits at a time
            create_own(ctx, ASKS, {"new_name": "Another"}, uuid4().hex)
        assert ctx.db.get(CustomerAccount, account_id).display_name == before
    with cast.staff("manager", frozenset({CHANGE})) as ctx:
        carry_out(ctx, NameChange, "accept", made, key=f"{key}:yes")
        assert ctx.db.get(CustomerAccount, account_id).display_name == "Lake Traders"
        invoice = ctx.db.scalars(select(models.BillingDocument)).first()
        assert invoice.customer_snapshot["legal_name"] == before
