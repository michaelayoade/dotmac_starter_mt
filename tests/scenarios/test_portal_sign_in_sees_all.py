"""The administrator invites somebody who is only a customer: the address is
asked first, and they are in only after their own yes (D-1579). The mail server
is the only stand-in. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_kernel import portal_auth
from dotmac_kernel.list_action import run_action
from dotmac_kernel.record_actions import taking
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.web_surfaces import CUSTOMER
from dotmac_staff_workspace.access.access_lists import PORTAL_LIST

from tests.scenarios import portal_signin
from tests.scenarios.browser import browsers
from tests.scenarios.hired_staff import ADMINISTRATOR, own_address
from tests.scenarios.journey import Held
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast
from tests.scenarios.portal_link import CHOOSE, chooses, confirms, letter
from tests.scenarios.portal_open import opens_the_customer_portal
from tests.scenarios.second_step import own_code
from tests.scenarios.selling import new_customer

_AGENT = ("desk agent", "agent")

__all__ = ["own_address"]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def test_the_administrator_invites_somebody_who_is_only_a_customer(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    held = Held()
    address = f"only-customer-{held.run[:8]}@example.com"
    with cast.acting(*_AGENT) as ctx:
        party = new_customer(
            ctx, "Walk", f"Only {held.run[:8]}", email=address
        ).account.party_id
        who = {"tenant_id": ctx.tenant_id, "audience": CUSTOMER, "party_id": party}
    code = own_code(cast, ADMINISTRATOR)
    opens_the_customer_portal(cast)
    with mail_server(cast, database) as mail, browsers(cast) as another:
        with cast.acting(*ADMINISTRATOR) as ctx, taking() as shown:
            run_action(
                ctx,
                PORTAL_LIST,
                "invite",
                "",
                {"email": address, "audience": CUSTOMER},
                None,
                key=f"walk:{held.run}:invite",
                own_code=code,
            )
        (reference,) = shown
        with cast.staff("setup", frozenset()) as ctx:
            assert portal_auth.access_of_party(ctx.db, **who) is None, "before a yes"
        confirms(another(), mail, address, reference.value)
        link = letter(mail, address, CHOOSE)
        login = portal_signin.LOGIN
        assert chooses(another(), link, "A-made-up-passphrase-9", login=login) == 303
    with cast.staff("setup", frozenset()) as ctx:
        assert portal_auth.access_of_party(ctx.db, **who) is not None
