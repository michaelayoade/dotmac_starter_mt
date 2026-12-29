"""P8: a survey is written and published, a person is asked and answers once by
their link, a closed ticket sends it by itself, and the results say how many
were asked and what the average is.

The page's own actions and the relay's own handler. No page is driven; mail is
caught where it leaves. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_surveys import sending, service
from dotmac_surveys.contracts import Answer, InvitationUnavailable, ResponseSubmission
from dotmac_surveys.models import Survey
from dotmac_surveys.screens import writing

from tests.scenarios.journey import Held, Missing, carry_out, gap, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import FRONT, SUPPORT
from tests.scenarios.selling import new_customer

WRITER = frozenset(
    {
        "surveys.read",
        "surveys.work",
        "party.party.read",
        "customers.read",
    }
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("P8", part=True)
def test_a_survey_is_answered_once(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    tokens: list[str] = []

    def mail(db, tenant_id, survey, k, address, token, until, **more):  # type: ignore[no-untyped-def]
        tokens.append(token)

    customers: list[str] = []
    for name in ("Asked", "Ticket"):
        with cast.staff("front", FRONT) as ctx:
            opened = new_customer(
                ctx,
                "Walk",
                f"{name} {held.run[:8]}",
                email=f"{name.lower()}-{held.run[:8]}@example.com",
            )
            customers.append(str(opened.account.id))
            if name == "Asked":
                person = str(opened.account.party_id)

    # written, given a question, published
    with cast.staff("survey writer", WRITER) as ctx:
        make(
            ctx,
            held,
            f"{key}:survey",
            "survey",
            "survey",
            given={
                "name": f"Walk survey {held.run[:8]}",
                "send_when": "ticket_closed",
                "expires_at": "",
            },
        )
        survey = held.ids["survey"]
        carry_out(
            ctx,
            Survey,
            "add_question",
            UUID(survey),
            key=f"{key}:question",
            values={"label": "How was it?", "type": "rating", "required": "on"},
        )
        carry_out(ctx, Survey, "activate", UUID(survey), key=f"{key}:activate")

    # one person is asked and answers once
    with planted(sending, "_mail", mail):
        with cast.staff("survey writer", WRITER) as ctx:
            carry_out(
                ctx,
                Survey,
                "invite",
                UUID(survey),
                key=f"{key}:invite",
                values={"person": person},
            )
    assert len(tokens) == 1, "the person was not sent one link"

    def answer(ctx) -> None:  # type: ignore[no-untyped-def]
        service.submit_invited_response(
            ctx.db,
            tenant_id=ctx.tenant_id,
            token=tokens[0],
            submission=ResponseSubmission((Answer("q1", "4"),), ctx.now),
        )

    with cast.staff("public page", frozenset()) as ctx:
        answer(ctx)
    with cast.staff("public page", frozenset()) as ctx:
        # which refusal is the module's
        with pytest.raises(InvitationUnavailable):
            answer(ctx)

    # a closed ticket of another customer sends it by itself
    with cast.staff("agent", SUPPORT) as ctx:
        ticket = make(
            ctx,
            held,
            f"{key}:ticket",
            "ticket",
            "ticket",
            given={"title": "Walk fault", "customer": customers[1]},
        )
    with planted(sending, "_mail", mail):
        with cast.staff("relay", frozenset()) as ctx:
            sending.ticket_moved(
                SimpleNamespace(
                    tenant_id=ctx.tenant_id,
                    payload={"to": "closed", "ticket_id": ticket},
                ),
                ctx.db,
            )
    assert len(tokens) == 2, "closing the ticket sent nothing"

    with cast.staff("survey writer", WRITER) as ctx:
        said = [
            entry.text
            for entry in writing.result_entries(ctx, survey, limit=20, offset=0)
        ]
    assert said[0] == "Asked 2, answered 1 of them; 1 answers in all"
    assert any("average 4.0" in text for text in said)
    raise Missing(
        "a survey, not fully played:\n"
        + "\n".join(
            (
                gap("surveys", "a group is not asked and an open link not answered"),
                gap("surveys", "no page is driven: write, answer, results"),
            )
        )
    )
