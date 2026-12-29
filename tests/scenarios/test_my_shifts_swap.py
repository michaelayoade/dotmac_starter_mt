"""The HR officer plans and publishes two people's shifts; one asks from "My
shifts" to swap one with the other, named by e-mail, and the officer, who is
neither of them, approves it. A shift that has begun is neither asked about
nor approved, and a colleague who has left takes none. Written new, not run.

The clock and the colleague's leaving day are planted: waiting days out and the
leaving journey are not this walk's.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from uuid import UUID

import pytest
from dotmac_kernel.datasets import OWN
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.record_actions import offers
from dotmac_kernel.testing.commands import refused_saying
from dotmac_kernel.testing.kind_conformance import World, arranged
from dotmac_people.models import Employee
from dotmac_people.records import RotaShift, RotaSwap
from sqlalchemy import select

from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.people import Cast, reached_at, seen

_OFFICER = ("officer", "hr_officer")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E63")
def test_a_swap_is_asked_from_my_shifts(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    emails = {}
    for name in ("worker", "colleague"):
        party = cast.hired(name, "staff")
        with cast.acting(*_OFFICER) as ctx:
            emails[name] = reached_at(ctx, party)
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "employee",
                given={
                    "contact": emails[name],
                    "use_them": "on",
                    "joined_on": ctx.now.date().isoformat(),
                },
            )
    every_day = dict.fromkeys(
        ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"),
        "true",
    )
    with cast.acting(*_OFFICER) as ctx:
        make(
            ctx,
            held,
            f"{key}:pattern",
            "pattern",
            "rota_pattern",
            given={"name": f"Days {held.run[:8]}", "starts": "08:00", "ends": "16:00"}
            | every_day,
        )
    with cast.acting(*_OFFICER) as ctx:
        day = (ctx.now.date() + timedelta(days=2)).isoformat()
        carry_out(
            ctx,
            kind("employee").model,
            "plan_shifts",
            UUID(held.ids["worker"]),
            key=f"{key}:plan",
            values={"pattern": held.ids["pattern"], "first": day, "last": day},
        )
    with cast.acting(*_OFFICER) as ctx:
        held.ids["shift"] = str(ctx.db.scalars(select(RotaShift.id)).one())
        act(ctx, held, f"{key}:publish", "shift", "rota_shift", "publish")

    worker = cast.person("worker")
    shift_id = UUID(held.ids["shift"])
    with cast.outside(OWN, worker) as ctx:
        assert seen(ctx, "rota_shift", shift_id) is not None
        assert "ask_swap" in {o.code for o in offers(ctx, RotaShift, shift_id)}
    with (
        pytest.raises(ConflictError, match="The shift is already theirs"),
        cast.outside(OWN, worker) as ctx,
    ):
        carry_out(
            ctx,
            RotaShift,
            "ask_swap",
            shift_id,
            key=f"{key}:self",
            values={"colleague": emails["worker"]},
        )
    with cast.outside(OWN, worker) as ctx:
        carry_out(
            ctx,
            RotaShift,
            "ask_swap",
            shift_id,
            key=f"{key}:ask",
            values={"colleague": emails["colleague"]},
        )
    with (
        pytest.raises(ConflictError, match="A swap of this shift is already waiting"),
        cast.outside(OWN, worker) as ctx,
    ):
        carry_out(
            ctx,
            RotaShift,
            "ask_swap",
            shift_id,
            key=f"{key}:again",
            values={"colleague": emails["colleague"]},
        )

    # nobody approves it once the shift has begun, nor for one who has left
    colleague = UUID(held.ids["colleague"])
    with cast.acting(*_OFFICER) as ctx:
        swap = ctx.db.scalars(select(RotaSwap)).one()
        held.ids["swap"] = str(swap.id)
        shift = ctx.db.get(RotaShift, shift_id)
        planned = shift.starts_at
    _starts(cast, shift_id, datetime.now(UTC) - timedelta(minutes=5))
    with (
        refused_saying("This shift has already begun."),
        cast.acting(*_OFFICER) as ctx,
    ):
        act(ctx, held, f"{key}:late", "swap", "rota_swap", "approve")
    with (
        pytest.raises(ConflictError, match="This shift has already begun"),
        cast.outside(OWN, worker) as ctx,
    ):
        carry_out(
            ctx,
            RotaShift,
            "ask_swap",
            shift_id,
            key=f"{key}:begun",
            values={"colleague": emails["colleague"]},
        )
    _starts(cast, shift_id, planned)
    _leaves(cast, colleague, datetime.now(UTC).date())
    with (
        refused_saying("The colleague doesn't work that day."),
        cast.acting(*_OFFICER) as ctx,
    ):
        act(ctx, held, f"{key}:left", "swap", "rota_swap", "approve")
    _leaves(cast, colleague, None)

    with cast.acting(*_OFFICER) as ctx:
        swap = ctx.db.scalars(select(RotaSwap)).one()
        assert (swap.status, str(swap.to_employee_id)) == (
            "asked",
            held.ids["colleague"],
        )
        act(ctx, held, f"{key}:approve", "swap", "rota_swap", "approve")
    with cast.outside(OWN, cast.person("colleague")) as ctx:
        theirs = seen(ctx, "rota_shift", shift_id)
        assert theirs is not None and theirs["status"] == "published"
    with cast.outside(OWN, worker) as ctx:
        assert seen(ctx, "rota_shift", shift_id) is None


def _starts(cast: Cast, shift_id: UUID, at: datetime) -> None:
    """The clock, planted: the shift is moved instead of the day waited out."""
    with cast.acting(*_OFFICER) as ctx, arranged(RotaShift):
        ctx.db.get(RotaShift, shift_id).starts_at = at
        ctx.db.flush()


def _leaves(cast: Cast, employee_id: UUID, on: date | None) -> None:
    """The leaving day, planted."""
    with cast.acting(*_OFFICER) as ctx, arranged(Employee):
        ctx.db.get(Employee, employee_id).date_of_leaving = on
        ctx.db.flush()
