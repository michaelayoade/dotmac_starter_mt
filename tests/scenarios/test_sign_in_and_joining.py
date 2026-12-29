"""Somebody is taken on and invited, chooses a password through the link, signs
in, forgets the password and resets it, ends their own sessions, and is closed
out when the employment ends; a job title proposes a role; a customer's portal
sign-in is switched on and off. Written new, not run.

The staff by the pages: HR's, the administrator's and the sign-in's own, with
each link read from its letter. The customer confirms their address themselves,
by the mailed link and code (portal_signin).
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from uuid import UUID

import pytest
from dotmac_customers.lists import LIST_SPEC as CUSTOMERS
from dotmac_kernel import portal_auth, sessions
from dotmac_kernel.list_action import run_action
from dotmac_kernel.models import Party
from dotmac_kernel.role_rights import STAFF_ROLE, role_slugs
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.web_surfaces import CUSTOMER
from dotmac_people.models import Employee
from sqlalchemy import select

from tests.scenarios import portal_signin
from tests.scenarios.browser import browsers, said
from tests.scenarios.hired_staff import (
    ADMINISTRATOR,
    HR_MANAGER,
    HR_OFFICER,
    address_of,
    employed,
    own_address,
)
from tests.scenarios.journey import Held, act, make
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast
from tests.scenarios.second_step import own_code
from tests.scenarios.selling import new_customer
from tests.scenarios.staff_browser import mailed_link
from tests.scenarios.test_sign_in_pages import (
    FIRST,
    LOGIN,
    PROFILE,
    SECOND,
    _chooses,
    _signs_in,
)

#: A role of the pack a job title proposes, and the agent who keeps customers.
PROPOSED = "stores"
AGENT = ("desk agent", "agent")

__all__ = ["own_address"]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E79", "J68", "J70")
def test_a_person_is_invited_signs_in_resets_and_is_closed_out(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.acting(*HR_OFFICER) as ctx:
        started = ctx.now.date() - timedelta(days=30)
        last_day = ctx.now.date() - timedelta(days=1)
    # HR takes them on; the account on joining is the administrator's invitation
    joiner = employed(cast, held, key, "employee", joined_on=started.isoformat())
    address = address_of(held, "employee")
    with cast.acting(*HR_OFFICER) as ctx:
        assert STAFF_ROLE in role_slugs(ctx.db, ctx.tenant_id, joiner)

    with mail_server(cast, database) as mail, browsers(cast) as another:
        link = mailed_link(mail, address)
        mine = another()
        _chooses(mine, link, FIRST)
        again = another()
        twice = again.send(
            again.open(f"{LOGIN}?choose=1"),
            LOGIN,
            link=link,
            password=SECOND,
            confirm=SECOND,
        )
        assert twice.status_code != 303, "used twice"
        assert _signs_in(mine, address, FIRST).status_code == 303  # type: ignore[attr-defined]

        other = another()
        forgot = other.open(f"{LOGIN}?forgot=1")
        other.send(forgot, LOGIN, forgot="1", username=address)
        _chooses(other, mailed_link(mail, address), SECOND)
        old = _signs_in(another(), address, FIRST)
        assert said(old, "Invalid e-mail or password"), "the old password opens"
        assert _signs_in(other, address, SECOND).status_code == 303  # type: ignore[attr-defined]

        # their own sessions, from the profile
        other.send(other.open(PROFILE), f"{PROFILE}/sessions/end")
        assert other.client.get(PROFILE).status_code != 200
        with tenant_session(cast.engine, cast.organisation) as db:
            assert not sessions.own_sessions(
                db, tenant_id=cast.organisation, party_id=joiner
            )

        with cast.acting(*HR_MANAGER) as ctx:
            ending = {
                "last_day": last_day.isoformat(),
                "how": "resigned",
                "why": "Moving away",
            }
            act(
                ctx,
                held,
                f"{key}:end",
                "employee",
                "employee",
                "end_employment",
                values=ending,
            )
        cast.run_job("people", "people_leavers")
        gone = _signs_in(another(), address, SECOND)
        assert said(gone, "Invalid e-mail or password"), "a leaver still signs in"


@pytest.mark.journey("J68")
def test_the_job_title_proposes_the_role_given_on_confirming(
    cast: Cast, own_address: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    address = address_of(held, "walker")
    with cast.acting(*HR_MANAGER) as ctx:
        make(
            ctx,
            held,
            f"{key}:title",
            "title",
            "job_title",
            given={"code": f"walk-{held.run[:8]}", "name": "Walker"},
        )
        make(
            ctx,
            held,
            f"{key}:proposal",
            "proposal",
            "job_role",
            given={"designation_id": held.ids["title"], "role_code": PROPOSED},
        )
    with cast.acting(*HR_OFFICER) as ctx:
        make(
            ctx,
            held,
            f"{key}:employee",
            "employee",
            "employee",
            given={
                "first_name": "Made-up",
                "last_name": f"Walker {held.run[:8]}",
                "work_email": address,
                "joined_on": ctx.now.date().isoformat(),
                "as_title": held.ids["title"],
            },
        )
        joiner: UUID = ctx.db.scalars(
            select(Employee.party_id).where(Employee.id == UUID(held.ids["employee"]))
        ).one()
        assert PROPOSED not in role_slugs(ctx.db, ctx.tenant_id, joiner), (
            "given unasked"
        )
    code = own_code(cast, ADMINISTRATOR)
    with cast.acting(*ADMINISTRATOR) as ctx:
        act(
            ctx,
            held,
            f"{key}:set-up",
            "employee",
            "employee",
            "set_up_account",
            values={"account_address": address},
            own_code=code,
        )
    with cast.acting(*HR_OFFICER) as ctx:
        assert ctx.db.get(Party, joiner).email == address
        assert {PROPOSED, STAFF_ROLE} <= set(role_slugs(ctx.db, ctx.tenant_id, joiner))


@pytest.mark.journey("E79", "J70")
def test_a_customers_portal_sign_in_is_switched_on_and_off(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    held = Held()
    address = f"portal-{held.run[:8]}@example.com"
    with cast.acting(*AGENT) as ctx:
        account = new_customer(
            ctx, "Walk", f"Portal {held.run[:8]}", email=address
        ).account
        account_id = account.id
        who = {
            "tenant_id": ctx.tenant_id,
            "audience": CUSTOMER,
            "party_id": account.party_id,
        }
    with mail_server(cast, database) as mail, browsers(cast) as another:
        theirs = another()
        portal_signin.invited_and_signed_in(
            cast, held, theirs, mail, AGENT, account_id, address
        )
        with cast.acting(*AGENT) as ctx:
            assert portal_auth.access_of_party(ctx.db, **who) is not None
            version = CUSTOMERS.version
            assert version is not None and version.read is not None
            run_action(
                ctx,
                CUSTOMERS,
                "withdraw_sign_in",
                str(account_id),
                {},
                version.read(ctx, str(account_id)),
                key=f"walk:{held.run}:off",
            )
        with cast.acting(*AGENT) as ctx:
            assert portal_auth.access_of_party(ctx.db, **who) is None
        later = another()
        refused = later.send(
            later.open(portal_signin.LOGIN),
            portal_signin.LOGIN,
            username=address,
            password=portal_signin._PASSWORD,
        )
        assert refused.status_code != 303, "a withdrawn sign-in still opens"
