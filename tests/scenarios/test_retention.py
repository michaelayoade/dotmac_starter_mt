"""P7: a customer who may leave stands in the at-risk list by a billing fact and
a service fact; a case is opened, worked and closed. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from uuid import UUID

import pytest
from dotmac_customers.retention import RetentionCase
from dotmac_customers.risk import CustomerRisk, refresh
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("P7")
def test_a_customer_who_may_leave_is_kept(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    customer = held.ids["customer"]
    for number in range(3):  # three faults in a month: the service fact
        with cast.acting("care", "agent") as ctx:
            make(
                ctx,
                held,
                f"{key}:ticket{number}",
                f"ticket{number}",
                "ticket",
                given={
                    "title": "No service",
                    "description": "Line down",
                    "customer": customer,
                },
            )
    with cast.acting("care lead", "supervisor") as ctx:
        for code, name in (
            ("retention_reason", "Faults"),
            ("retention_outcome", "Agreed to stay"),
        ):
            make(
                ctx,
                held,
                f"{key}:{code}",
                code,
                code,
                given={"name": f"{name} {held.run[:6]}"},
            )

    with cast.acting("care", "agent") as ctx:
        # the list's job, read twenty days on: the invoice is then overdue
        refresh(ctx.db, ctx.tenant_id, ctx.now + timedelta(days=20))
        rows = {
            row.fact: row
            for row in ctx.db.scalars(
                select(CustomerRisk).where(
                    CustomerRisk.tenant_id == ctx.tenant_id,
                    CustomerRisk.account_id == UUID(customer),
                )
            )
        }
        assert {"money_flows.overdue", "ticketing.many"} <= set(rows), sorted(rows)
        today = ctx.now.date()
        carry_out(
            ctx,
            CustomerRisk,
            "open_case",
            rows["money_flows.overdue"].id,
            key=f"{key}:open",
            values={"risk_reason": held.ids["retention_reason"], "mine": "true"},
        )
        case = ctx.db.scalars(
            select(RetentionCase).where(
                RetentionCase.tenant_id == ctx.tenant_id,
                RetentionCase.account_id == UUID(customer),
            )
        ).one()
        assert str(case.owner_id) == ctx.actor_id, "nobody has the case"
        held.ids["case"] = str(case.id)

    later = today + timedelta(days=3)
    for action, values in (
        ("plan_next", {"next_on": later.isoformat()}),
        (
            "promise",
            {
                "promised_on": later.isoformat(),
                "promise_note": "Pays the invoice",
            },
        ),
    ):
        with cast.acting("care", "agent") as ctx:
            carry_out(
                ctx,
                RetentionCase,
                action,
                UUID(held.ids["case"]),
                key=f"{key}:{action}",
                values=values,
            )
    with cast.acting("care", "agent") as ctx:
        make(
            ctx,
            held,
            f"{key}:contact",
            "contact",
            "retention_contact",
            given={
                "case_id": held.ids["case"],
                "contacted_on": today.isoformat(),
                "outcome_id": held.ids["retention_outcome"],
                "note": "Stays if the line is repaired",
            },
        )
        carry_out(
            ctx,
            RetentionCase,
            "keep",
            UUID(held.ids["case"]),
            key=f"{key}:keep",
            reason="The line was repaired",
        )
    with cast.acting("care", "agent") as ctx:
        case = ctx.db.get(RetentionCase, UUID(held.ids["case"]))
        assert str(case.status).endswith("kept")
        assert case.next_on == later and case.promised_on == later
        assert case.closed_why == "The line was repaired"
