"""A contractor who may be planned a visit, made the way it is made on the pages:
the payables clerk enters the person as a supplier, purchasing makes and starts
the contract, the administrator invites them on Portal sign-ins, and they say
yes, choose a password and set up the second step. A walk that calls this asks
for the ``database`` and ``app_address`` fixtures. Written new, not run.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID

from dotmac_kernel import portal_auth
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import PORTAL_OPEN
from dotmac_kernel.record_actions import taking
from dotmac_kernel.testing.commands import tenant_session
from dotmac_staff_workspace.access.access_lists import PORTAL_LIST
from dotmac_work_orders.settings import CONTRACTORS_SEE

from tests.scenarios.browser import Browser, browsers
from tests.scenarios.hired_staff import ADMINISTRATOR
from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast
from tests.scenarios.portal_link import (
    CHOOSE,
    INSTALLER_LOGIN,
    PASSWORD,
    chooses,
    confirms,
    letter,
    second_step,
)
from tests.scenarios.portal_open import switches
from tests.scenarios.second_step import own_code


def lets_in(cast: Cast, person: UUID) -> bool:
    with tenant_session(cast.engine, cast.organisation) as db:
        return (
            portal_auth.access_of_party(
                db,
                tenant_id=cast.organisation,
                audience="installer",
                party_id=person,
            )
            is not None
        )


def contractor_signed_in(
    cast: Cast,
    database: dict[str, str],
    held: Held,
    key: str,
    *,
    browser: Browser | None = None,
) -> UUID:
    """The person's id. ``held`` keeps the supplier and the contract.
    ``browser``: the one left signed in as them."""
    address = f"alone-{held.run[:8]}@example.test"
    cast.switch_on(CONTRACTORS_SEE)
    switches(cast, PORTAL_OPEN["installer"], True)
    # a person who works alone is made a supplier where suppliers are made
    with cast.acting("payables", "payables_clerk") as ctx:
        make(
            ctx,
            held,
            f"{key}:alone",
            "alone",
            "supplier",
            given={
                "made_as": "person",
                "name": "Ifeoma",
                "last_name": held.run,
                "email": address,
                "payment_days": "30",
            },
        )
        contractor = ctx.db.get(
            kind("supplier").model, UUID(held.ids["alone"])
        ).supplier
    with cast.acting("buyer", "purchasing") as ctx:
        today_ = ctx.now.date()
        make(
            ctx,
            held,
            f"{key}:contract",
            "contract",
            "supplier_contract",
            given={
                "supplier": str(contractor),
                "title": "Made-up contract",
                "starts_on": today_.isoformat(),
                "ends_on": (today_ + timedelta(days=30)).isoformat(),
            },
        )
    with cast.acting("buyer", "purchasing") as ctx:
        act(
            ctx,
            held,
            f"{key}:activate",
            "contract",
            "supplier_contract",
            "activate",
        )
    # invited on Portal sign-ins: asked first, in only after their own yes
    code = own_code(cast, ADMINISTRATOR)
    with browsers(cast) as another, mail_server(cast, database) as mail:
        with cast.acting(*ADMINISTRATOR) as ctx, taking() as shown:
            run_action(
                ctx,
                PORTAL_LIST,
                "invite",
                "",
                {"email": address, "audience": "installer"},
                None,
                key=f"{key}:invite",
                own_code=code,
            )
        (reference,) = shown
        assert not lets_in(cast, contractor), "let in before their yes"
        confirms(another(), mail, address, reference.value)
        link = letter(mail, address, CHOOSE)
        assert chooses(another(), link, PASSWORD, login=INSTALLER_LOGIN) == 303
        second_step(browser or another(), mail, address)
    assert lets_in(cast, contractor), "the invited person is not let in"
    return contractor
