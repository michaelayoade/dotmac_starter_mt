"""A customer asks in their portal for time to pay, and staff agree. The request
goes by the portal's own create road, with its own check of whose account it is,
also for a person with two accounts.

Written new, not run. Until D-524 is repaired in the kernel the create road
refuses every request.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from uuid import UUID, uuid4

import pytest
from dotmac_collections.models import PaymentArrangement
from dotmac_customers.models import CustomerAccount
from dotmac_kernel import role_rights
from dotmac_kernel.doctype_resource import create_own
from dotmac_kernel.list_action import ActionNotFound
from dotmac_kernel.lists import ActionRefused, FieldErrors, ListContext
from dotmac_kernel.models import PartyRoleGrant
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_money_flows.arrangement_records import (
    DECIDE,
    ArrangementAsk,
    CustomerArrangement,
)
from dotmac_money_flows.arrangement_screens import ASKS, SEEN
from sqlalchemy import select

from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast
from tests.scenarios.portal_person import page_of, person_of_two
from tests.scenarios.roles import CHASER, SETUP, of


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _switch_on(cast: Cast) -> None:
    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            SettingDomain("money_flows"),
            "arrangement_portal",
            "true",
            tenant_id=ctx.tenant_id,
        )


def _overdue(ctx: ListContext) -> ListContext:
    return replace(ctx, now=ctx.now + timedelta(days=4))


def _asked(held: Held, ctx: ListContext) -> dict[str, str]:
    return {
        "billing_account_id": held.ids["account_of_customer"],
        "number_of_parts": "2",
        "first_day": (ctx.now.date() + timedelta(days=7)).isoformat(),
    }


def _party(cast: Cast, held: Held) -> UUID:
    with cast.staff("setup", SETUP) as ctx:
        return ctx.db.get(CustomerAccount, UUID(held.ids["customer"])).party_id


def test_nothing_is_asked_while_the_switch_is_off(cast: Cast) -> None:
    held = Held()
    invoiced(cast, held, f"walk:{held.run}", "postpaid")
    with cast.outside("customer", _party(cast, held)) as ctx:
        later = _overdue(ctx)
        # not found, to them
        with pytest.raises(ActionNotFound, match=r"^create$"):
            create_own(later, ASKS, _asked(held, later), uuid4().hex)


@pytest.mark.journey("J39")
def test_a_customer_asks_and_staff_agree(cast: Cast) -> None:
    """They ask, staff agree, and they read their own parts on their page."""
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    _switch_on(cast)
    with cast.outside("customer", _party(cast, held)) as ctx:
        later = _overdue(ctx)
        asked = create_own(later, ASKS, _asked(held, later), uuid4().hex)
        row = ctx.db.get(ArrangementAsk, asked)
        assert str(row.customer_id) == held.ids["customer"]
        with pytest.raises(ActionRefused):  # one open request per account
            create_own(later, ASKS, _asked(held, later), uuid4().hex)
    staff = of(CHASER) | {DECIDE}
    with cast.staff("chaser", staff) as ctx:
        # collections reads their own right from the database, not the context
        top = role_rights.super_role(ctx.db, ctx.tenant_id)
        ctx.db.add(
            PartyRoleGrant(
                tenant_id=ctx.tenant_id, party_id=ctx.actor.id, role_id=top.id
            )
        )
        ctx.db.flush()
        carry_out(_overdue(ctx), ArrangementAsk, "agree", asked, key=f"{key}:yes")
        kept = ctx.db.scalars(select(PaymentArrangement)).one()
        seen = ctx.db.get(CustomerArrangement, kept.id)
        assert seen is not None
        assert str(seen.customer_id) == held.ids["customer"]
        kept_id, parts = seen.id, seen.parts_said
    with cast.outside("customer", _party(cast, held)) as ctx:
        assert parts in page_of(ctx, SEEN.code, kept_id)


def test_a_person_with_two_accounts_says_which(cast: Cast) -> None:
    first, second = Held(), Held()
    invoiced(cast, first, f"walk:{first.run}", "postpaid")
    invoiced(cast, second, f"walk:{second.run}", "postpaid", beside=first)
    _switch_on(cast)
    with cast.staff("setup", SETUP) as ctx:
        party = person_of_two(
            ctx, (UUID(first.ids["customer"]), UUID(second.ids["customer"]))
        )
    theirs = UUID(second.ids["customer"])
    with cast.outside("customer", party) as ctx:
        later = _overdue(ctx)
        with pytest.raises(FieldErrors):  # which of the two isn't said
            create_own(later, ASKS, _asked(second, later), uuid4().hex)
        with pytest.raises(ActionRefused):  # the other's billing account
            create_own(later, ASKS, _asked(first, later), uuid4().hex, account=theirs)
        made = create_own(
            later, ASKS, _asked(second, later), uuid4().hex, account=theirs
        )
        assert ctx.db.get(ArrangementAsk, made).customer_id == theirs
