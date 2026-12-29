"""A visit asked for from an outage: the network operator declares it and asks,
a draft appears with no day, technician or amount, asking again while it stands
(also by the network manager) is refused; the planner plans it and later says it
was not done, the next ask makes a second draft, and the outage's history says
who asked. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from dotmac_kernel.history_rights import TRAIL_RIGHT, record_trail
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.models import Party
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_assurance.models import Incident
from dotmac_work_orders.models import WorkOrder
from sqlalchemy import select

from tests.scenarios.journey import NO_RIGHT, Held, carry_out, kind, make
from tests.scenarios.live_page import as_page
from tests.scenarios.people import Cast, sees
from tests.scenarios.teams import PLANNER, technician_in_a_team

NOC = ("network operator", "network_operator")
MANAGER = ("network manager", "network_manager")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J2", part=True)
def test_the_network_asks_for_a_visit_from_an_outage(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.acting(*NOC) as ctx:
        make(
            ctx,
            held,
            f"{key}:outage",
            "outage",
            "incident",
            given={
                "summary": "No service in the area",
                "severity": "critical",
                "affected": f"olt-{held.run[:8]}",
            },
        )
    outage = UUID(held.ids["outage"])
    number = f"outage-{outage.hex[:16]}"
    spec = kind("incident").kind.declared.spec

    def asks(who: tuple[str, str], name: str) -> None:
        with cast.acting(*who) as ctx:
            carry_out(
                as_page(ctx, spec),
                Incident,
                "follow_up",
                outage,
                key=f"{key}:{name}",
                values={"what": "visit"},
            )

    def visits() -> list[WorkOrder]:
        """The visits made for this outage, the first one first."""
        with cast.acting(*PLANNER) as ctx:
            found = list(
                ctx.db.scalars(
                    select(WorkOrder)
                    .where(
                        WorkOrder.tenant_id == ctx.tenant_id,
                        WorkOrder.public_id.startswith(number),
                    )
                    .order_by(WorkOrder.public_id)
                )
            )
            for row in found:
                ctx.db.expunge(row)
            return found

    asks(NOC, "ask")
    (draft,) = visits()
    assert (draft.status, draft.work_type) == ("draft", "outage"), draft.status
    assert draft.title == "No service in the area"
    assert draft.scheduled_start is None, "a day was given by asking"
    assert draft.installer_id is None, "a technician was given by asking"
    assert draft.earning_amount is None, "an amount was given by asking"
    with cast.acting(*NOC) as ctx:
        sees(ctx, "visit", draft.id)

    with cast.acting(*NOC) as ctx:
        carry_out(
            ctx,
            Incident,
            "add_affected",
            outage,
            key=f"{key}:more",
            values={
                "affected": f"mast-{held.run[:8]}",
                "what": "No service in two areas",
            },
        )
    for who, name in ((NOC, "again"), (MANAGER, "manager")):
        with pytest.raises(ActionRefused, match=r"refused\.visit_stands"):
            asks(who, name)
    assert [row.id for row in visits()] == [draft.id], "one outage, two visits"

    technician = technician_in_a_team(cast, held, key)
    when = datetime.now(UTC) + timedelta(days=1)
    plan = {"installer": str(technician), "scheduled_start": when.isoformat()}
    # asking is all the right gives: planning stays the planner's
    with pytest.raises(NO_RIGHT), cast.acting(*NOC) as ctx:
        carry_out(ctx, WorkOrder, "plan", draft.id, key=f"{key}:not", values=plan)
    with cast.acting(*PLANNER) as ctx:
        carry_out(ctx, WorkOrder, "plan", draft.id, key=f"{key}:plan", values=plan)
    (planned,) = visits()
    assert (planned.status, planned.installer_id) == ("scheduled", technician)

    def history() -> int:
        """Lines of the outage's page that say a visit was asked for."""
        with cast.acting(*NOC) as ctx:
            assert ctx.can(TRAIL_RIGHT)
            signed = replace(ctx, actor=ctx.db.get(Party, UUID(ctx.actor_id)))
            lines = record_trail("incident", signed, str(outage), limit=50, offset=0)
            asked = [line for line in lines if "Asked for a visit" in line.text]
            assert all(line.who for line in asked), "nobody is named"
            return len(asked)

    assert history() == 1
    with cast.acting(*PLANNER) as ctx:
        carry_out(
            ctx,
            WorkOrder,
            "not_done",
            draft.id,
            key=f"{key}:not-done",
            reason="Nobody could get in.",
        )
    asks(NOC, "after")
    first, second = visits()
    assert (first.status, second.status) == ("canceled", "draft")
    assert second.public_id == f"{number}-2"
    assert second.title == "No service in two areas"
    assert history() == 2
