"""A customer's fault stays unanswered: the agent is told, then the leader of the
team; the agent says they have it, answers and solves it, and the warnings stop.
The customer writes again and the agent is warned anew.

The passing of time is stood in: the deadline job and the telling job are told a
later moment, the telling a minute after.

Stops at the agent opening the link of the message until D-1762 is repaired: a
notice links to a record's page only for a kind with a map. Written new, not run.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterator
from datetime import datetime, timedelta
from uuid import UUID, uuid4

import dotmac_operational_escalations.telling as telling
import dotmac_support_flows.standard as standard
import pytest
from dotmac_kernel.branding import reset_brand_cache
from dotmac_kernel.doctype_resource import create_own
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_operational_escalations.contracts import EscalationStatus
from dotmac_operational_escalations.models import EscalationInstance
from dotmac_response_obligations import ObligationKind, clock_select
from dotmac_support_flows.ticket_flow import FlowConfig
from dotmac_template_studio import mine
from dotmac_ticketing.models import TenantTicket, TicketCategory
from dotmac_ticketing.screens.notices import customer_commented
from dotmac_workforce.models import WorkforceTeam
from sqlalchemy import select

from tests.scenarios import portal_person
from tests.scenarios.browser import browsers
from tests.scenarios.journey import Held, carry_out, kind, make
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast
from tests.scenarios.portal_open import opens_the_customer_portal
from tests.scenarios.relaying import relay
from tests.scenarios.selling import new_customer
from tests.scenarios.staff_browser import signs_in
from tests.scenarios.teams import PLANNER

PAGE = "/admin/escalations"
_LATE = "operational_escalations.late"
AGENT = ("agent screen", "agent")
LEADER = ("team leader", "team_lead")
OTHER = ("desk", "agent")
SUPERVISOR = ("supervisor", "supervisor")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.fixture
def own_address(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("BRAND_APP_URL", "https://walk.example.org")
    reset_brand_cache()
    yield
    reset_brand_cache()


def _ahead(by: timedelta) -> type[datetime]:
    class _Later(datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[no-untyped-def]
            return datetime.now(tz) + by

    return _Later


def _jobs(cast: Cast, by: timedelta) -> None:
    """The deadline job ``by`` from now, then the telling a minute after."""
    with planted(standard, "datetime", _ahead(by)):
        cast.run_job("support_flows", "due")
    with planted(telling, "datetime", _ahead(by + timedelta(minutes=1))):
        cast.run_job("operational_escalations", "tell_escalations")


@pytest.mark.journey("J1", "J59")
def test_a_late_ticket_is_told_taken_and_answered(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    opens_the_customer_portal(cast)

    # 1. the category and its hours
    with cast.acting(*SUPERVISOR) as ctx:
        make(
            ctx,
            held,
            f"{key}:category",
            "category",
            "ticket_category",
            given={"code": f"fault-{held.run[:8]}", "name": "Made-up line fault"},
        )
        carry_out(
            ctx,
            TicketCategory,
            "set_hours",
            UUID(held.ids["category"]),
            key=f"{key}:hours",
            values={
                "from_day": ctx.now.date().isoformat(),
                "priority": "",
                "response_hours": "4",
                "resolution_hours": "24",
            },
        )

    with browsers(cast) as another, mail_server(cast, database):
        office, desk = another(), another()
        signs_in(cast, held, office, "administrator screen", "admin")
        signs_in(cast, held, desk, *AGENT)
        agent = cast.hired(*AGENT)
        leader = cast.hired(*LEADER)

        # 2. the team, its leader and the agent in it
        with cast.acting(*PLANNER) as ctx:
            make(
                ctx,
                held,
                f"{key}:team",
                "team",
                "workforce_team",
                given={
                    "code": f"T{held.run[:6]}",
                    "name": "Made-up support team",
                    "auto_assign": "false",
                    "active": "true",
                },
            )
        with cast.acting(*PLANNER) as ctx:
            carry_out(
                ctx,
                WorkforceTeam,
                "set_lead",
                UUID(held.ids["team"]),
                key=f"{key}:lead",
                values={"new_lead": str(leader)},
            )
        with cast.acting(*PLANNER) as ctx:
            make(
                ctx,
                held,
                f"{key}:member",
                "member",
                "workforce_member",
                given={"team_id": held.ids["team"], "person": str(agent)},
            )

        # 3. the customer reports the fault in their portal
        with cast.acting(*OTHER) as ctx:
            opened = new_customer(
                ctx,
                "Walk",
                f"Late {held.run[:8]}",
                email=f"late-{held.run[:8]}@example.com",
            )
            party = opened.account.party_id

        def reports(name: str) -> str:
            with cast.outside("customer", party) as ctx:
                held.ids[name] = str(
                    create_own(
                        ctx,
                        kind("ticket"),
                        {
                            "title": "No service",
                            "customer_text": "The line is down",
                            "category_id": held.ids["category"],
                        },
                        f"{key}:{name}",
                    )
                )
            with cast.acting(*SUPERVISOR) as ctx:
                row = ctx.db.get(TenantTicket, UUID(held.ids[name]))
                assert row.status == "new" and row.customer_id is not None
                return row.number

        def ticket(who, name: str, action: str, **values: str) -> None:  # type: ignore[no-untyped-def]
            with cast.acting(*who) as ctx:
                carry_out(
                    ctx,
                    TenantTicket,
                    action,
                    UUID(held.ids[name]),
                    key=f"{key}:{name}:{action}",
                    values=values,
                )

        def told(who: tuple[str, str]) -> list[str]:
            """The number of the ticket of each late message they have."""
            person = cast.hired(*who)
            with cast.acting(*who) as ctx:
                found = [
                    f"{message.subject or ''} {message.body or ''}"
                    for message in mine.messages_of(ctx.db, ctx.tenant_id, person)
                    if message.notice_code == _LATE
                ]
            return [
                number
                for text in found
                for number in (first, second)
                if number and number in text
            ]

        def clock(name: str):  # type: ignore[no-untyped-def]
            clocks = clock_select(
                FlowConfig().subject_type, kind=ObligationKind.FIRST_RESPONSE
            ).subquery()
            with cast.acting(*SUPERVISOR) as ctx:
                return ctx.db.execute(
                    clocks.select().where(
                        clocks.c.tenant_id == ctx.tenant_id,
                        clocks.c.subject_reference == held.ids[name],
                    )
                ).one()

        def cases(name: str) -> list[EscalationStatus]:
            with cast.acting(*SUPERVISOR) as ctx:
                return [
                    row.status
                    for row in ctx.db.scalars(
                        select(EscalationInstance)
                        .where(
                            EscalationInstance.tenant_id == ctx.tenant_id,
                            EscalationInstance.subject_reference == held.ids[name],
                        )
                        .execution_options(populate_existing=True)
                    )
                ]

        second = ""
        first = reports("first")

        # 4. the supervisor gives it to the team and the agent
        ticket(SUPERVISOR, "first", "to_team", team=held.ids["team"])
        ticket(SUPERVISOR, "first", "assign", person=str(agent))

        # 5. late, and nobody hears of it: there is no rule yet
        _jobs(cast, timedelta(days=3))
        assert clock("first").breached_at is not None, "not marked late"
        assert told(AGENT) == [] and told(LEADER) == []

        # 6. the rule, on its own page: the one holding it, then the leader
        rule = f"{PAGE}/ticket.ticket.late"

        def saves(*hours: str) -> None:
            empty = [""] * len(hours)
            saved = office.send(
                office.open(PAGE),
                rule,
                after=list(hours),
                roles=empty,
                people=empty,
                repeat="72",
                clock="always",
                on="true",
            )
            assert saved.status_code == 303, "the policy was not saved"
            assert "refused=" not in saved.headers["location"]

        # the page draws one empty level more than are held
        saves("0")
        saves("0", "24")
        shown = office.open(PAGE).text
        assert 'value="24"' in shown and 'value="72"' in shown

        # 7 and 8. a second ticket, late with the rule on: the agent, once
        second = reports("second")
        ticket(SUPERVISOR, "second", "to_team", team=held.ids["team"])
        ticket(SUPERVISOR, "second", "assign", person=str(agent))
        for _ in range(2):
            _jobs(cast, timedelta(days=3))
        assert told(AGENT) == [second], "not once, or of the old ticket too"
        assert told(LEADER) == [] and told(OTHER) == []

        # 9. a day later, still unanswered: the leader
        _jobs(cast, timedelta(days=4, hours=2))
        assert told(LEADER) == [second]
        assert told(AGENT) == [second] and told(OTHER) == []

        # 10. the agent opens the link of the message and says they have it
        with cast.acting(*AGENT) as ctx:
            (message,) = (
                one
                for one in mine.messages_of(ctx.db, ctx.tenant_id, agent)
                if one.notice_code == _LATE
            )
            link = re.search(
                rf"/admin/records/ticket/{held.ids['second']}", message.body or ""
            )
        assert link, f"no link to the ticket: {message.body}"
        page = desk.open(link.group(0))
        # the record's page draws a link to the confirmation, whose form is sent
        have_it = (
            r"/admin/lists/ticketing\.ticket/actions/have_it/"
            + held.ids["second"]
            + r'[^"]*'
        )
        offered = re.search(rf'href="({have_it})"', page.text)
        assert offered, "the page does not offer I have it"
        confirm = desk.open(html.unescape(offered.group(1)))
        target = re.search(rf'action="({have_it})"', confirm.text)
        assert target, "the confirmation has no form"
        pressed = desk.send(confirm, html.unescape(target.group(1)))
        assert pressed.status_code == 303, "not taken"
        assert cases("second") == [EscalationStatus.ACKNOWLEDGED]

        # 11. nobody is told of what somebody has
        _jobs(cast, timedelta(days=6))
        assert told(AGENT) == [second] and told(LEADER) == [second]

        # 12. the agent answers, and the customer reads it
        ticket(AGENT, "second", "comment", body="We are on it", tell="")
        with cast.outside("customer", party) as ctx:
            theirs = portal_person.page_of(ctx, "ticket", UUID(held.ids["second"]))
            assert "We are on it" in theirs
            assert "has waited" not in theirs, "the customer sees the warning"
            assert not [
                one
                for one in mine.messages_of(ctx.db, ctx.tenant_id, party, customer=True)
                if one.notice_code == _LATE
            ]
        answered = clock("second")
        assert answered.settled_at is not None, "the first answer is not counted"
        assert answered.breached_at is not None, "answered late and not said so"

        # 13. solved: the case ends
        ticket(AGENT, "second", "resolve")
        assert cases("second") == [EscalationStatus.CANCELLED]

        # 14. nothing more
        _jobs(cast, timedelta(days=8))
        assert told(AGENT) == [second] and told(LEADER) == [second]

        # 15. the customer writes again: open, late, and the agent is told anew
        with cast.outside("customer", party) as ctx:
            with portal_person.asker_of(ctx) as asker:
                said = portal_person._road(ctx, "reply").endpoint(
                    code=kind("ticket").code,
                    record_id=UUID(held.ids["second"]),
                    sent=({"text": "It is down again", "token": uuid4().hex}, []),
                    who=asker,
                )
            assert said.status_code == 303, bytes(said.body).decode()
        # reopening is the work of the comment's event
        relay(cast, "ticketing.comment.added", customer_commented)
        with cast.acting(*SUPERVISOR) as ctx:
            row = ctx.db.get(TenantTicket, UUID(held.ids["second"]))
            assert row.status != "resolved", "the ticket did not open"
        _jobs(cast, timedelta(days=10))
        assert told(AGENT) == [second, second], "not warned anew"
        assert told(OTHER) == []
