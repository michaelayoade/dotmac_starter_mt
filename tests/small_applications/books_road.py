"""The first walk of Dotmac Books (`app.books`): B01, a business starts and opens
its books, as far as today's pages go.

    python -m tests.small_applications.books_road <phase> <state.json>

Run by ``test_books_begun``. Each phase is a process of its own on the same
database, so each one is a restart too. Everything is a page and a button, but
what a server's operator types: the owner's first link, and an accountant's,
for there is no mail server. The program is Books' own, and nothing but Books is
in its process.
"""

from __future__ import annotations

import html
import re
from datetime import date, datetime
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from dotmac_accounting.contracts import PeriodStatus
from dotmac_accounting.models import Account, FiscalPeriod, FiscalYear
from dotmac_kernel.settings_pages import field_token
from sqlalchemy import func, select

from tests.books_set import PACKAGES
from tests.scenarios.small_application import walk_application
from tests.scenarios.staff_road import (
    ADMIN,
    BRAND,
    HELD,
    HISTORY,
    LOGIN,
    NO_SERIES,
    PASSWORD,
    USERS,
    Installation,
    company_details,
    csrf,
    new_user,
    posts_to,
)

if TYPE_CHECKING:
    from fastapi.testclient import TestClient

BUSINESS = "Made-up Traders"
ACCOUNTANT = "tola@example.test"
HOME = "/admin/"
PACK = "/admin/access/role-pack"
REGIONAL = "/admin/settings/page/settings.regional"
YEARS = "/admin/lists/accounting.fiscal_year"
MONTHS = "/admin/lists/accounting.fiscal_period"
ACCOUNTS = "/admin/lists/accounting.account"
BALANCE = "/admin/accounting/trial-balance"
ZONE = "Africa/Lagos"
TODAY = datetime.now(ZoneInfo(ZONE)).date()
YEAR = TODAY.year
#: Pages of modules Books doesn't have: the address isn't there.
ABSENT = (
    "/admin/people/employees",
    "/admin/banking/bank-accounts",
    "/admin/payables/supplier-bills",
    "/admin/billing/documents",
    "/admin/connections",
    "/admin/party/people",
)


def _setting(name: str) -> str:
    return "v_" + field_token("display", name)


def _count(here: Installation, model: type) -> int:
    ((found,),) = here.read(select(func.count()).select_from(model))
    return int(found)


def _open_months(here: Installation) -> list[int]:
    return [
        row[0].month
        for row in here.read(
            select(FiscalPeriod.start_date)
            .where(FiscalPeriod.status == PeriodStatus.OPEN)
            .order_by(FiscalPeriod.start_date)
        )
    ]


def _signed_out(client: TestClient, path: str) -> None:
    """Nobody is signed in with this session: the only answer that may send
    somebody elsewhere, and only to sign in."""
    answer = client.get(path)
    assert answer.status_code in (302, 303), answer.status_code
    assert LOGIN in answer.headers["location"]


def _links(client: TestClient, here: Installation) -> list[str]:
    """Every address of this application on the home page, its menu included."""
    said = re.findall(r'href="(/admin/[^"#]*)"', here.open(client, HOME).text)
    return sorted({html.unescape(one) for one in said})


def _done(here: Installation, client: TestClient, path: str, **fields: str) -> int:
    """The press, sent again where the page first shows what it comes to; what is
    refused is refused both times."""
    answer = here.press(client, path, **fields)
    if answer.status_code == 200:
        answer = here.send(client, answer, posts_to(answer, path))
    return int(answer.status_code)


def starts(here: Installation) -> None:
    """The start's own checks have passed, on the installation's own key: health
    answers, and the page to sign in is drawn from the database."""
    assert here.browser().get("/health").json() == {"status": "ok"}
    here.open(here.browser(), LOGIN)


def begun(here: Installation) -> None:
    """The owner signs in on a server without mail, says who the business is,
    opens its year and lets an accountant look."""
    owner = here.first_sign_in(ADMIN, here.state["link"])
    # before a business name is given, the application's own
    assert "Dotmac Books" in here.open(owner, HOME).text

    # an empty book, not a broken one
    assert _count(here, Account) == _count(here, FiscalYear) == 0
    here.open(owner, BALANCE)

    company_details(here, owner, BUSINESS, publish=True)
    assert here.legal_name() == BUSINESS
    assert BUSINESS in here.open(owner, HOME).text, "the page doesn't say whose"
    said = {"timezone": ZONE, "currency": "NGN", "country": "NG"}
    saved = here.send(
        owner,
        here.open(owner, REGIONAL),
        REGIONAL,
        **{_setting(name): value for name, value in said.items()},
        reason="Where we are",
    )
    assert saved.status_code == 303, "country, currency and time zone were not saved"

    # the financial year: refused the wrong way round, then made with its months
    year = {
        "code": f"Y{YEAR}",
        "name": f"Year {YEAR}",
        "start_date": date(YEAR, 1, 1).isoformat(),
        "end_date": date(YEAR, 12, 31).isoformat(),
    }
    wrong = here.press(
        owner, f"{YEARS}/form/create", **{**year, "end_date": f"{YEAR - 1}-12-31"}
    )
    assert wrong.status_code != 303, "a year that ends before it starts was made"
    assert _count(here, FiscalYear) == 0
    assert _done(here, owner, f"{YEARS}/form/create", **year) == 303
    months = here.read(
        select(FiscalPeriod.id, FiscalPeriod.start_date).order_by(
            FiscalPeriod.period_number
        )
    )
    assert len(months) == 12
    # every month begun, so that the owner can book today and back to January
    for month, first_day in months:
        if first_day <= TODAY:
            opened = _done(here, owner, f"{MONTHS}/form/open/{month}")
            assert opened == 303, f"the month of {first_day} was not opened"
    assert _open_months(here) == list(range(1, TODAY.month + 1))

    # the starting list of accounts, once
    chart = f"{ACCOUNTS}/form/starting_chart"
    assert _done(here, owner, chart, chart="services") == 303
    accounts = _count(here, Account)
    assert accounts > 0
    twice = _done(here, owner, chart, chart="services")
    assert twice != 303, "the list was taken twice"
    assert _count(here, Account) == accounts

    # document numbers: the journals' series is there to be set
    assert NO_SERIES not in here.open(owner, "/admin/numbering").text

    _only_what_is_here(here, owner)
    _accountant(here, owner)
    here.state["accounts"] = accounts
    here.state["months"] = _open_months(here)
    here.state["cookies"] = {"admin": dict(owner.cookies)}


