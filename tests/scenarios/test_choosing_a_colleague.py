"""A working role chooses a colleague by name (D-1396): the Planner finds a
technician who works here, not one who left, and sees no phone of theirs; what
a change or merge asks of somebody who is staff and customer is what the
customer's records ask. Written new, not run."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from uuid import UUID, uuid4

import pytest
from dotmac_customers.commands import OpenPersonAccount, open_customer
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_query import DatasetQuery, QueryRefused
from dotmac_kernel.datasets import Use, Viewer
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.kind_conformance import World
from dotmac_party import lists, openers
from dotmac_party.directory import NewPerson, Reach, make_person
from dotmac_people.models import Employee, EmployeeStatus

from tests.scenarios.people import Cast


@pytest.fixture(scope="module")
def cast(shared_world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(shared_world, database)
    yield made
    made.close()


def _staff(cast: Cast, status: EmployeeStatus) -> UUID:
    """A person with a phone and a staff record, made by somebody else."""
    with cast.staff("second setting up", frozenset()) as ctx:
        person = make_person(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            can=lambda _right: True,
            actor=ctx.actor.id,
            person=NewPerson(
                "Made-up",
                f"Colleague {uuid4().hex[:8]}",
                (Reach("phone", f"+1202555{uuid4().int % 10000:04d}"),),
                confirmed_new=True,
            ),
        )
        employee = Employee(
            tenant_id=ctx.tenant_id,
            party_id=person,
            employee_code=uuid4().hex[:12],
            date_of_joining=date.today(),
            status=EmployeeStatus.ACTIVE,
        )
        ctx.db.add(employee)
        ctx.db.flush()
        if status != EmployeeStatus.ACTIVE:
            employee.status = status
            ctx.db.flush()
    return person


def _read(ctx: ListContext, data, **asked):  # type: ignore[no-untyped-def]
    viewer = Viewer(UUID(ctx.actor_id), ctx.can, ctx.audience, db=ctx.db)
    filters = asked.pop("filters", {})
    query = DatasetQuery(viewer, ("id",), filters, None, 5, road=Use.LIST, **asked)
    return data.reader.page(ctx.db, TenantScope(ctx.tenant_id), query).rows


def _offered(ctx: ListContext, person: UUID) -> bool:
    """As a choice box of persons reads them."""
    return bool(_read(ctx, lists.PEOPLE_DATA, ids=(str(person),), offered=True))


@pytest.mark.parametrize("status", [EmployeeStatus.ACTIVE, EmployeeStatus.ON_LEAVE])
def test_a_planner_chooses_a_colleague_and_sees_no_phone(
    cast: Cast, status: EmployeeStatus
) -> None:
    person = _staff(cast, status)
    with cast.acting("planner", "planner") as ctx:
        assert _offered(ctx, person)
        # their name only: the phone follows a record the Planner sees
        if ctx.can(lists.WAYS_READ):
            assert not _read(ctx, lists.WAYS_DATA, filters={"party_id": str(person)})


@pytest.mark.parametrize(
    "status",
    [
        # DRAFT has no birth or incoming move (D-1459); no new draft colleague.
        EmployeeStatus.RESIGNED,
        EmployeeStatus.TERMINATED,
        EmployeeStatus.RETIRED,
    ],
)
def test_somebody_not_working_here_is_not_offered(
    cast: Cast, status: EmployeeStatus
) -> None:
    person = _staff(cast, status)
    with cast.acting("planner", "planner") as ctx:
        assert not _offered(ctx, person)


def test_somebody_signed_in_to_a_portal_reads_no_colleague(cast: Cast) -> None:
    person = _staff(cast, EmployeeStatus.ACTIVE)
    somebody = cast.person("second portal person")
    with (
        cast.outside("customer", somebody) as ctx,
        pytest.raises(QueryRefused),
    ):
        _offered(ctx, person)


def test_staff_who_is_a_customer_asks_what_the_customer_asks(cast: Cast) -> None:
    person = _staff(cast, EmployeeStatus.ACTIVE)
    with cast.staff("second setting up", frozenset()) as ctx:
        only_staff = openers.missing_rights(
            ctx.db, ctx.tenant_id, person, lambda _right: False
        )
        # a staff record alone opens nothing to change
        assert only_staff == []
        other = open_customer(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            actor_party_id=ctx.actor.id,
            command=OpenPersonAccount(
                "Made-up", f"Buyer {uuid4().hex[:8]}", confirmed_new=True
            ),
        ).account.party_id
        theirs = openers.missing_rights(
            ctx.db, ctx.tenant_id, other, lambda _right: False
        )
        ctx.db.add(
            Employee(
                tenant_id=ctx.tenant_id,
                party_id=other,
                employee_code=uuid4().hex[:12],
                date_of_joining=date.today(),
                status=EmployeeStatus.ACTIVE,
            )
        )
        ctx.db.flush()
        both = openers.missing_rights(
            ctx.db, ctx.tenant_id, other, lambda _right: False
        )
        assert theirs and both == theirs
        assert [o.code for o in openers.opening(ctx.db, ctx.tenant_id, person)] == []
