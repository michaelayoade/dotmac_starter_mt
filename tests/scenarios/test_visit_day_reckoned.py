"""The planner plans two visits, the administrator switches the technician's day
and travel time on at the visit settings page, and the technician's page says the
way to the second one, or that it is not known, or says nothing where travel is
off. A visit moved to a later day keeps the day first agreed. No position is
read. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from dotmac_kernel.display import settings_display
from dotmac_kernel.settings_pages import field_token
from dotmac_kernel.testing.kind_conformance import World
from dotmac_work_orders.models import WorkOrder

from tests.scenarios.browser import Browser, browsers
from tests.scenarios.hired_staff import own_address
from tests.scenarios.journey import Held, carry_out, kind, make
from tests.scenarios.people import FIRST_ADMINISTRATOR, Cast
from tests.scenarios.second_step import signs_in_as
from tests.scenarios.teams import PLANNER

__all__ = ["own_address"]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _visit_settings(office: Browser, **said: str) -> None:
    """The visit settings page, opened and saved with a reason."""
    path = "/admin/settings/page/work_orders.visits"
    saved = office.send(
        office.open(path),
        path,
        reason="How we reckon the day",
        **{
            f"v_{field_token('work_orders', name)}": value
            for name, value in said.items()
        },
    )
    assert saved.status_code == 303, "the settings were not saved"


@pytest.mark.journey("J2", part=True)
def test_travel_time_and_the_first_agreed_day(cast: Cast, own_address: None) -> None:
    held = Held()
    key = f"walk:{held.run}"
    technician = cast.contractor("technician")
    with cast.acting(*PLANNER) as ctx:
        zone = settings_display(ctx.db, ctx.tenant_id).timezone
    first_times = {}
    for minutes, name in enumerate(("first", "second"), start=1):
        # noon of the company's own day, which is the day "my day" lists
        start = datetime.now(zone).replace(
            hour=12, minute=minutes, second=0, microsecond=0
        )
        first_times[name] = start
        with cast.acting(*PLANNER) as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "visit",
                given={"title": f"Repair, {name}", "warehouse_id": ""},
            )
        with cast.acting(*PLANNER) as ctx:
            carry_out(
                ctx,
                WorkOrder,
                "plan",
                UUID(held.ids[name]),
                key=f"{key}:{name}:plan",
                values={
                    "installer": str(technician),
                    "scheduled_start": start.isoformat(),
                },
            )

    def ways() -> list[str] | None:
        """The "Travel to it" column of the technician's own day."""
        with cast.outside("installer", technician) as ctx:
            (table,) = kind("visit").outside_figures["installer"](ctx, None).tables
            if "Travel to it" not in table.columns:
                return None
            at = table.columns.index("Travel to it")
            return [row[at] for row in table.rows]

    with browsers(cast) as another:
        # the administrator: the planner can't save this page yet (D-2024)
        office = another()
        signs_in_as(cast, office, (FIRST_ADMINISTRATOR, "staff"))
        _visit_settings(
            office,
            technician_day="on",
            travel_between_visits="fixed",
            travel_minutes="45",
        )
        assert ways() == ["", "45 min"], ways()
        # neither visit has a map point: never a guess
        _visit_settings(office, travel_between_visits="distance")
        assert ways() == ["", "Not known"], ways()
        _visit_settings(office, travel_between_visits="off")
        assert ways() is None, "a travel column although the company reckons none"

    second = UUID(held.ids["second"])
    later = datetime.now(UTC) + timedelta(days=3)
    with cast.acting(*PLANNER) as ctx:
        carry_out(
            ctx,
            WorkOrder,
            "move",
            second,
            key=f"{key}:move",
            reason="The customer is away today",
            values={"scheduled_start": later.isoformat()},
        )
    with cast.acting(*PLANNER) as ctx:
        row = ctx.db.get(WorkOrder, second, populate_existing=True)
        assert row.scheduled_start == later, "it did not move"
        assert row.first_agreed_start == first_times["second"], "the first day moved"
        shown = kind("visit").reader.records(ctx, [str(second)])[str(second)]
        assert shown["first_agreed_start"], "the visit does not show the first day"
