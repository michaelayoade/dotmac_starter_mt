"""Three rules of the staff figures, from the facts kept on a ticket.

Work handed over counts for who did it; what a rule closed counts for nobody;
time waiting for the customer is not counted. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from uuid import UUID

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_ticketing import confirmation
from dotmac_ticketing.facts import BY_ITSELF, SOLVED, SOLVED_HELD
from dotmac_ticketing.lifecycle import Status, sla_clock_runs
from dotmac_ticketing.models import TenantTicket, TicketFact
from dotmac_ticketing.screens import commands as screen_commands
from sqlalchemy import select

from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.moments import history, switch_on
from tests.scenarios.people import Cast
from tests.scenarios.roles import FRONT, SUPPORT
from tests.scenarios.selling import new_customer


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _raise(cast: Cast, held: Held, name: str, **given: str) -> None:
    with cast.staff("agent A", SUPPORT) as ctx:
        make(
            ctx,
            held,
            f"walk:{held.run}:{name}",
            name,
            "ticket",
            given={"title": "No service", "description": "Line down", **given},
        )


def _press(
    cast: Cast, held: Held, who: str, name: str, action: str, **values: str
) -> None:
    with cast.staff(who, SUPPORT) as ctx:
        carry_out(
            ctx,
            TenantTicket,
            action,
            UUID(held.ids[name]),
            key=f"walk:{held.run}:{name}:{who}:{action}",
            values=values,
        )


@pytest.mark.journey("J1")
def test_a_ticket_through_two_people_counts_for_who_solved_it(cast: Cast) -> None:
    held = Held()
    _raise(cast, held, "handed")
    _press(cast, held, "agent A", "handed", "take")
    _press(cast, held, "agent A", "handed", "comment", body="Looking", tell="")
    _press(cast, held, "agent B", "handed", "take")
    _press(cast, held, "agent B", "handed", "resolve")

    a, b = cast.person("agent A"), cast.person("agent B")
    with cast.staff("lead", SUPPORT) as ctx:
        holders = [
            line.new_value
            for line in history(ctx, held.ids["handed"], "assigned_to_id")
        ]
        assert holders == [str(a), str(b)], "who held it is not kept"
        solved = history(ctx, held.ids["handed"])[-1]
        assert solved.new_value == Status.RESOLVED.value
        assert (solved.actor_kind, solved.actor_id) == (
            "staff",
            b,
        ), "who solved it is not kept"
        counted = ctx.db.scalars(
            select(TicketFact.person_id).where(
                TicketFact.ticket_id == UUID(held.ids["handed"]),
                TicketFact.fact == SOLVED_HELD,
            )
        ).all()
        assert counted == [b], "it does not count for who solved it"


@pytest.mark.journey("J1")
def test_what_a_rule_closed_counts_for_nobody(cast: Cast) -> None:
    held = Held()
    links: list[str] = []

    def mail(db, tenant_id, ticket_id, token, expires) -> None:  # type: ignore[no-untyped-def]
        links.append(token)

    with cast.staff("support lead", SUPPORT) as ctx:
        switch_on(ctx, confirmation_enabled=True, auto_confirm=True)
    with cast.staff("front", FRONT) as ctx:
        opened = new_customer(
            ctx,
            "Walk",
            f"Silent {held.run[:8]}",
            email=f"silent-{held.run[:8]}@example.com",
        )
        held.ids["customer"] = str(opened.account.id)
    _raise(cast, held, "silent", customer=held.ids["customer"])
    _press(cast, held, "agent A", "silent", "take")
    _press(cast, held, "agent A", "silent", "resolve")
    with planted(screen_commands, "confirmation_mail", lambda: mail):
        _press(cast, held, "agent A", "silent", "ask_confirmation")

    # nobody answers, and the time passes
    with cast.staff("job", SUPPORT) as ctx:
        confirmation.settle_due(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            now=ctx.now + timedelta(days=60),
        )
    with cast.staff("lead", SUPPORT) as ctx:
        closed = history(ctx, held.ids["silent"])[-1]
        assert closed.new_value == Status.CLOSED.value, "the rule did not close it"
        assert (closed.actor_kind, closed.actor_id) == (
            "system",
            None,
        ), "a rule's close is kept as a person's"
        alone = ctx.db.scalars(
            select(TicketFact.person_id).where(
                TicketFact.ticket_id == UUID(held.ids["silent"]),
                TicketFact.fact == BY_ITSELF,
            )
        ).all()
        assert alone == [None], "it is not counted apart, for nobody"


@pytest.mark.journey("J1")
def test_waiting_for_the_customer_is_kept_apart(cast: Cast) -> None:
    held = Held()
    with cast.staff("support lead", SUPPORT) as ctx:
        switch_on(ctx, waiting_reason_required=False)
    _raise(cast, held, "waited")
    _press(cast, held, "agent A", "waited", "take")
    _press(cast, held, "agent A", "waited", "await_customer")
    _press(cast, held, "agent A", "waited", "resolve")

    with cast.staff("lead", SUPPORT) as ctx:
        lines = history(ctx, held.ids["waited"])
        waiting = Status.WAITING_ON_CUSTOMER.value
        went = [line for line in lines if line.new_value == waiting]
        came = [line for line in lines if line.old_value == waiting]
        assert len(went) == len(came) == 1, "the wait is not kept at both ends"
        assert went[0].effective_at <= came[0].effective_at
        solved = ctx.db.scalars(
            select(TicketFact).where(
                TicketFact.ticket_id == UUID(held.ids["waited"]),
                TicketFact.fact == SOLVED,
            )
        ).one()
        assert solved.hours is not None and solved.waiting_hours is not None
    assert not sla_clock_runs(Status.WAITING_ON_CUSTOMER), "a wait counts as ours"
