"""A step of an installation project asks for a visit: the Planner makes the
template and the project for a customer, the visit is there as a draft, the
Planner plans it, the contractor does the work and the step is done.

The two handlers run as the program runs them, on the events the presses left:
work-orders drafts the visit, projects finishes the step. Nothing is stood in.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from dotmac_customers.contracts import CustomerCategory
from dotmac_customers.lists import LIST_SPEC
from dotmac_customers.models import CustomerAccount
from dotmac_kernel.list_action import run_action
from dotmac_kernel.messaging.outbox import OutboxEvent
from dotmac_kernel.testing.kind_conformance import World
from dotmac_projects.contracts import VISIT_ASKED_EVENT
from dotmac_projects.finishing import visit_done
from dotmac_work_orders.definitions import DONE_EVENT
from dotmac_work_orders.models import WorkOrder
from dotmac_work_orders.records import visit_asked
from sqlalchemy import select

from tests.scenarios.contractor_sign_in import contractor_signed_in
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.people import Cast
from tests.scenarios.portal_link import app_address

__all__ = ["app_address"]

DESK = ("front desk", "agent")
PLANNER = ("planner", "planner")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _heard(cast: Cast, event_type: str, task: str) -> OutboxEvent:
    """The one event of this kind the presses left for this step."""
    with cast.staff("job", frozenset()) as ctx:
        found = [
            event
            for event in ctx.db.scalars(
                select(OutboxEvent).where(OutboxEvent.event_type == event_type)
            )
            if event.payload.get("task_id") == task
        ]
        assert len(found) == 1, f"not one {event_type} for the step"
        ctx.db.expunge(found[0])
        return found[0]


def _customer(cast: Cast, held: Held, key: str) -> UUID:
    """The front desk adds the customer; the person's id."""
    with cast.acting(*DESK) as ctx:
        account = run_action(
            ctx,
            LIST_SPEC,
            "create",
            "",
            {
                "kind": "person",
                "category": next(iter(CustomerCategory)).value,
                "first_name": "Made-up",
                "last_name": f"Fitted {held.run[:8]}",
                "phone": f"0800{int(held.run[:6], 16):08d}"[:11],
                "email": f"fitted-{held.run[:8]}@example.com",
            },
            None,
            key=f"{key}:customer",
        ).record_id
        return UUID(str(ctx.db.get(CustomerAccount, UUID(str(account))).party_id))


def _planned_from_project(cast: Cast, held: Held, key: str, contractor: UUID) -> UUID:
    """The customer, a template whose step asks for a visit, the project, the
    visit drafted by work-orders and planned for the contractor. The customer's
    person id; ``held`` keeps the visit and the step."""
    code = f"V{held.run[:6]}"
    party = _customer(cast, held, key)

    with cast.acting(*PLANNER) as ctx:
        make(
            ctx,
            held,
            f"{key}:template",
            "template",
            "project_template",
            given={"code": code, "name": "Made-up installation"},
        )
        make(
            ctx,
            held,
            f"{key}:step",
            "step",
            "template_step",
            given={
                "template_id": held.ids["template"],
                "key": "fit",
                "title": "Fit the made-up router",
                "days": "2",
                "opens_visit": "true",
            },
        )
        make(
            ctx,
            held,
            f"{key}:project",
            "project",
            "project",
            given={
                "code": code,
                "name": "One made-up home",
                "template_id": held.ids["template"],
                "customer_id": str(party),
            },
        )
        task = kind("task").model
        held.ids["task"] = str(
            ctx.db.scalars(
                select(task.id).where(task.project_id == UUID(held.ids["project"]))
            ).one()
        )

    # work-orders hears the step's question and drafts the visit
    asked = _heard(cast, VISIT_ASKED_EVENT, held.ids["task"])
    with cast.staff("job", frozenset()) as ctx:
        visit_asked(asked, ctx.db)
    with cast.acting(*PLANNER) as ctx:
        drafted = ctx.db.scalars(
            select(WorkOrder).where(WorkOrder.task_id == UUID(held.ids["task"]))
        ).one()
        assert drafted.customer_id == party, "the visit is for nobody"
        assert str(drafted.project_id) == held.ids["project"]
        held.ids["visit"] = str(drafted.id)

    when = datetime.now(UTC)
    with cast.acting(*PLANNER) as ctx:
        act(
            ctx,
            held,
            f"{key}:plan",
            "visit",
            "visit",
            "plan",
            values={
                "installer": str(contractor),
                "set_scheduled_start": when.isoformat(),
                "set_scheduled_end": (when + timedelta(hours=2)).isoformat(),
            },
        )
    return party


def _contractor_presses(
    cast: Cast,
    held: Held,
    key: str,
    contractor: UUID,
    steps: tuple[tuple[str, dict[str, str]], ...],
) -> None:
    visit = UUID(held.ids["visit"])
    for step, values in steps:
        with cast.outside("installer", contractor) as ctx:
            carry_out(ctx, WorkOrder, step, visit, key=f"{key}:{step}", values=values)


def _step_done_by_the_visit(cast: Cast, held: Held) -> None:
    """Projects hears the finished visit and the step is done, not before."""
    with cast.acting(*PLANNER) as ctx:
        row = ctx.db.get(kind("task").model, UUID(held.ids["task"]))
        assert str(row.status) != "done", "done before anybody heard of the visit"
    done = _heard(cast, DONE_EVENT, held.ids["task"])
    with cast.staff("job", frozenset()) as ctx:
        visit_done(done, ctx.db)
    with cast.acting(*PLANNER) as ctx:
        row = ctx.db.get(
            kind("task").model, UUID(held.ids["task"]), populate_existing=True
        )
        assert str(row.status) == "done", row.status
        assert row.completed_at, "the step has no day of being done"


TO_THE_WORK: tuple[tuple[str, dict[str, str]], ...] = (
    ("accept", {}),
    ("en_route", {}),
    ("arrived", {}),
    ("start", {}),
)
TO_THE_END: tuple[tuple[str, dict[str, str]], ...] = (
    ("sign_off", {"signer": "Made-up Customer", "agrees": "true"}),
    ("complete", {}),
)


@pytest.mark.journey("J2", part=True)
def test_a_project_step_asks_for_a_visit(
    cast: Cast, database: dict[str, str], app_address: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    contractor = contractor_signed_in(cast, database, held, key)
    _planned_from_project(cast, held, key, contractor)
    _contractor_presses(cast, held, key, contractor, TO_THE_WORK + TO_THE_END)
    _step_done_by_the_visit(cast, held)
