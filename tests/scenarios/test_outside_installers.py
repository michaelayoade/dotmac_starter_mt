"""Who of the contractors the Plan box offers (D-1617): only with the switch on,
a live sign-in and a contract running on the visit's day; never in the times
offered to a customer. Cases, not a journey's walk. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.models import PortalAccess
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_procurement.models import (
    SupplierContract,
    SupplierContractStatus,
    SupplierStop,
)
from dotmac_work_orders.booking import open_times
from dotmac_work_orders.field import before_it_goes, people_for
from dotmac_work_orders.settings import CONTRACTORS_SEE, CUSTOMERS_CHOOSE
from sqlalchemy import create_engine, select, text

from app.example.visits import planning_people
from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast, seen
from tests.scenarios.teams import PLANNER, technician_in_a_team
from tests.scenarios.test_visit_from_project import _customer


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    """A company of its own for each case: who is offered is every technician
    and contractor of the company, so no other case's may stand in it."""
    company = uuid4()
    admin = create_engine(database["super"])
    with admin.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO tenants (id, name, slug, is_active) "
                "VALUES (:id, :slug, :slug, true)"
            ),
            {"id": company, "slug": f"installers-{company.hex[:12]}"},
        )
    admin.dispose()
    made = Cast(replace(world, organisation=company), database)
    yield made
    made.close()


def _visit(cast: Cast, held: Held, key: str) -> UUID:
    party = _customer(cast, held, key)
    with cast.acting(*PLANNER) as ctx:
        make(
            ctx,
            held,
            f"{key}:visit",
            "visit",
            "visit",
            given={"customer_id": str(party), "warehouse_id": ""},
        )
    return UUID(held.ids["visit"])


def _offered(cast: Cast, visit: UUID) -> dict[str, str]:
    """What the box of "Plan" or "Move" lists: the person, and the words."""
    with cast.acting(*PLANNER) as ctx:
        return {one.value: one.why for one in people_for(ctx, visit)}


def _plan(cast: Cast, held: Held, key: str, person: UUID, at: datetime) -> None:
    with cast.acting(*PLANNER) as ctx:
        act(
            ctx,
            held,
            key,
            "visit",
            "visit",
            "plan",
            values={
                "installer": str(person),
                "set_scheduled_start": at.isoformat(),
                "set_scheduled_end": (at + timedelta(hours=2)).isoformat(),
            },
        )


def _said(cast: Cast, visit: UUID) -> str:
    """ "Check before it goes", as the planner reads it."""
    with cast.acting(*PLANNER) as ctx:
        viewer = Viewer(UUID(ctx.actor_id), ctx.can, ctx.audience, db=ctx.db)
        found = before_it_goes(ctx.db, TenantScope(ctx.tenant_id), [visit], viewer)
        return found.get(visit, "")


