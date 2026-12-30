"""Who changed what: a ticket is taken and resolved, and its history says who did
each, when.

A hired support agent works the ticket; their lead is a hired supervisor. Both
read who changed it on its own page (D-1468), a planner who reads the ticket
does not. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from uuid import UUID

import pytest
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.history_rights import TRAIL_RIGHT, record_trail
from dotmac_kernel.models import Party
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_staff_workspace import record_routes
from dotmac_ticketing.lifecycle import Status
from dotmac_ticketing.models import TenantTicket

from tests.scenarios.journey import Held, carry_out, kind, make
from tests.scenarios.moments import history
from tests.scenarios.people import Cast
from tests.scenarios.signed_in import not_drawn, signed_in


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J81")
@pytest.mark.journey("E80", part=True)
def test_who_changed_it(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.acting("agent", "agent") as ctx:
        me = ctx.actor_id
        make(
            ctx,
            held,
            f"{key}:ticket",
            "ticket",
            "ticket",
            given={"title": "Made-up fault", "customer": ""},
        )
    for action in ("take", "resolve"):
        with cast.acting("agent", "agent") as ctx:
            carry_out(
                ctx,
                TenantTicket,
                action,
                UUID(held.ids["ticket"]),
                key=f"{key}:{action}",
            )
    with cast.acting("lead", "supervisor") as ctx:
        last = history(ctx, held.ids["ticket"])[-1]
        assert last.new_value == Status.RESOLVED.value
        assert str(last.actor_id) == me, "it does not say who"
        assert last.effective_at, "it does not say when"
    # on the ticket's own page, for who may read history
    # the pack's lead and agent read it, and neither has the History page
    for name, role in (("their lead", "supervisor"), ("a colleague", "agent")):
        with cast.acting(name, role) as ctx:
            assert ctx.can(TRAIL_RIGHT) and not ctx.can("audit_history.read")
            signed = replace(ctx, actor=ctx.db.get(Party, UUID(ctx.actor_id)))
            lines = record_trail(
                kind("ticket").code, signed, held.ids["ticket"], limit=20, offset=0
            )
            assert lines and all(line.who for line in lines), "nobody is named"
            # staff's page only, also for who is a customer too
            as_customer = replace(signed, audience="customer")
            assert not record_trail(
                kind("ticket").code,
                as_customer,
                held.ids["ticket"],
                limit=20,
                offset=0,
            )
    with cast.acting("plain colleague", "staff") as ctx:
        assert not ctx.can(TRAIL_RIGHT)

    def sections_of(name: str, role: str) -> set[str]:
        """The ticket's own page as its handler draws it; only the template is
        not drawn."""
        address = f"/admin/records/ticket/{held.ids['ticket']}"
        with (
            cast.acting(name, role) as ctx,
            signed_in(ctx, address) as (request, tenant, party),
            planted(record_routes, "render_page", not_drawn),
        ):
            shown = record_routes.record_page_handler(
                request,
                kind("ticket").code,
                held.ids["ticket"],
                ctx.db,
                tenant,
                party,
            )
            return {one["key"] for one in shown.context["sections"]}

    assert "trail" in sections_of("lead", "supervisor")
    assert "trail" in sections_of("agent", "agent")
    assert "trail" not in sections_of("a planner", "planner"), "history without right"
    # a record of another kind with the same id keeps its lines to itself
    other = kind("network_site").model
    # who may see both kinds: the administrator, who holds every right
    with cast.acting("first administrator", "staff") as ctx:
        write_audit_event(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor_type="system",
            action="record.changed",
            entity_type=other.__table__.fullname,
            entity_id=held.ids["ticket"],
        )
        ctx.db.flush()
        signed = replace(ctx, actor=ctx.db.get(Party, UUID(ctx.actor_id)))
        after = record_trail(
            kind("ticket").code, signed, held.ids["ticket"], limit=20, offset=0
        )
    assert [line.id for line in after] == [line.id for line in lines]
