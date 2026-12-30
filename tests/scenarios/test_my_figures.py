"""Somebody in customer service solves a ticket and reads their own figure on
"My figures"; the lead they report to reads it on "My team". Somebody who
leads nobody has no team page.

Who reports to whom is written by HR. Only the sign-in and the drawing of the
page are stood in. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest
from dotmac_kernel.measures import measures
from dotmac_kernel.testing.kind_conformance import World
from dotmac_reporting.measure_lines import PAGES
from dotmac_staff_workspace import dashboards
from dotmac_ticketing.models import TenantTicket

from tests.scenarios.company import reporting_line
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.signed_in import signed_in

MINE, TEAM = PAGES[0], PAGES[1]
SOLVED = "ticketing.solved"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _card(cast: Cast, name: str, role: str, page: Any) -> dict[str, str] | None:
    """The card of solved tickets on the page as this person opens it; None
    where the page isn't theirs."""
    label = next(m.label for m in measures() if m.code == SOLVED)
    with (
        cast.acting(name, role) as ctx,
        signed_in(ctx, page.address) as (request, tenant, party),
    ):
        answer = dashboards.get(request, page, ctx.db, tenant, party)
        if getattr(answer, "status_code", 200) == 404:
            return None
        blocks = {block["key"]: block for block in answer.context["blocks"]}
        cards = blocks["figures"]["data"]["figures"]
        return next(card for card in cards if card["label"] == label)


@pytest.mark.journey("J66")
def test_a_persons_figure_and_their_leads_team_figure(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    reporting_line(
        cast, held, f"{key}:line", ("solver", "agent"), ("lead", "supervisor")
    )

    with cast.acting("solver", "agent") as ctx:
        make(
            ctx,
            held,
            f"{key}:ticket",
            "ticket",
            "ticket",
            given={"title": "No service", "description": "Line down"},
        )
    for step in ("take", "resolve"):
        with cast.acting("solver", "agent") as ctx:
            carry_out(
                ctx,
                TenantTicket,
                step,
                UUID(held.ids["ticket"]),
                key=f"{key}:{step}",
            )

    own = _card(cast, "solver", "agent", MINE)
    assert own is not None and own["cases"].endswith(": 1"), own
    team = _card(cast, "lead", "supervisor", TEAM)
    assert team is not None and team["cases"].endswith(": 1"), team
    # who leads nobody has no team page
    assert _card(cast, "solver", "agent", TEAM) is None
