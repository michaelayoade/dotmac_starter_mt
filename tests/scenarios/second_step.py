"""The sign-in's second step, as people set it up and use it.

A role with a sensitive right is asked to set it up, and does: on the sign-in's
own page, with an enrolment code from the first administrator (the "Make
enrolment code" action of the users list), who gets their own from the server
command, as at an installation. No rule is switched off.

``own_code`` is for a press that asks the presser's own code: a person who has
no authenticator yet chooses a password by the server command's link and signs
in at a browser, which sets one up.
"""

from __future__ import annotations

import html
import re
import time
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from dotmac_kernel import second_factor as factor
from dotmac_kernel.list_action import run_action
from dotmac_kernel.models import Party
from dotmac_kernel.record_actions import ShownOnce, taking
from dotmac_staff_workspace.access.users_list import USERS_LIST
from sqlalchemy import func, select

from tests.scenarios.access import ADMIN
from tests.scenarios.browser import Browser, browsers
from tests.scenarios.people import FIRST_ADMINISTRATOR, Cast, reached_at

LOGIN = "/admin/login"
_PASSWORD = "a made-up walking passphrase"


def chooses_and_signs_in(cast: Cast, browser: Browser, link: str, address: str) -> None:
    """The sign-in page's own forms: the password, and where the role asks for
    it the second step's set-up."""
    with cast.app_key():
        page = browser.open(f"{LOGIN}?choose=1")
        chosen = browser.send(
            page, LOGIN, link=link, password=_PASSWORD, confirm=_PASSWORD
        )
        assert chosen.status_code == 303, "no password was chosen"
        signed = browser.send(
            browser.open(LOGIN), LOGIN, username=address, password=_PASSWORD
        )
        if signed.status_code != 303:
            _sets_up_the_second_step(cast, browser, signed, address)


def own_code(cast: Cast, who: tuple[str, str] = ADMIN) -> str:
    """The next code of this person's authenticator. Ask for it before the
    context that presses is opened: it may sign them in."""
    name, role = who
    if name == FIRST_ADMINISTRATOR:
        _first_administrator_signs_in(cast)
        return _next_code(cast, cast.person(name))
    person = cast.hired(name, role)
    if person not in cast.seconds:
        with cast.staff("setup", frozenset()) as ctx:
            address = reached_at(ctx, person)
        printed = cast.server_command("password-link", address)
        with browsers(cast) as another:
            chooses_and_signs_in(cast, another(), printed.split("#", 1)[1], address)
        assert person in cast.seconds, f"{name} was not asked to set it up"
    return _next_code(cast, person)


def enrolment_code_for(cast: Cast, address: str) -> str:
    """The first administrator, signed in, presses "Make enrolment code" for
    this person, confirming it with their own code."""
    person = _person_at(cast, address)
    (given,) = first_administrator_presses(
        cast,
        USERS_LIST,
        "enrolment_code",
        str(person),
        {},
        key=f"walk:enrolment:{person}",
    )
    assert isinstance(given, ShownOnce)
    return given.value


def first_administrator_presses(
    cast: Cast,
    spec: Any,
    action: str,
    record_id: str,
    values: dict[str, str],
    *,
    key: str,
) -> list[Any]:
    """A press of a list's action that asks the person's own code, made by the
    first administrator, signed in: what it showed once."""
    code = own_code(cast, (FIRST_ADMINISTRATOR, ""))
    with cast.app_key(), cast.acting_first() as ctx, taking() as shown:
        version = spec.version
        run_action(
            ctx,
            spec,
            action,
            record_id,
            values,
            None
            if version is None or version.read is None
            else version.read(ctx, record_id),
            key=key,
            own_code=code,
        )
    return list(shown)


def _person_at(cast: Cast, address: str) -> UUID:
    with cast.staff("setup", frozenset()) as ctx:
        return ctx.db.scalars(
            select(Party.id).where(
                Party.tenant_id == ctx.tenant_id,
                func.lower(Party.email) == address.lower(),
            )
        ).one()


def _sets_up_the_second_step(
    cast: Cast, browser: Browser, asked: Any, address: str
) -> None:
    assert 'name="enrolment_code"' in asked.text, "not signed in"
    shown = re.search(r"<code>([^<]+)</code>", asked.text)
    assert shown, "no key to put into the authenticator"
    secret = html.unescape(shown.group(1)).replace(" ", "")
    if address == cast.first_address:
        # printed now: a code printed before the password was chosen is refused
        given = cast.server_command("enrolment-code", address).rsplit(": ", 1)[1]
    else:
        given = enrolment_code_for(cast, address)
    step = factor.current_step(datetime.now(UTC))
    enrolled = browser.send(
        asked,
        LOGIN,
        code=factor.totp_code(secret, step),
        enrolment_code=given,
    )
    assert "Recovery codes" in enrolled.text, "the second step was not set up"
    cast.seconds[_person_at(cast, address)] = (secret, step)


def signs_in_as(cast: Cast, browser: Browser, who: tuple[str, str]) -> None:
    """``browser`` is signed in as this person: the first time by the password
    link the server command printed, later by their password and, where they
    set up the second step, their own code."""
    name, role = who
    if name == FIRST_ADMINISTRATOR:
        cast._apply_pack()
        person, address, link = cast.person(name), cast.first_address, cast.first_link
    else:
        person, link = cast.hired(name, role), ""
        with cast.staff("setup", frozenset()) as ctx:
            address = reached_at(ctx, person)
    if person not in cast.seconds:
        if not link:
            printed = cast.server_command("password-link", address)
            link = printed.split("#", 1)[1]
        chooses_and_signs_in(cast, browser, link, address)
        return
    with cast.app_key():
        asked = browser.send(
            browser.open(LOGIN), LOGIN, username=address, password=_PASSWORD
        )
        signed = browser.send(asked, LOGIN, code=_next_code(cast, person))
        assert signed.status_code == 303, "not signed in"


def _first_administrator_signs_in(cast: Cast) -> None:
    """Once for a walk, so that they have an authenticator."""
    cast._apply_pack()
    if cast.person(FIRST_ADMINISTRATOR) in cast.seconds:
        return
    with browsers(cast) as another:
        signs_in_as(cast, another(), (FIRST_ADMINISTRATOR, ""))
    assert cast.person(FIRST_ADMINISTRATOR) in cast.seconds, "not asked to enrol"


def _next_code(cast: Cast, person: UUID) -> str:
    """One code works once, so a later one is waited for where the next is not
    yet taken."""
    secret, last = cast.seconds[person]
    step = max(factor.current_step(datetime.now(UTC)), last + 1)
    while factor.current_step(datetime.now(UTC)) < step - 1:
        time.sleep(1)
    cast.seconds[person] = (secret, step)
    return factor.totp_code(secret, step)
