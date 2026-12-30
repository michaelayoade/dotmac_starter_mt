"""Somebody hired signs in at a browser, as they would the first time: HR adds
them on the New employee page, the administrator invites them, they choose a
password through the link, and sign in.

With ``mail`` the link is the one in the letter the invitation sent. Without it,
for a walk that is not about signing in, a newer link of the same purpose is
made by hand: only its hash is kept, so no page shows it.

A role with a sensitive right is also asked to set up the second step
(second_step).
"""

from __future__ import annotations

import re

from dotmac_kernel import one_time_links
from dotmac_kernel.testing.commands import tenant_session

from tests.scenarios.browser import Browser
from tests.scenarios.hired_staff import address_of, employed
from tests.scenarios.journey import Held
from tests.scenarios.outgoing_mail import MailServer
from tests.scenarios.people import Cast
from tests.scenarios.second_step import LOGIN, chooses_and_signs_in

__all__ = ["LOGIN", "chooses_and_signs_in", "mailed_link", "mailed_links", "signs_in"]


def signs_in(
    cast: Cast,
    held: Held,
    browser: Browser,
    name: str,
    role: str,
    mail: MailServer | None = None,
) -> None:
    """``browser`` is signed in as ``name``, new on the staff with this role of
    the pack. The brand's address must be set (the invitation links to it)."""
    person = employed(cast, held, f"walk:{held.run}:browser", name)
    cast.known(name, person, role)
    address = address_of(held, name)
    if mail is None:
        with tenant_session(cast.engine, cast.organisation) as db:
            link = one_time_links.issue(
                db,
                tenant_id=cast.organisation,
                party_id=person,
                purpose=one_time_links.INVITATION,
            )
    else:
        link = mailed_link(mail, address)
    chooses_and_signs_in(cast, browser, link, address)


def mailed_link(mail: MailServer, address: str) -> str:
    """The link to choose a password, from the letter sent to ``address``."""
    return mailed_links(mail, address)[0]


def mailed_links(mail: MailServer, *addresses: str) -> list[str]:
    """One link for each address, from the letters of one delivery."""
    letters = mail.deliver()
    found = []
    for address in addresses:
        links = [
            said.group(1)
            for letter in letters
            if letter.address == address
            if (said := re.search(r"\?choose=1#(\S+)", letter.text))
        ]
        assert len(links) == 1, "not one link to choose a password was mailed"
        found.append(str(links[0]))
    return found