def test_a_contractor_is_offered_after_our_own_with_the_word(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    ours = technician_in_a_team(cast, held, key)
    contractor = cast.contractor("contractor")
    visit = _visit(cast, held, key)
    with cast.acting(*PLANNER) as ctx:
        found = [(one.value, one.why) for one in people_for(ctx, visit)]
    assert [value for value, _ in found] == [str(ours), str(contractor)]
    assert "Contractor" not in found[0][1]
    assert found[1][1].startswith("Contractor")


def test_nobody_outside_while_contractors_do_not_see_visits(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    contractor = cast.contractor("contractor")
    visit = _visit(cast, held, key)
    assert str(contractor) in _offered(cast, visit)
    with tenant_session(cast.engine, cast.organisation) as db:
        upsert_by_key(
            db,
            CONTRACTORS_SEE.domain,
            CONTRACTORS_SEE.key,
            False,
            tenant_id=cast.organisation,
        )
    assert str(contractor) not in _offered(cast, visit)


def test_somebody_without_a_live_sign_in_is_not_offered(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    contractor = cast.contractor("contractor")
    visit = _visit(cast, held, key)
    assert str(contractor) in _offered(cast, visit)
    with tenant_session(cast.engine, cast.organisation) as db:
        row = db.scalars(
            select(PortalAccess).where(PortalAccess.party_id == contractor)
        ).one()
        row.is_active = False
    assert str(contractor) not in _offered(cast, visit)


def test_a_contract_that_ends_before_the_visits_day(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    ours = technician_in_a_team(cast, held, key)
    contractor = cast.contractor("contractor")  # thirty days from today
    visit = _visit(cast, held, key)
    assert str(contractor) in _offered(cast, visit)
    _plan(cast, held, f"{key}:plan", ours, datetime.now(UTC) + timedelta(days=40))
    offered = _offered(cast, visit)
    assert str(ours) in offered
    assert str(contractor) not in offered


def test_a_contractor_who_may_no_longer_do_it_is_said(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    ours = technician_in_a_team(cast, held, key)
    contractor = cast.contractor("contractor")
    visit = _visit(cast, held, key)
    _plan(cast, held, f"{key}:plan", contractor, datetime.now(UTC))
    assert "No running contract" not in _said(cast, visit)
    with cast.outside("installer", contractor) as ctx:
        assert seen(ctx, "visit", visit) is not None
    with tenant_session(cast.engine, cast.organisation) as db:
        contract = db.scalars(
            select(SupplierContract).where(SupplierContract.supplier == contractor)
        ).one()
        contract.status = SupplierContractStatus.ENDED
    assert "No running contract on that day" in _said(cast, visit)
    with cast.outside("installer", contractor) as ctx:
        assert seen(ctx, "visit", visit) is None, "still sees it"
    with cast.acting(*PLANNER) as ctx:
        act(
            ctx,
            held,
            f"{key}:move",
            "visit",
            "visit",
            "move",
            values={
                "why": "The contract is over",
                "installer": str(ours),
                "set_scheduled_start": datetime.now(UTC).isoformat(),
            },
        )
    assert "No running contract" not in _said(cast, visit)


def test_the_planning_page_has_a_row_name_for_a_planned_contractor(
    cast: Cast,
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    contractor = cast.contractor("contractor")
    _visit(cast, held, key)

    def named() -> dict[UUID, str]:
        with tenant_session(cast.engine, cast.organisation) as db:
            return {
                person: name
                for person, name, _ in planning_people(db, cast.organisation)
            }

    assert contractor not in named(), "named before they are on a visit"
    _plan(cast, held, f"{key}:plan", contractor, datetime.now(UTC))
    assert named()[contractor].endswith("(Contractor)")


def test_what_else_is_said_of_a_planned_contractor(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    contractor = cast.contractor("contractor")
    visit = _visit(cast, held, key)
    _plan(cast, held, f"{key}:plan", contractor, datetime.now(UTC))

    def seeing(on: bool) -> None:
        with tenant_session(cast.engine, cast.organisation) as db:
            upsert_by_key(
                db,
                CONTRACTORS_SEE.domain,
                CONTRACTORS_SEE.key,
                on,
                tenant_id=cast.organisation,
            )

    seeing(False)
    assert "Contractors don't see visits now" in _said(cast, visit)
    seeing(True)
    assert "Contractors don't see visits now" not in _said(cast, visit)

    def sign_in(live: bool) -> None:
        with tenant_session(cast.engine, cast.organisation) as db:
            row = db.scalars(
                select(PortalAccess).where(PortalAccess.party_id == contractor)
            ).one()
            row.is_active = live

    sign_in(False)
    assert "Has no sign-in as a contractor" in _said(cast, visit)
    sign_in(True)
    assert "Has no sign-in" not in _said(cast, visit)

    with tenant_session(cast.engine, cast.organisation) as db:
        db.add(
            SupplierStop(
                tenant_id=cast.organisation,
                supplier=contractor,
                why="Made-up stop",
                active=True,
            )
        )
    assert "Not to be used" in _said(cast, visit)


def test_a_customer_is_offered_no_time_only_a_contractor_could_keep(
    cast: Cast,
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    visit = _visit(cast, held, key)
    cast.switch_on(CUSTOMERS_CHOOSE)

    def times() -> list[str]:
        with cast.acting(*PLANNER) as ctx:
            return [one.value for one in open_times(ctx, visit)]

    cast.contractor("contractor")
    assert times() == [], "a time is offered that nobody of ours can keep"
    technician_in_a_team(cast, held, key)
    with_contractor = times()
    assert with_contractor, "no time although one of ours is free"
