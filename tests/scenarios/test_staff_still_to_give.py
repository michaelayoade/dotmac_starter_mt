"""Somebody hired by phone only is told what they lack, by the pages: setting up
their account without an address is refused in words (D-2462), and once they gave
notice their staff record opens and their own details lead to the addresses for
their final papers (D-2461). Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel.lists import SaidRefusal
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_people import final_papers, own_details
from dotmac_people.models import Employee
from dotmac_people.settings import FINAL_PAPERS_BY_LINK
from sqlalchemy import select

from tests.scenarios.browser import browsers, said
from tests.scenarios.hired_staff import (
    ADMINISTRATOR,
    HR_MANAGER,
    HR_OFFICER,
    employed,
    own_address,
)
from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP
from tests.scenarios.second_step import own_code
from tests.scenarios.staff_browser import signs_in

__all__ = ["own_address"]

_LACKS = "Private e-mail for your final papers"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J68")
def test_setting_up_somebody_without_an_address_says_what_lacks(
    cast: Cast, own_address: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.acting(*HR_OFFICER) as ctx:
        make(
            ctx,
            held,
            f"{key}:employee",
            "employee",
            "employee",
            given={
                "first_name": "Made-up",
                "last_name": f"Phone {held.run[:8]}",
                "contact": f"0800{int(held.run[:6], 16):08d}"[:11],
                "joined_on": ctx.now.date().isoformat(),
            },
        )
    code = own_code(cast, ADMINISTRATOR)
    with (
        cast.acting(*ADMINISTRATOR) as ctx,
        pytest.raises(SaidRefusal) as refused,
    ):
        act(
            ctx,
            held,
            f"{key}:set-up",
            "employee",
            "employee",
            "set_up_account",
            values={"account_address": ""},
            own_code=code,
        )
    assert refused.value.word is not None
    assert refused.value.word.default == "Say an e-mail address."


@pytest.mark.journey("J68")
def test_a_leaver_is_led_to_the_addresses_for_their_final_papers(
    cast: Cast, own_address: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    spec = FINAL_PAPERS_BY_LINK
    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(ctx.db, spec.domain, spec.key, "true", tenant_id=ctx.tenant_id)
    employed(cast, held, key, "leaver", who="the leaver")
    with cast.acting(*HR_MANAGER) as ctx:
        day = ctx.now.date().isoformat()
        make(
            ctx,
            held,
            f"{key}:notice",
            "notice",
            "leaving_notice",
            given={
                "employee_id": held.ids["leaver"],
                "giver": "person",
                "leaving_how": "resigned",
                "notice_day": day,
                "final_day_said": day,
                "shorter_because": "Agreed",
            },
        )

    with browsers(cast) as another:
        office = another()
        signs_in(cast, held, office, f"keeper {held.run[:8]}", "hr_manager")
        # opened: 200, and what is still to give is listed on it
        page = office.open(f"/admin/records/employee/{held.ids['leaver']}")
        assert said(page, "Still to give")
        assert said(page, _LACKS)

    with cast.staff("the leaver", frozenset()) as ctx:
        employee = ctx.db.scalars(
            select(Employee.id).where(Employee.id == UUID(held.ids["leaver"]))
        ).one()
        mine = own_details.own_record(ctx, employee)
        assert final_papers.ADDRESS_PAGE in mine.links, "led to no addresses"
        assert _LACKS in {what for what, _ in mine.figures}
