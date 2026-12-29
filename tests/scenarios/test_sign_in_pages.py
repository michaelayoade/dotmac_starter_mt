"""The pages of signing in, as a person sees them: a password chosen through
the link, a wrong password, the sign-in, the password changed on the profile, a
forgotten one, and the second step set up and then asked for. The joiner is taken
on by HR's page and invited by the administrator, each link is read from its
letter, and the first administrator sets the rule and makes the enrolment code
by their lists. Written new, not run.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from dotmac_kernel import second_factor as factor
from dotmac_kernel.role_rights import STAFF_ROLE
from dotmac_kernel.testing.kind_conformance import World
from dotmac_staff_workspace.access.access_lists import STEP_LIST

from tests.scenarios.browser import Browser, browsers, said
from tests.scenarios.hired_staff import address_of, employed, own_address
from tests.scenarios.journey import Held
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast
from tests.scenarios.second_step import (
    enrolment_code_for,
    first_administrator_presses,
)
from tests.scenarios.staff_browser import mailed_link

LOGIN, PROFILE = "/admin/login", "/admin/account"
FIRST, SECOND = "a made-up first passphrase", "a made-up second passphrase"
THIRD = "a made-up third passphrase"
WRONG = "not the made-up passphrase"

__all__ = ["own_address"]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _joiner(cast: Cast, held: Held) -> str:
    """Somebody new, taken on and invited: their address."""
    employed(cast, held, f"walk:{held.run}", "joiner")
    return address_of(held, "joiner")


def _chooses(browser: Browser, link: str, password: str) -> None:
    page = browser.open(f"{LOGIN}?choose=1")
    unlike = browser.send(page, LOGIN, link=link, password=password, confirm=WRONG)
    assert said(unlike, "The passwords differ")
    done = browser.send(unlike, LOGIN, link=link, password=password, confirm=password)
    assert done.status_code == 303 and done.headers["location"] == LOGIN


def _signs_in(browser: Browser, address: str, password: str) -> object:
    page = browser.open(LOGIN)
    return browser.send(page, LOGIN, username=address, password=password)


@pytest.mark.journey("E79", "J68", "J70")
def test_sign_in_profile_and_reset_pages(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    held = Held()
    address = _joiner(cast, held)
    with mail_server(cast, database) as mail, browsers(cast) as another:
        mine = another()
        _chooses(mine, mailed_link(mail, address), FIRST)

        refused = _signs_in(mine, address, WRONG)
        assert refused.status_code == 200  # type: ignore[attr-defined]
        assert said(refused, "Invalid e-mail or password")
        assert mine.client.get(PROFILE).status_code != 200
        assert _signs_in(mine, address, FIRST).status_code == 303  # type: ignore[attr-defined]

        # the profile: their sessions and their password
        profile = mine.open(PROFILE)
        assert said(profile, "Current password")
        action = f"{PROFILE}/password"
        wrong = mine.send(
            profile, action, current=WRONG, password=SECOND, confirm=SECOND
        )
        assert said(wrong, "The current password is wrong")
        changed = mine.send(
            wrong, action, current=FIRST, password=SECOND, confirm=SECOND
        )
        assert said(changed, "Password changed.")
        other = another()
        assert said(_signs_in(other, address, FIRST), "Invalid e-mail or password")

        # forgotten: the same answer for every address
        for asked in (address, "nobody-here@example.org"):
            forgot = other.open(f"{LOGIN}?forgot=1")
            answer = other.send(forgot, LOGIN, forgot="1", username=asked)
            assert said(answer, "If that account exists, a link is on its way")
        _chooses(other, mailed_link(mail, address), THIRD)
        assert _signs_in(other, address, THIRD).status_code == 303  # type: ignore[attr-defined]
        # a reset ends every session
        assert mine.client.get(PROFILE).status_code != 200


def _key_shown(page: object) -> str:
    shown = re.search(r"<code>([^<]+)</code>", page.text)  # type: ignore[attr-defined]
    assert shown, "no key to put into the authenticator"
    return html.unescape(shown.group(1)).replace(" ", "")


def _now_code(secret: str) -> str:
    return factor.totp_code(secret, factor.current_step(datetime.now(UTC)))


def _staff_rule(cast: Cast, held: Held, rule: str) -> None:
    """The "Second sign-in step" list, Staff's row, by the first administrator."""
    first_administrator_presses(
        cast,
        STEP_LIST,
        "set_second_step",
        STAFF_ROLE,
        {"rule": rule},
        key=f"walk:{held.run}:staff-rule:{rule}",
    )


@pytest.mark.journey("E79", "J70")
def test_the_second_step_pages(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    held = Held()
    address = _joiner(cast, held)
    with mail_server(cast, database) as mail, browsers(cast) as another:
        mine = another()
        _chooses(mine, mailed_link(mail, address), FIRST)
        with cast.staff("setup", frozenset()) as ctx:
            before = factor.role_rules(ctx.db, ctx.tenant_id).get(STAFF_ROLE)
        _staff_rule(cast, held, "required")
        try:
            step = _signs_in(mine, address, FIRST)
            assert said(step, "Code from your administrator")
            codes = mine.send(
                step,
                LOGIN,
                step="1",
                code=_now_code(_key_shown(step)),
                enrolment_code=enrolment_code_for(cast, address),
            )
            assert said(codes, "Recovery codes"), "not enrolled"
            spare = re.findall(r"<li><code>([^<]+)</code></li>", codes.text)
            assert spare
            mine.open(PROFILE)

            # on another device: a code, and a wrong one is refused
            later = another()
            asks = _signs_in(later, address, FIRST)
            assert said(asks, "Authenticator or recovery code")
            wrong = later.send(asks, LOGIN, step="1", code="not-a-code")
            assert said(wrong, "That code was not accepted")
            # a recovery code: the phone may be lost, so a new one is set up
            again = later.send(wrong, LOGIN, step="1", code=html.unescape(spare[0]))
            done = later.send(again, LOGIN, step="1", code=_now_code(_key_shown(again)))
            assert said(done, "Recovery codes"), "not set up again"
            later.open(PROFILE)
        finally:
            _staff_rule(cast, held, before or "default")