def _only_what_is_here(here: Installation, owner: TestClient) -> None:
    """Nothing of a module Books doesn't have: no menu entry, no address."""
    links = _links(owner, here)
    assert any(one.startswith("/admin/accounting/") for one in links)
    for path in links:
        answer = owner.get(path)
        assert answer.status_code in (200, 302, 303), (path, answer.status_code)
    for path in ABSENT:
        assert path not in links
        assert owner.get(path).status_code == 404, path


def _accountant(here: Installation, owner: TestClient) -> None:
    """Somebody from outside the business reads the books and changes nothing."""
    applied = here.send(
        owner,
        here.open(owner, PACK),
        PACK,
        pressing="Apply",
        own_code=here.code(ADMIN),
    )
    assert applied.status_code == 303, "the pack was not applied"
    assert new_user(here, owner, ACCOUNTANT, "Tola").status_code == 303
    # the same person again is refused
    assert new_user(here, owner, ACCOUNTANT, "Tola").status_code != 303
    (person,) = here.person(ACCOUNTANT)
    role = here.role("auditor")
    given = here.press(
        owner,
        f"{USERS}/form/give_role/{person}",
        own=ADMIN,
        role=str(role),
        reason="Reads the books for the accountant",
    )
    assert given.status_code == 303, "the role was not given"

    link = here.server("password-link", ACCOUNTANT).split("#", 1)[1]
    reader = here.first_sign_in(ACCOUNTANT, link)
    second = here.browser()
    used = here.send(
        second,
        here.open(second, f"{LOGIN}?choose=1"),
        LOGIN,
        link=link,
        password=f"{PASSWORD} again",
        confirm=f"{PASSWORD} again",
    )
    assert used.status_code != 303, "a link was used twice"

    here.open(reader, BALANCE)
    new = f"{YEARS}/form/create"
    assert reader.get(new).status_code == 404
    # a complete request, sent all the same
    page = here.open(owner, new)
    refused = reader.post(
        posts_to(page, new),
        data={
            "csrf_token": csrf(reader),
            "code": "LATE",
            "name": "Late",
            "start_date": f"{YEAR + 1}-01-01",
            "end_date": f"{YEAR + 1}-12-31",
        },
    )
    assert refused.status_code == 404, refused.status_code
    assert _count(here, FiscalYear) == 1

    taken = here.press(owner, f"{HELD}/form/take_role/{person}:{role}")
    assert taken.status_code == 303, "the role was not taken away"
    # still signed in, and refused: sending somebody elsewhere is no refusal
    assert reader.get(BALANCE).status_code == 403
    narrowed = f"{HISTORY}?action=access_admin.grant.add&record_id={person}"
    assert "Role given" in here.open(owner, narrowed).text

    # the accountant leaves: the open session is worth nothing at the next page,
    # and neither the password nor the old link brings another one
    assert reader.get(BRAND).status_code == 403, "signed out before that"
    left = here.press(owner, f"{USERS}/form/deactivate/{person}")
    assert left.status_code == 303, "the accountant's sign-in was not ended"
    for path in (HOME, BALANCE, BRAND):
        _signed_out(reader, path)
    client, signed = here.asked_for_the_step(ACCOUNTANT)
    assert signed.status_code != 303, "somebody who left signed in"
    _signed_out(client, BALANCE)
    here.state["left"] = dict(reader.cookies)


def again(here: Installation) -> None:
    """After a restart: the session, the business and the books are as they were."""
    owner = here.browser(here.state["cookies"]["admin"])
    assert BUSINESS in here.open(owner, HOME).text
    assert here.legal_name() == BUSINESS
    assert _count(here, Account) == here.state["accounts"]
    assert _count(here, FiscalYear) == 1
    assert _open_months(here) == here.state["months"]
    here.open(owner, BALANCE)
    _only_what_is_here(here, owner)
    _signed_out(here.browser(here.state["left"]), BALANCE)


def beside(here: Installation) -> None:
    """Another business's installation on the same server: its own owner, empty
    books, and the first one's session is nothing here."""
    owner = here.first_sign_in(ADMIN, here.state["link"])
    here.open(owner, BALANCE)
    assert _count(here, Account) == _count(here, FiscalYear) == 0
    assert here.legal_name() != BUSINESS
    assert not here.person(ACCOUNTANT)
    _signed_out(here.browser(here.state["of_the_first"]), BRAND)


if __name__ == "__main__":
    walk_application(
        "app.books",
        {"starts": starts, "begun": begun, "again": again, "beside": beside},
        PACKAGES,
    )
