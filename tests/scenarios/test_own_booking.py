"""Whoever approves vehicle bookings and books one for themselves (D-1405):
with the setting off, as it starts, they approve it; with it on, that booking is
refused to them and a colleague's is approved. Written new, not run."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from uuid import UUID, uuid4

import pytest
from dotmac_assets.models import VehicleBooking
from dotmac_assets.settings import SECOND_PERSON_BOOKING
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.testing.kind_conformance import World
from dotmac_people.models import Employee, EmployeeStatus

from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _employed(cast: Cast, person: UUID) -> None:
    with cast.staff("second setting up", frozenset()) as ctx:
        ctx.db.add(
            Employee(
                tenant_id=ctx.tenant_id,
                party_id=person,
                employee_code=uuid4().hex[:12],
                date_of_joining=date.today(),
                status=EmployeeStatus.ACTIVE,
            )
        )
        ctx.db.flush()


def _booked(cast: Cast, held: Held, name: str, person: UUID, day: int) -> UUID:
    with cast.acting("keeper", "stores") as ctx:
        starts = ctx.now + timedelta(days=day)
        return UUID(
            make(
                ctx,
                held,
                f"walk:{held.run}:{name}",
                name,
                "vehicle_booking",
                given={
                    "vehicle_id": held.ids["car"],
                    "person_id": str(person),
                    "starts_at": starts.strftime("%Y-%m-%dT%H:%M"),
                    "ends_at": (starts + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M"),
                    "purpose": "Site visit",
                },
            )
        )


def _approve(cast: Cast, held: Held, record: UUID) -> None:
    with cast.acting("keeper", "stores") as ctx:
        carry_out(
            ctx,
            VehicleBooking,
            "approve",
            record,
            key=f"walk:{held.run}:approve:{record}",
        )


def _car(cast: Cast, held: Held) -> tuple[UUID, UUID]:
    """A vehicle, the keeper who is staff, and a colleague."""
    keeper = cast.hired("keeper", "stores")
    colleague = cast.person("second colleague")
    _employed(cast, keeper)
    _employed(cast, colleague)
    with cast.acting("keeper", "stores") as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}:car",
            "car",
            "vehicle",
            given={
                "code": f"V{held.run[:6]}",
                "make": "Made",
                "model": "Up",
                "year": "2024",
                "asset_id": "",
                "driver_id": "",
            },
        )
    return keeper, colleague


def test_with_the_setting_off_one_approves_ones_own(cast: Cast) -> None:
    held = Held()
    keeper, _ = _car(cast, held)
    _approve(cast, held, _booked(cast, held, "mine", keeper, 2))


def test_with_the_setting_on_ones_own_is_somebody_elses(cast: Cast) -> None:
    held = Held()
    keeper, colleague = _car(cast, held)
    mine = _booked(cast, held, "mine", keeper, 4)
    theirs = _booked(cast, held, "theirs", colleague, 6)
    cast.switch_on(SECOND_PERSON_BOOKING)
    with pytest.raises(ConflictError, match="This booking is yours"):
        _approve(cast, held, mine)
    _approve(cast, held, theirs)
