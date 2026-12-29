"""A person gives their own tax number; it waits, and applies when HR agrees.

Written only: it has not been run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel.doctype_resource import give_secret
from dotmac_kernel.lists import SaidRefusal
from dotmac_kernel.record_secrets import open_secret_of
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_people import number_changes
from dotmac_people.own_details import make_private_row
from dotmac_people.own_work import SECOND_PERSON_OWN
from dotmac_people.records import EmployeePrivate, NumberChange
from sqlalchemy import select

from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.people import Cast, reached_at
from tests.scenarios.roles import HR

RIGHTS = HR | {
    "people.number_change.read",
    "people.number_change.decide",
    "people.private.show",
}


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E48")
def test_a_change_of_a_number_waits_for_hr(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    person = cast.person("second member of staff")
    # who decides must be able to see the number: asked of the grants
    cast.hired("second approver", "hr_manager")

    with cast.staff("hr", RIGHTS) as ctx:
        make(
            ctx,
            held,
            f"{key}:employee",
            "employee",
            "employee",
            given={
                "contact": reached_at(ctx, person),
                "use_them": "on",
                "joined_on": ctx.now.date().isoformat(),
            },
        )
        make_private_row(ctx.db, ctx.tenant_id, held.ids["employee"])
    with cast.staff("second member of staff", frozenset()) as ctx:
        mine = ctx.db.scalars(
            select(EmployeePrivate).where(
                EmployeePrivate.employee_id == held.ids["employee"]
            )
        ).one()
        give_secret(
            ctx,
            kind("employee_private"),
            mine.id,
            "tax_secret_sealed",
            "made-up-0001",
        )
        assert mine.tax_secret_sealed is None
    with cast.staff("second approver", RIGHTS) as ctx:
        asked = ctx.db.scalars(
            select(NumberChange).where(NumberChange.employee_id == held.ids["employee"])
        ).one()
        held.ids["change"] = str(asked.id)
        act(ctx, held, f"{key}:agree", "change", "number_change", "agree")
    with cast.staff("hr", RIGHTS) as ctx:
        row = ctx.db.scalars(
            select(EmployeePrivate).where(
                EmployeePrivate.employee_id == held.ids["employee"]
            )
        ).one()
        assert open_secret_of(row, "tax_secret_sealed") == "made-up-0001"
        asked = ctx.db.get(NumberChange, asked.id)
        assert asked.status == "agreed" and asked.new_secret_sealed is None

    # given again and refused: the old number stays, and they are told why
    with cast.staff("second member of staff", frozenset()) as ctx:
        give_secret(
            ctx,
            kind("employee_private"),
            row.id,
            "tax_secret_sealed",
            "made-up-0002",
        )
    with cast.staff("second approver", RIGHTS) as ctx:
        again = ctx.db.scalars(
            select(NumberChange).where(
                NumberChange.employee_id == held.ids["employee"],
                NumberChange.status == "asked",
            )
        ).one()
        carry_out(
            ctx,
            NumberChange,
            "refuse",
            again.id,
            key=f"{key}:refuse",
            reason="Not as on the certificate",
        )
    with cast.staff("hr", RIGHTS) as ctx:
        said = number_changes.refused(ctx.db, ctx.tenant_id, asked.employee_id)
        assert said == [("Tax number", "not changed: Not as on the certificate")]
        row = ctx.db.get(EmployeePrivate, row.id)
        assert open_secret_of(row, "tax_secret_sealed") == "made-up-0001"

    # one waits, the wait is switched off, a newer one is given: the older closes
    with cast.staff("second member of staff", frozenset()) as ctx:
        give_secret(
            ctx, kind("employee_private"), row.id, "tax_secret_sealed", "made-up-0003"
        )
    with cast.staff("hr", RIGHTS) as ctx:
        upsert_by_key(
            ctx.db,
            number_changes.DOMAIN,
            number_changes.NUMBERS_WAIT.key,
            "false",
            tenant_id=ctx.tenant_id,
        )
    with cast.staff("second member of staff", frozenset()) as ctx:
        give_secret(
            ctx, kind("employee_private"), row.id, "tax_secret_sealed", "made-up-0004"
        )
    with cast.staff("hr", RIGHTS) as ctx:
        assert not number_changes.waiting(ctx.db, ctx.tenant_id, asked.employee_id)
        row = ctx.db.get(EmployeePrivate, row.id)
        assert open_secret_of(row, "tax_secret_sealed") == "made-up-0004"


@pytest.mark.journey("E48")
def test_the_packs_hr_manager_agrees_and_the_officer_cannot(cast: Cast) -> None:
    held = Held()
    _asks_their_own(cast, held, "second member of staff", "staff")
    with cast.acting("hr officer", "hr_officer") as ctx:
        assert not ctx.can("people.private.show")
        assert not ctx.can("people.number_change.decide")
    with cast.acting("hr manager", "hr_manager") as ctx:
        act(ctx, held, f"walk:{held.run}:agree", "change", "number_change", "agree")
        asked = ctx.db.get(NumberChange, UUID(held.ids["change"]))
        ctx.db.refresh(asked)
        assert asked.status == "agreed", "the pack's HR manager could not agree"


def _asks_their_own(cast: Cast, held: Held, name: str, role: str) -> None:
    """A person of this role gives their own number and it waits."""
    person = cast.hired(name, role)
    with cast.staff("hr", RIGHTS) as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}:employee",
            "employee",
            "employee",
            given={
                "contact": reached_at(ctx, person),
                "use_them": "on",
                "joined_on": ctx.now.date().isoformat(),
            },
        )
        make_private_row(ctx.db, ctx.tenant_id, held.ids["employee"])
    with cast.staff(name, frozenset()) as ctx:
        mine = ctx.db.scalars(
            select(EmployeePrivate).where(
                EmployeePrivate.employee_id == held.ids["employee"]
            )
        ).one()
        give_secret(
            ctx,
            kind("employee_private"),
            mine.id,
            "tax_secret_sealed",
            "made-up-0009",
        )
    with cast.staff("hr", RIGHTS) as ctx:
        held.ids["change"] = str(
            ctx.db.scalars(
                select(NumberChange.id).where(
                    NumberChange.employee_id == held.ids["employee"]
                )
            ).one()
        )


def _second_person(cast: Cast, on: bool) -> None:
    with cast.staff("hr", RIGHTS) as ctx:
        upsert_by_key(
            ctx.db,
            SECOND_PERSON_OWN.domain,
            SECOND_PERSON_OWN.key,
            "true" if on else "false",
            tenant_id=ctx.tenant_id,
        )


@pytest.mark.journey("E48", part=True)
def test_deciding_their_own_follows_the_second_person_setting(cast: Cast) -> None:
    held = Held()
    _asks_their_own(cast, held, "second own approver", "hr_manager")
    _second_person(cast, True)
    with (
        pytest.raises(SaidRefusal) as said,
        cast.staff("second own approver", RIGHTS) as ctx,
    ):
        act(ctx, held, f"walk:{held.run}:own", "change", "number_change", "agree")
    assert said.value.word.default == "Somebody else decides this."
    _second_person(cast, False)
    with cast.staff("second own approver", RIGHTS) as ctx:
        act(ctx, held, f"walk:{held.run}:alone", "change", "number_change", "agree")


@pytest.mark.journey("E48", part=True)
def test_an_administrator_who_may_not_see_numbers_cannot_decide(cast: Cast) -> None:
    held = Held()
    _asks_their_own(cast, held, "second owner", "hr_manager")
    cast.hired("second administrator", "admin")
    with (
        pytest.raises(SaidRefusal) as said,
        cast.staff("second administrator", RIGHTS) as ctx,
    ):
        act(ctx, held, f"walk:{held.run}:admin", "change", "number_change", "agree")
    assert said.value.word.default == "You can't decide this."
