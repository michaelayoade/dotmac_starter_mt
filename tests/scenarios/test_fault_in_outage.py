"""A customer's fault is tied to what the network saw: the fault reported before
the outage is declared is offered on the outage and linked by the network
operator; one reported while it is on carries it by itself. Solving the outage
closes no fault.

The relay hands the "ticket made" event to the link, as the running application
does. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_customers.models import CustomerAccount
from dotmac_kernel.doctype_resource import create_own
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_assurance import ticket_link
from dotmac_network_assurance.models import Incident
from dotmac_ticketing.models import TenantTicket, TicketLinkRow
from dotmac_ticketing.screens.notices import OUTAGE_LINK
from dotmac_ticketing.screens.tickets import TICKETS
from sqlalchemy import select

from tests.scenarios.equipment import assign, olt_with_ont
from tests.scenarios.journey import Held, carry_out, kind, make
from tests.scenarios.moments import switch_on
from tests.scenarios.people import Cast, sees
from tests.scenarios.relaying import relay
from tests.scenarios.roles import SUPPORT
from tests.scenarios.running import paying_customer

NOC = ("network operator", "network_operator")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J1")
def test_a_fault_is_tied_to_the_outage(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    service = paying_customer(cast, held, key)
    device = f"olt-{held.run[:8]}"
    serial = f"ONT{held.run[:8]}".upper()
    olt_with_ont(cast, held, device, serial)
    assign(cast, held, serial, service)
    with cast.staff("support lead", SUPPORT) as ctx:
        switch_on(ctx, portal_reports=True)
        account = UUID(held.ids["customer"])
        party = ctx.db.get(CustomerAccount, account).party_id

    def report(name: str, title: str) -> UUID:
        with cast.outside("customer", party) as ctx:
            made = create_own(
                ctx,
                kind("ticket"),
                {"title": title, "customer_text": "The line is down"},
                f"{key}:{name}",
            )
            held.ids[name] = str(made)
        with cast.outside("customer", party) as ctx:
            sees(ctx, "ticket", held.ids[name])
        return UUID(held.ids[name])

    def carries(ctx, ticket: UUID) -> list[UUID]:  # type: ignore[no-untyped-def]
        return list(
            ctx.db.scalars(
                select(TicketLinkRow.ref_id).where(
                    TicketLinkRow.tenant_id == ctx.tenant_id,
                    TicketLinkRow.ticket_id == ticket,
                    TicketLinkRow.kind == OUTAGE_LINK,
                )
            )
        )

    first = report("first", "No service since this morning")
    with cast.acting(*NOC) as ctx:
        make(
            ctx,
            held,
            f"{key}:outage",
            "outage",
            "incident",
            given={
                "summary": "Fibre down in the area",
                "severity": "critical",
                "affected": device,
            },
        )
    outage = UUID(held.ids["outage"])
    cast.run_job("network_assurance", "name_who_is_hit")
    with cast.acting(*NOC) as ctx:
        assert carries(ctx, first) == [], "linked before a person said so"
        number = ctx.db.get(TenantTicket, first).number
    with cast.acting(*NOC) as ctx:
        carry_out(
            ctx,
            Incident,
            "link_earlier",
            outage,
            key=f"{key}:link",
            values={"tickets": number},
        )
    with cast.acting(*NOC) as ctx:
        assert carries(ctx, first) == [outage], "the earlier fault is not tied"
    with (
        pytest.raises(ActionRefused, match=r"refused\.not_offered"),
        cast.acting(*NOC) as ctx,
    ):
        carry_out(
            ctx,
            Incident,
            "link_earlier",
            outage,
            key=f"{key}:again",
            values={"tickets": number},
        )

    second = report("second", "Still nothing")
    relay(cast, "ticketing.ticket.created", ticket_link.ticket_opened)
    with cast.acting(*NOC) as ctx:
        assert carries(ctx, second) == [outage], "the new fault is not tied"

    def told_of_outage() -> list[object]:
        with cast.outside("customer", party) as ctx:
            shown = TICKETS.outside_figures["customer"](
                ctx,
                select(CustomerAccount.id).where(CustomerAccount.id == account),
            )
            return [words for _, words in shown.figures]

    assert told_of_outage(), "the customer's portal says nothing of the outage"
    with cast.acting(*NOC) as ctx:
        carry_out(
            ctx,
            Incident,
            "solve",
            outage,
            key=f"{key}:solve",
            values={"what": "Fibre joined again"},
        )
    assert not told_of_outage(), "a solved outage still shows"
    with cast.acting("desk", "agent") as ctx:
        for ticket in (first, second):
            status = ctx.db.get(TenantTicket, ticket).status
            assert status != "closed", "solving the outage closed a fault"
