"""A customer is invited from their page and signs in to the portal at a
browser, as they would the first time: the press mails the owner of the
address a link, they open it with the mailed code and the reference given to
them by phone and say yes, then follow the second mail, choose a password and
sign in. Written new, not run.

Stood in: the mail server.
"""

from __future__ import annotations

from uuid import UUID

from dotmac_customers.lists import LIST_SPEC
from dotmac_kernel.list_action import run_action
from dotmac_kernel.record_actions import taking

from tests.scenarios.browser import Browser
from tests.scenarios.journey import Held
from tests.scenarios.outgoing_mail import MailServer
from tests.scenarios.people import Cast
from tests.scenarios.portal_link import CHOOSE, confirms, letter
from tests.scenarios.portal_open import opens_the_customer_portal

LOGIN = "/portal/login"
_PASSWORD = "a made-up customer passphrase"
#: (person's name, role of the pack) of who invites.
Inviter = tuple[str, str]


def invited_and_signed_in(
    cast: Cast,
    held: Held,
    browser: Browser,
    mail: MailServer,
    inviter: Inviter,
    account_id: UUID,
    address: str,
) -> None:
    """``browser`` is signed in as the customer's own person. The brand's
    address must be set (the invitation links to it)."""
    opens_the_customer_portal(cast)
    key = f"walk:{held.run}:portal:{account_id}"
    with cast.acting(*inviter) as ctx, taking() as shown:
        version = LIST_SPEC.version
        record = (
            None
            if version is None or version.read is None
            else version.read(ctx, str(account_id))
        )
        run_action(
            ctx,
            LIST_SPEC,
            "invite_to_portal",
            str(account_id),
            {"email": ""},
            record,
            key=f"{key}:invite",
        )
    (reference,) = shown
    # the owner of the address: the mailed link and code, the reference, yes
    confirms(browser, mail, address, reference.value)
    link = letter(mail, address, CHOOSE)
    chosen = browser.send(
        browser.open(f"{LOGIN}?choose=1"),
        LOGIN,
        link=link,
        password=_PASSWORD,
        confirm=_PASSWORD,
    )
    assert chosen.status_code == 303, "no password was chosen"
    signed = browser.send(
        browser.open(LOGIN), LOGIN, username=address, password=_PASSWORD
    )
    assert signed.status_code == 303, "not signed in"
