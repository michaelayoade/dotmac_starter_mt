"""Many services at once: an operator holds two, sees what that would do before
it is done, releases them, and an administrator ends both, each by itself.

The page does each ticked row in a transaction of its own; here the preview is
taken over both and each is then done by the same action. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel.list_bulk import BulkForbidden, preview_bulk
from dotmac_kernel.testing.kind_conformance import World
from dotmac_services.models import ServiceInstance

from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, act, kind
from tests.scenarios.people import Cast
from tests.scenarios.roles import ACTIVATE, SUBSCRIBE, of
from tests.scenarios.selling import _activate, _subscribe
from tests.scenarios.service_of import make_service


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J32")
def test_two_services_held_released_and_ended(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid", service=True)
    first = make_service(cast, held, key)
    # a second subscription of the same plan for the same customer
    for step, rights in ((_subscribe, SUBSCRIBE), (_activate, ACTIVATE)):
        with cast.staff("desk", of(rights)) as ctx:
            step(ctx, held, f"{key}:second{step.__name__}")
    held.sent.pop("service")
    second = make_service(cast, held, f"{key}:second")
    both = [str(first), str(second)]
    cast.run_job("services", "run_services")
    spec = kind("service").kind.declared.spec
    seal = held.run.encode()

    def states() -> list[str]:
        with cast.acting("operator", "network_operator") as ctx:
            return [
                str(
                    ctx.db.get(
                        ServiceInstance, UUID(one), populate_existing=True
                    ).status.value
                )
                for one in both
            ]

    assert states() == ["active", "active"]
    why = {"why": "Abuse report"}
    # an agent may not hold services
    with (
        pytest.raises(BulkForbidden),
        cast.acting("agent", "agent") as ctx,
    ):
        preview_bulk(ctx, spec, "hold", both, key=seal, values=why)

    def each(who: str, role: str, action: str, values: dict[str, str] | None) -> None:
        with cast.acting(who, role) as ctx:
            shown = preview_bulk(ctx, spec, action, both, key=seal, values=values)
            assert shown.lines and not shown.skipped, "what it would do is not shown"
        for number, one in enumerate(both):
            held.ids["chosen"] = one
            with cast.acting(who, role) as ctx:
                act(
                    ctx,
                    held,
                    f"{key}:{action}{number}",
                    "chosen",
                    "service",
                    action,
                    values=values,
                )

    each("operator", "network_operator", "hold", why)
    assert states() == ["suspended", "suspended"]
    each("operator", "network_operator", "release_hold", None)
    assert states() == ["active", "active"]
    ending = {"why": "Moved away", "end_subscription": "true"}
    each("operator", "network_operator", "end", ending)
    assert states() == ["terminated", "terminated"]
