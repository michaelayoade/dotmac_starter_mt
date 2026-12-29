"""A reseller's person who is let in from the reseller's page, chooses a
password by the mailed link and signs in to the reseller portal at a browser.
A walk that calls this asks for the ``database`` fixture and an address for the
mailed links. Written new, not run.

Stood in: the person's own confirmation of the address, and the mail server.
"""

from __future__ import annotations

from uuid import UUID

from dotmac_customers.models import CustomerContact
from dotmac_customers.pages import CONTACTS
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import PORTAL_OPEN
from dotmac_kernel.record_actions import taking
from dotmac_party import directory
from dotmac_reseller_management.models import ResellerAccount

from tests.scenarios.browser import Browser
from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast
from tests.scenarios.portal_link import CHOOSE, PASSWORD, chooses, letter
from tests.scenarios.portal_open import switches
from tests.scenarios.second_step import own_code
from tests.scenarios.selling import new_customer

LOGIN = "/reseller/login"
#: Makes resellers and lets their people in; sees the customers they stand on.
PARTNER_MANAGER = ("partner manager", "commercial_manager")


def reseller_signed_in(
    cast: Cast, database: dict[str, str], held: Held, key: str, browser: Browser
) -> None:
    """``browser`` is signed in as the person of a new, running reseller."""
    switches(cast, PORTAL_OPEN["reseller"], True)
    address = f"partner-{held.run[:8]}@example.test"
    with cast.acting(*PARTNER_MANAGER) as ctx:
        partner = new_customer(ctx, company=f"Made-up Partner {held.run[:8]}").account
        account, organisation = partner.id, partner.party_id
    with cast.acting(*PARTNER_MANAGER) as ctx:
        contact = run_action(
            ctx,
            CONTACTS.declared.spec,
            "create",
            "",
            {
                "customer": str(account),
                "first_name": "Walk",
                "last_name": f"Partner {held.run[:8]}",
                "email": address,
                "confirmed_new": "true",
            },
            None,
            key=f"{key}:contact",
        ).record_id
        member = ctx.db.get(CustomerContact, UUID(str(contact))).party_id
    with cast.acting(*PARTNER_MANAGER) as ctx:
        make(
            ctx,
            held,
            f"{key}:reseller",
            "reseller",
            "reseller",
            given={
                "code": f"R-{held.run[:8]}",
                "name": "Made-up Partner",
                "organisation": str(organisation),
            },
        )
    reseller = UUID(held.ids["reseller"])
    with cast.acting(*PARTNER_MANAGER) as ctx:
        row = ctx.db.get(ResellerAccount, reseller)
        pending = str(getattr(row.status, "value", row.status)) != "active"
    if pending:
        with cast.acting(*PARTNER_MANAGER) as ctx:
            carry_out(
                ctx,
                ResellerAccount,
                "activate",
                reseller,
                key=f"{key}:activate",
                values={"why": "Agreement signed"},
            )
    with cast.acting(*PARTNER_MANAGER) as ctx:
        carry_out(ctx, ResellerAccount, "may_do_all", reseller, key=f"{key}:may_do_all")
    with cast.acting(*PARTNER_MANAGER) as ctx:
        directory.record_own_confirmation(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            party_id=member,
            channel="email",
            value=address,
        )
    code = own_code(cast, PARTNER_MANAGER)
    with mail_server(cast, database) as mail:
        with cast.acting(*PARTNER_MANAGER) as ctx, taking():
            act(
                ctx,
                held,
                f"{key}:let_in",
                "reseller",
                "reseller",
                "let_in",
                values={"person": str(member), "email": address},
                own_code=code,
            )
        link = letter(mail, address, CHOOSE)
        assert chooses(browser, link, PASSWORD, login=LOGIN) == 303
    signed = browser.send(
        browser.open(LOGIN), LOGIN, username=address, password=PASSWORD
    )
    assert signed.status_code == 303, "not signed in"
