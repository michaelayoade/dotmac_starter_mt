"""A conversation from a customer: it waits in a queue, a supervisor gives it to
a person, who answers it by e-mail, and the technician sent out writes to the
customer from the visit into the same conversation.

The message comes in as the integrator hands it over; the mail server is a
stand-in. The warning for an unanswered one is walked in
`test_unanswered_conversation.py`. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from dotmac_inbox import Direction, Message
from dotmac_inbox.models import Conversation
from dotmac_inbox.screens.receive import receive
from dotmac_inbox_operations.service import active_assignment
from dotmac_kernel.testing.kind_conformance import World
from dotmac_ticketing.models import TenantTicket, TicketLinkRow
from dotmac_work_orders.models import WorkOrder
from sqlalchemy import select

from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast
from tests.scenarios.selling import new_customer
from tests.scenarios.teams import technician_in_a_team


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _said(ctx, held: Held) -> list[Message]:  # type: ignore[no-untyped-def]
    return list(
        ctx.db.scalars(
            select(Message)
            .where(
                Message.tenant_id == ctx.tenant_id,
                Message.conversation_id == UUID(held.ids["conversation"]),
                Message.direction == Direction.OUTBOUND,
            )
            .order_by(Message.occurred_at)
        )
    )


@pytest.mark.journey("J4")
def test_a_conversation_from_queue_to_visit(
    cast: Cast, database: dict[str, str]
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    address = f"caller-{held.run[:8]}@example.com"
    with cast.acting("desk", "agent") as ctx:
        agent = ctx.actor_id
        opened = new_customer(ctx, "Walk", f"Caller {held.run[:8]}", email=address)
        account, party = opened.account.id, opened.account.party_id
    with cast.acting("floor", "supervisor") as ctx:
        make(
            ctx,
            held,
            f"{key}:queue",
            "queue",
            "queue",
            given={
                "code": f"q-{held.run[:8]}",
                "name": "Walk support",
                "active": "true",
                "closing_outcomes": "",
                "closing_tag": "false",
                "closing_record": "false",
            },
        )
    with cast.acting("floor", "supervisor") as ctx:
        make(
            ctx,
            held,
            f"{key}:member",
            "member",
            "queue_member",
            given={
                "queue": held.ids["queue"],
                "person": agent,
                "role": "",
                "department": "",
                "team": "",
            },
        )

    with mail_server(cast, database) as mail:
        # the message comes in and is the customer's by its address
        with cast.staff("provider", frozenset()) as ctx:
            chat = receive(
                ctx.db,
                tenant_id=ctx.tenant_id,
                channel="email",
                account_scope="walk",
                contact=address,
                body="My line is slow",
                event_ref=held.run,
                occurred_at=ctx.now,
            )
            assert chat.customer_id == account, "not linked to its sender"
            held.ids["conversation"] = str(chat.id)
        conversation = UUID(held.ids["conversation"])

        # it waits in the queue, then is given to the person
        with cast.acting("desk", "agent") as ctx:
            carry_out(
                ctx,
                Conversation,
                "to_team",
                conversation,
                key=f"{key}:wait",
                values={"queue": held.ids["queue"]},
            )
            held_by = active_assignment(ctx.db, ctx.tenant_id, str(conversation))
            assert held_by is None, "waiting, yet somebody holds it"
        with cast.acting("floor", "supervisor") as ctx:
            carry_out(
                ctx,
                Conversation,
                "assign",
                conversation,
                key=f"{key}:assign",
                values={"queue": held.ids["queue"], "person": agent},
            )
        with cast.acting("desk", "agent") as ctx:
            held_by = active_assignment(ctx.db, ctx.tenant_id, str(conversation))
            assert held_by is not None and held_by.agent_reference == agent
            carry_out(
                ctx,
                Conversation,
                "reply",
                conversation,
                key=f"{key}:reply",
                values={"body": "A technician will come today."},
            )
            assert [m.body for m in _said(ctx, held)] == [
                "A technician will come today."
            ]
        letters = mail.deliver()
        assert any(
            one.address == address and "A technician will come" in one.text
            for one in letters
        ), letters

        # the visit is about the conversation through its ticket
        with cast.acting("desk", "agent") as ctx:
            act(
                ctx,
                held,
                f"{key}:ticket",
                "conversation",
                "conversation",
                "make_ticket",
                values={"title": "Line is slow"},
            )
            ticket = ctx.db.scalars(
                select(TenantTicket)
                .join(TicketLinkRow, TicketLinkRow.ticket_id == TenantTicket.id)
                .where(TicketLinkRow.ref_id == conversation)
            ).one()
            held.ids["ticket"] = str(ticket.id)

        # the visit: planned for the technician, who writes from it
        technician = str(technician_in_a_team(cast, held, key, "engineer"))
        with cast.acting("dispatch", "planner") as ctx:
            make(
                ctx,
                held,
                f"{key}:visit",
                "visit",
                "visit",
                given={
                    "title": "Repair at the house",
                    "ticket_id": held.ids["ticket"],
                    "warehouse_id": "",
                },
            )
        visit = UUID(held.ids["visit"])
        with cast.acting("dispatch", "planner") as ctx:
            assert ctx.db.get(WorkOrder, visit).customer_id == party
        start = datetime.now(UTC)
        with cast.acting("dispatch", "planner") as ctx:
            carry_out(
                ctx,
                WorkOrder,
                "plan",
                visit,
                key=f"{key}:plan",
                values={
                    "installer": technician,
                    "scheduled_start": start.isoformat(),
                    "scheduled_end": (start + timedelta(hours=2)).isoformat(),
                },
            )
        with cast.acting("engineer", "field_technician") as ctx:
            carry_out(
                ctx,
                WorkOrder,
                "write_customer",
                visit,
                key=f"{key}:on-my-way",
                values={"message": "I am on my way."},
            )
        with cast.acting("desk", "agent") as ctx:
            last = _said(ctx, held)[-1]
            assert last.body.endswith("I am on my way."), last.body
            assert str(last.author_id) == technician, "not in his name"
        letters = mail.deliver()
        assert any(
            one.address == address and "I am on my way." in one.text for one in letters
        ), letters
