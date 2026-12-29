"""HR records a staff member's date of birth on the staff page. Where that
person is also a customer, the customer's identity right is asked as well, for
seeing it and for changing it. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.testing.kind_conformance import World
from dotmac_people import birth_dates

from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast, reached_at
from tests.scenarios.roles import FRONT
from tests.scenarios.selling import new_customer

HR = frozenset(
    {
        "people.employee.read",
        "people.employee.change",
        "people.private.read",
        "people.private.change",
    }
)
IDENTITY = "customers.identity"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def test_a_staff_member_who_is_also_a_customer(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("front", FRONT) as ctx:
        party = new_customer(ctx, "Walk", f"Both {held.run[:8]}").account.party_id
    with cast.staff("hr", HR) as ctx:
        make(
            ctx,
            held,
            f"{key}:employee",
            "employee",
            "employee",
            given={
                "contact": reached_at(ctx, party),
                "use_them": "on",
                "joined_on": ctx.now.date().isoformat(),
            },
        )

    def record(ctx: ListContext, step: str) -> None:
        act(
            ctx,
            held,
            f"{key}:{step}",
            "employee",
            "employee",
            "birth_date",
            values={"born": "1990-05-01"},
        )

    def shown(ctx: ListContext) -> str | None:
        employee = UUID(held.ids["employee"])
        viewer = SimpleNamespace(person_id=UUID(ctx.actor_id), holds=ctx.can)
        return birth_dates.COLUMN.read(
            ctx.db, TenantScope(ctx.tenant_id), [employee], viewer
        ).get(employee)

    with (
        cast.staff("hr", HR) as ctx,
        pytest.raises(ActionRefused, match=r"people\.birth_date\.refused"),
    ):
        record(ctx, "without")
    with cast.staff("hr with identity", HR | {IDENTITY}) as ctx:
        record(ctx, "with")
    with cast.staff("hr with identity", HR | {IDENTITY}) as ctx:
        assert shown(ctx) == "1990-05-01"
    with cast.staff("hr", HR) as ctx:
        assert shown(ctx) is None
