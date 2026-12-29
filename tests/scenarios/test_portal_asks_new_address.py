"""A customer asks in their portal to be served at another address: coverage is
asked there and sales get an ordinary enquiry from that person on that customer.

Written new, not run. Until D-524 is repaired in the kernel the create road
refuses every request.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID, uuid4

import pytest
from dotmac_customers.models import CustomerAccount
from dotmac_kernel.doctype_resource import create_own
from dotmac_kernel.list_action import ActionNotFound
from dotmac_kernel.lists import FieldErrors, ListContext
from dotmac_kernel.outside_switches import LISTS_DOMAIN
from dotmac_kernel.places import Level, Place
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_sales.intake import ENQUIRY
from dotmac_sales.models import Lead, LeadEnquiry
from sqlalchemy import select

from tests.scenarios.journey import Held
from tests.scenarios.people import Cast, seen
from tests.scenarios.portal_person import person_of_two
from tests.scenarios.roles import OPEN_CUSTOMER, SETUP, of
from tests.scenarios.selling import _customer


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _area(ctx: ListContext) -> str:
    """A made-up area, and the words it is chosen by."""
    above = None
    names = ("Made-up land", "North state", "Hill government", "Lake area")
    for level, name in zip(
        (Level.COUNTRY, Level.STATE, Level.LOCAL_GOVERNMENT, Level.AREA),
        names,
        strict=True,
    ):
        row = Place(
            id=uuid4(),
            tenant_id=ctx.tenant_id,
            name=name,
            level=level,
            parent=above,
            active=True,
        )
        ctx.db.add(row)
        ctx.db.flush()
        above = row.id
    return ", ".join(reversed(names[1:]))


def _set_up(cast: Cast, held: tuple[Held, ...], *, on: bool) -> tuple[str, list[UUID]]:
    with cast.staff("setup", of(SETUP, OPEN_CUSTOMER)) as ctx:
        for one in held:
            _customer(ctx, one, f"walk:{one.run}")
        if on:
            upsert_by_key(
                ctx.db,
                LISTS_DOMAIN,
                "outside_sales.lead_enquiry.customer.create",
                "true",
                tenant_id=ctx.tenant_id,
            )
        parties = [
            ctx.db.get(CustomerAccount, UUID(one.ids["customer"])).party_id
            for one in held
        ]
        return _area(ctx), parties


def test_refused_while_the_switch_is_off(cast: Cast) -> None:
    held = Held()
    area, (party,) = _set_up(cast, (held,), on=False)
    with cast.outside("customer", party) as ctx:
        # not found, to them
        with pytest.raises(ActionNotFound, match=r"^create$"):
            create_own(ctx, ENQUIRY, {"area_said": area}, uuid4().hex)


@pytest.mark.journey("J50")
def test_the_enquiry_is_theirs_and_coverage_is_kept(cast: Cast) -> None:
    held, other = Held(), Held()
    area, (party, another) = _set_up(cast, (held, other), on=True)
    with cast.outside("customer", party) as ctx:
        with pytest.raises(FieldErrors):  # an area that isn't offered
            create_own(ctx, ENQUIRY, {"area_said": "Nowhere"}, uuid4().hex)
        token = uuid4().hex
        asked = {"area_said": area, "street": "1 Lake  Road", "message": "A shop"}
        made = create_own(ctx, ENQUIRY, asked, token)
        assert create_own(ctx, ENQUIRY, asked, token) == made
        row = ctx.db.get(LeadEnquiry, made)
        assert str(row.customer_id) == held.ids["customer"]
        assert (row.street, row.area_said) == ("1 Lake Road", area)
        assert row.place_id is not None and row.coverage_answer == "unknown"
        assert ctx.db.get(Lead, row.lead_id).party_id == party
    with cast.outside("customer", another) as ctx:
        assert seen(ctx, ENQUIRY.model.__kind__.code, made) is None


def test_a_person_with_two_accounts_says_which(cast: Cast) -> None:
    first, second = Held(), Held()
    area, _ = _set_up(cast, (first, second), on=True)
    with cast.staff("setup", SETUP) as ctx:
        party = person_of_two(
            ctx, (UUID(first.ids["customer"]), UUID(second.ids["customer"]))
        )
    theirs = UUID(second.ids["customer"])
    with cast.outside("customer", party) as ctx:
        with pytest.raises(FieldErrors):
            create_own(ctx, ENQUIRY, {"area_said": area}, uuid4().hex)
        with pytest.raises(ActionNotFound, match=r"^create$"):  # not theirs
            create_own(ctx, ENQUIRY, {"area_said": area}, uuid4().hex, account=uuid4())
        made = create_own(
            ctx, ENQUIRY, {"area_said": area}, uuid4().hex, account=theirs
        )
        assert ctx.db.get(LeadEnquiry, made).customer_id == theirs
        assert len(ctx.db.scalars(select(LeadEnquiry)).all()) == 1
        # for the other account it is its own lead; for the same one it isn't
        ask = {"area_said": area}
        own = UUID(first.ids["customer"])
        other = create_own(ctx, ENQUIRY, ask, uuid4().hex, account=own)
        again = create_own(ctx, ENQUIRY, ask, uuid4().hex, account=theirs)
        leads = [ctx.db.get(LeadEnquiry, one).lead_id for one in (made, other, again)]
        assert leads[0] == leads[2] != leads[1]
