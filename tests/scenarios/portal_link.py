"""The owner of an address and their portal, at a browser: the mailed link and
code, the answer, a password chosen through the mailed link and the sign-in.
The mail server is the only stand-in. Written new, not run.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from typing import Any

import pytest
from dotmac_kernel import second_factor as factor
from dotmac_kernel.branding import reset_brand_cache

from tests.scenarios.browser import Browser, said
from tests.scenarios.outgoing_mail import MailServer

LOGIN = "/portal/login"
CHOOSE = r"\?choose=1#(\S+)"
INSTALLER_LOGIN = "/installer/login"
PASSWORD = "A-made-up-passphrase-9"


@pytest.fixture
def app_address(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The address the mailed links are written with."""
    monkeypatch.setenv("BRAND_APP_URL", "https://app.example.test")
    reset_brand_cache()
    yield
    monkeypatch.undo()
    reset_brand_cache()


def letter(mail: MailServer, address: str, pattern: str) -> str:
    found = [
        hit.group(1)
        for one in mail.deliver()
        if one.address == address
        if (hit := re.search(pattern, one.text))
    ]
    assert len(found) == 1, f"not one letter to {address} with {pattern}"
    return found[0]


def opens_question(
    browser: Browser, mail: MailServer, address: str, number: str
) -> Any:
    """The mailed link and the mailed code: the question, not yet answered."""
    token = letter(mail, address, r"/link#([A-Za-z0-9_-]{20,})")
    asked = browser.send(browser.open("/link"), "/link/send", token=token)
    assert asked.status_code == 200, "no code was asked for"
    code = letter(mail, address, r"Your code: ([0-9]{6})")
    opened = browser.send(asked, "/link/code", token=token, code=code, fact=number)
    assert opened.status_code == 303, "the code did not open the link"
    return browser.open("/link/open")


def confirms(browser: Browser, mail: MailServer, address: str, number: str) -> None:
    """The mailed link, the mailed code with the customer number, "yes"."""
    question = opens_question(browser, mail, address, number)
    answered = browser.send(question, "/link/act", token="", answer="yes")
    assert said(answered, "We have sent you a link to choose your password")


def chooses(browser: Browser, link: str, password: str, login: str = LOGIN) -> int:
    page = browser.open(f"{login}?choose=1")
    chosen = browser.send(page, login, link=link, password=password, confirm=password)
    return int(chosen.status_code)


def enters(
    another: Callable[[], Browser], address: str, password: str
) -> Browser | None:
    """A browser signed in, or None where the password does not enter."""
    browser = another()
    signed = browser.send(
        browser.open(LOGIN), LOGIN, username=address, password=password
    )
    return browser if signed.status_code == 303 else None


def second_step(browser: Browser, mail: MailServer, address: str) -> None:
    """The first sign-in: password, then the second step set up with the code
    mailed to the sign-in address."""
    page = browser.send(
        browser.open(INSTALLER_LOGIN),
        INSTALLER_LOGIN,
        username=address,
        password=PASSWORD,
    )
    assert page.status_code == 200, "no second step was asked"
    secret = re.search(r"<code>([A-Z2-7]{16,})</code>", page.text)
    pending = re.search(r'name="pending" value="([^"]+)"', page.text)
    assert secret and pending, "no key to set up the second step with"
    mailed = letter(mail, address, r"second sign-in step: (\S+)")
    code = factor.totp_code(secret.group(1), factor.current_step(datetime.now(UTC)))
    done = browser.send(
        page,
        INSTALLER_LOGIN,
        pending=pending.group(1),
        enrolment_code=mailed,
        code=code,
    )
    assert "enrolment_code" not in done.text, "the second step was not set up"
    # the account page answers 200 only to somebody signed in
    browser.open("/installer/account")
