"""J1, the last step: a closed ticket asks its customer for a rating, the link
goes out, and it is answered once.

The ticket's own actions, and the request goes by itself: the relay's work is
done here by handing the waiting event to its handler. No page is driven; mail
is caught where it leaves. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.messaging.outbox import OutboxEvent
from dotmac_kernel.settings_resolver import SettingDomain, upsert_by_key
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_surveys import ratings, sending
from dotmac_surveys.contracts import (
    AnswerRating,
    RatingAlreadyAnswered,
    SaveRatingSettings,
)
from dotmac_ticketing.models import TenantTicket
from sqlalchemy import select

from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import FRONT, SUPPORT
from tests.scenarios.selling import new_customer


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J1")
def test_a_closed_ticket_is_rated_once(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    tokens: list[str] = []

    def mail(db, tenant_id, survey, k, address, token, until, **more):  # type: ignore[no-untyped-def]
        tokens.append(token)

    with cast.staff("survey writer", frozenset()) as ctx:
        scope = TenantScope(ctx.tenant_id)
        current = ratings.read_rating_settings(ctx.db, ctx.tenant_id)
        upsert_by_key(
            ctx.db,
            SettingDomain("surveys"),
            "rating_mail",
            "true",
            tenant_id=ctx.tenant_id,
        )
        ratings.save_rating_settings(
            ctx.db,
            scope=scope,
            command=SaveRatingSettings(
                enabled=True, subjects=("ticket",), expected_version=current.version
            ),
        )
    with cast.staff("front", FRONT) as ctx:
        opened = new_customer(
            ctx,
            "Walk",
            f"Rater {held.run[:8]}",
            email=f"rater-{held.run[:8]}@example.com",
        )
    with cast.staff("agent", SUPPORT) as ctx:
        ticket = make(
            ctx,
            held,
            f"{key}:ticket",
            "ticket",
            "ticket",
            given={"title": "No service", "customer": str(opened.account.id)},
        )
    for action, values in (("take", {}), ("resolve", {}), ("close", {})):
        with cast.staff("agent", SUPPORT) as ctx:
            carry_out(
                ctx,
                TenantTicket,
                action,
                UUID(ticket),
                key=f"{key}:{action}",
                values=values,
            )

    # the relay's work: closing left one request, and nobody presses anything
    with planted(sending, "_mail", mail):
        with cast.staff("relay", frozenset()) as ctx:
            waiting = [
                event
                for event in ctx.db.scalars(
                    select(OutboxEvent).where(
                        OutboxEvent.event_type == ratings.RATING_REQUESTED
                    )
                )
                if event.payload["subject_id"] == ticket
            ]
            assert len(waiting) == 1, "closing the ticket left nothing to ask"
            sending.rating_requested(waiting[0], ctx.db)
    assert len(tokens) == 1, "the customer was not sent one link"

    def answer(ctx) -> None:  # type: ignore[no-untyped-def]
        ratings.answer_rating(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=AnswerRating(rating=4, at=ctx.now, token=tokens[0]),
        )

    with cast.staff("public page", frozenset()) as ctx:
        answer(ctx)
    with cast.staff("public page", frozenset()) as ctx:
        # which refusal is the module's
        with pytest.raises(RatingAlreadyAnswered):
            answer(ctx)
