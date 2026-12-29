"""Customers are changed one at a time and many at once, each by its declared
step: an agent may, somebody without the right may not, and one that the step
does not fit is left as it was and said. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_customers.lists import LIST_SPEC
from dotmac_customers.models import CustomerAccount
from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.list_bulk import preview_bulk, run_bulk
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast
from tests.scenarios.selling import new_customer

DESK = ("desk", "agent")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J18")
def test_one_customer_and_then_many_are_changed(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    seal = held.run.encode()
    with cast.acting(*DESK) as ctx:
        ids = [
            str(
                new_customer(
                    ctx,
                    "Walk",
                    f"{name} {held.run[:8]}",
                    email=f"{name.lower()}-{held.run[:8]}@example.com",
                ).account.id
            )
            for name in ("First", "Second", "Third")
        ]
    one, others = ids[0], ids[1:]

    def states(want: list[str]) -> None:
        with cast.acting(*DESK) as ctx:
            found = [
                str(ctx.db.get(CustomerAccount, UUID(i), populate_existing=True).status)
                .rsplit(".", 1)[-1]
                .lower()
                for i in ids
            ]
        assert found == want, found

    # 1. one at a time
    with cast.acting(*DESK) as ctx:
        carry_out(ctx, CustomerAccount, "activate", UUID(one), key=f"{key}:on")
    # no right to change a customer
    with (
        pytest.raises(ForbiddenError),
        cast.acting("books", "accountant") as ctx,
    ):
        carry_out(
            ctx,
            CustomerAccount,
            "suspend",
            UUID(one),
            key=f"{key}:not-theirs",
            reason="No",
        )
    states(["active", "new", "new"])

    # 2. many: the one already active is left and said
    spec = LIST_SPEC
    with cast.acting(*DESK) as ctx:
        shown = preview_bulk(ctx, spec, "activate", ids, key=seal)
        assert shown.skipped, "the active one is not said"
    with cast.acting(*DESK) as ctx:
        run_bulk(ctx, spec, shown.token, key=seal)
    states(["active", "active", "active"])

    # 3. one is suspended with its reason and restored
    for action, state, reason in (
        ("suspend", "suspended", "Asked to pause"),
        ("restore", "active", "Back again"),
    ):
        with cast.acting(*DESK) as ctx:
            carry_out(
                ctx,
                CustomerAccount,
                action,
                UUID(others[0]),
                key=f"{key}:{action}",
                reason=reason,
            )
        states(["active", state, "active"])
