"""A complaint: taken by the desk, answered, resolved, and closed only with the
customer's own yes. A second one is not accepted, opens again, is resolved again
and accepted in the portal.

The link's mail is caught where it leaves. The public page of the link is drawn
by its own handlers (the try counter stood in); nothing goes over HTTP.
"""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_support_flows import confirmation_page
from dotmac_ticketing import confirmation
from dotmac_ticketing.contracts import TicketActor
from dotmac_ticketing.models import TenantTicket, TenantTicketComment
from dotmac_ticketing.screens import commands as screen_commands
from sqlalchemy import select
from starlette.datastructures import FormData
from starlette.requests import Request

from app.example.main import app
from tests.scenarios.journey import Held, carry_out, kind, make
from tests.scenarios.moments import history, switch_on
from tests.scenarios.people import Cast, sees
from tests.scenarios.portal_person import page_of, press
from tests.scenarios.roles import FRONT, SUPPORT
from tests.scenarios.selling import new_customer


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _draw(cast: Cast, handler, **form: str):  # type: ignore[no-untyped-def]
    """One press on the public page, by the page's own handler."""
    with (
        cast.staff("public page", frozenset()) as ctx,
        planted(confirmation_page, "_limited", lambda request, code: None),
    ):
        request = Request(
            {
                "type": "http",
                "method": "POST",
                "scheme": "https",
                "server": ("walk.invalid", 443),
                "path": "/",
                "root_path": "",
                "query_string": b"",
                "headers": [],
                "app": app,
                "router": app.router,
            }
        )
        return handler(
            request,
            form=FormData(form),
            db=ctx.db,
            tenant=SimpleNamespace(id=ctx.tenant_id),
        )


@pytest.mark.journey("J1")
def test_a_complaint_is_solved_with_the_customers_yes(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    links: list[str] = []

    def mail(db, tenant_id, ticket_id, token, expires) -> None:  # type: ignore[no-untyped-def]
        links.append(token)

    with cast.staff("support lead", SUPPORT) as ctx:
        switch_on(ctx, confirmation_enabled=True)
    with cast.staff("front", FRONT) as ctx:
        opened = new_customer(
            ctx,
            "Walk",
            f"Unhappy {held.run[:8]}",
            email=f"unhappy-{held.run[:8]}@example.com",
        )
        held.ids["customer"], party = str(opened.account.id), opened.account.party_id

    def step(ticket: str, action: str, values: dict[str, str] | None = None) -> None:
        with cast.staff("agent", SUPPORT) as ctx:
            carry_out(
                ctx,
                TenantTicket,
                action,
                UUID(held.ids[ticket]),
                key=f"{key}:{ticket}:{action}",
                values=values or {},
            )

    def raise_and_resolve(name: str) -> None:
        with cast.staff("agent", SUPPORT) as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "ticket",
                given={
                    "title": "No service since this morning",
                    "description": "The line is down",
                    "customer": held.ids["customer"],
                },
            )
        step(name, "take")
        step(name, "comment", {"body": "We are on it", "tell": ""})
        step(name, "resolve")
        with planted(screen_commands, "confirmation_mail", lambda: mail):
            step(name, "ask_confirmation")

    def answer(name: str, how, **more):  # type: ignore[no-untyped-def]
        """The customer opens their link and says yes or no."""
        with cast.staff("public page", frozenset()) as ctx:
            how(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                actor=TicketActor(kind="customer", party_id=party),
                holds=lambda _right: False,
                ticket_id=UUID(held.ids[name]),
                expected_version=None,
                via="link",
                proof=links[-1],
                **more,
            )

    # 1-3. raised, answered, resolved; not closed until they say so
    raise_and_resolve("first")
    with cast.staff("agent", SUPPORT) as ctx:
        assert ctx.db.get(TenantTicket, UUID(held.ids["first"])).status == "resolved"
    with cast.outside("customer", party) as ctx:
        sees(ctx, "ticket", held.ids["first"])
    assert len(links) == 1, "the customer was not sent one link"
    answer("first", confirmation.confirm)

    # a second one they do not accept, on the page the link opens
    raise_and_resolve("second")
    asked = _draw(cast, confirmation_page.opened, code=links[-1])
    assert asked.status_code == 200 and b"outcome" in asked.body, "no question drawn"
    told = _draw(
        cast,
        confirmation_page.send,
        code=links[-1],
        outcome="no",
        note="Still down",
    )
    assert told.status_code == 200, "the page did not take the no"
    again = _draw(cast, confirmation_page.opened, code=links[-1])
    assert again.status_code == 404, "a used link still asks"

    # a third one they answer on their own ticket's page in the portal
    raise_and_resolve("third")
    ticket = UUID(held.ids["third"])
    with cast.outside("customer", party) as ctx:
        code = kind("ticket").code
        assert f"/act/{code}/{ticket}/fix_confirmed" in page_of(ctx, code, ticket)
        said = press(ctx, code, ticket, "fix_confirmed")
        assert said.status_code == 303, bytes(said.body).decode()
    with cast.staff("agent", SUPPORT) as ctx:
        assert ctx.db.get(TenantTicket, ticket).status == "closed", "their yes"

    # at the end: the first is closed, the second is open again with a person
    with cast.staff("agent", SUPPORT) as ctx:
        first = ctx.db.get(TenantTicket, UUID(held.ids["first"]))
        second = ctx.db.get(TenantTicket, UUID(held.ids["second"]))
        assert first.status == "closed", "the yes did not close it"
        assert second.status == "open", "the no did not open it again"
        # the moments the measures are worked out from
        answered = ctx.db.scalars(
            select(TenantTicketComment.created_at).where(
                TenantTicketComment.ticket_id == first.id
            )
        ).all()
        assert answered and min(answered), "the first answer has no time"
        assert first.resolved_at and first.closed_at, "solved and closed not timed"
        again = [line.new_value for line in history(ctx, held.ids["second"])]
        assert again[-2:] == ["resolved", "open"], "opened again is not kept"
    # resolved again: this time they answer in their portal
    step("second", "resolve")
    with planted(screen_commands, "confirmation_mail", lambda: mail):
        step("second", "ask_confirmation")
    with cast.outside("customer", party) as ctx:
        carry_out(
            ctx,
            TenantTicket,
            "fix_confirmed",
            UUID(held.ids["second"]),
            key=f"{key}:second:yes",
        )
    with cast.staff("agent", SUPPORT) as ctx:
        second = ctx.db.get(TenantTicket, UUID(held.ids["second"]))
        assert second.status == "closed", "the portal's yes did not close it"
