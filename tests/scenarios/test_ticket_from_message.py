"""A message to a rating: somebody writes, a ticket is made of it while nobody is
known, the sender is linked and the ticket is theirs, they see it in the portal,
and the closed ticket's rating goes by itself (D-590).

The relay's work is done here by handing the waiting event to its handler. No
page is driven; mail is caught where it leaves. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_inbox.screens.receive import receive
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.messaging.outbox import OutboxEvent
from dotmac_kernel.settings_resolver import SettingDomain, upsert_by_key
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_surveys import ratings, sending
from dotmac_surveys.contracts import AnswerRating, SaveRatingSettings
from dotmac_ticketing.models import TenantTicket, TicketLinkRow
from sqlalchemy import select

from tests.scenarios.journey import Held, act, carry_out
from tests.scenarios.people import Cast, sees
from tests.scenarios.selling import new_customer


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J1")
def test_from_a_message_to_a_rating(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    address = f"writer-{held.run[:8]}@example.com"
    tokens: list[str] = []

    def mail(db, tenant_id, survey, k, address, token, until, **more):  # type: ignore[no-untyped-def]
        tokens.append(token)

    with cast.staff("survey writer", frozenset()) as ctx:
        upsert_by_key(
            ctx.db,
            SettingDomain("surveys"),
            "rating_mail",
            "true",
            tenant_id=ctx.tenant_id,
        )
        current = ratings.read_rating_settings(ctx.db, ctx.tenant_id)
        ratings.save_rating_settings(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=SaveRatingSettings(
                enabled=True, subjects=("ticket",), expected_version=current.version
            ),
        )

    # somebody nobody knows writes, and a ticket is made of it
    with cast.staff("provider", frozenset()) as ctx:
        chat = receive(
            ctx.db,
            tenant_id=ctx.tenant_id,
            channel="email",
            account_scope="walk",
            contact=address,
            body="My line is down",
            event_ref=held.run,
            occurred_at=ctx.now,
        )
        assert chat.customer_id is None
        held.ids["conversation"] = str(chat.id)
    with cast.acting("agent", "agent") as ctx:
        act(
            ctx,
            held,
            f"{key}:ticket",
            "conversation",
            "conversation",
            "make_ticket",
            values={"title": "No service"},
        )
        ticket = ctx.db.scalars(
            select(TenantTicket)
            .join(TicketLinkRow, TicketLinkRow.ticket_id == TenantTicket.id)
            .where(TicketLinkRow.ref_id == UUID(held.ids["conversation"]))
        ).one()
        assert ticket.customer_id is None and ticket.contact_email == address
        held.ids["ticket"] = str(ticket.id)

    # the sender is found to be a customer: the ticket follows
    with cast.acting("agent", "agent") as ctx:
        opened = new_customer(ctx, "Walk", f"Writer {held.run[:8]}", email=address)
        held.ids["customer"] = str(opened.account.id)
        party = opened.account.party_id
    with cast.acting("agent", "agent") as ctx:
        act(
            ctx,
            held,
            f"{key}:link",
            "conversation",
            "conversation",
            "link_customer",
            values={"customer": held.ids["customer"], "why": "They signed it"},
        )
    with cast.acting("agent", "agent") as ctx:
        ticket = ctx.db.get(TenantTicket, UUID(held.ids["ticket"]))
        account = UUID(held.ids["customer"])
        assert ticket.customer_id == account, "the ticket did not follow"
        assert ticket.requested_by_id == account
    with cast.outside("customer", party, address) as ctx:
        sees(ctx, "ticket", held.ids["ticket"])

    for action in ("take", "resolve", "close"):
        with cast.acting("agent", "agent") as ctx:
            carry_out(
                ctx,
                TenantTicket,
                action,
                UUID(held.ids["ticket"]),
                key=f"{key}:{action}",
            )

    with planted(sending, "_mail", mail):
        with cast.staff("relay", frozenset()) as ctx:
            waiting = [
                event
                for event in ctx.db.scalars(
                    select(OutboxEvent).where(
                        OutboxEvent.event_type == ratings.RATING_REQUESTED
                    )
                )
                if event.payload["subject_id"] == held.ids["ticket"]
            ]
            assert len(waiting) == 1, "closing the ticket left nothing to ask"
            sending.rating_requested(waiting[0], ctx.db)
    assert len(tokens) == 1, "the rating went nowhere"
    with cast.staff("public page", frozenset()) as ctx:
        ratings.answer_rating(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=AnswerRating(rating=5, at=ctx.now, token=tokens[0]),
        )
