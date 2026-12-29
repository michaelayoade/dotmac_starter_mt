"""Somebody on the staff as a company gets them: HR adds them on the New
employee page and the administrator invites them to sign in. No person is made,
and no address set, past the pages."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from uuid import UUID

import pytest
from dotmac_kernel.branding import reset_brand_cache
from dotmac_people.models import Employee
from sqlalchemy import select

from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast
from tests.scenarios.second_step import own_code

HR_OFFICER = ("hr officer", "hr_officer")
HR_MANAGER = ("hr manager", "hr_manager")
ADMINISTRATOR = ("administrator", "admin")


@contextmanager
def at_own_address() -> Iterator[None]:
    """Where this installation is reached: the invitation links there."""
    with pytest.MonkeyPatch.context() as environment:
        environment.setenv("BRAND_APP_URL", "https://walk.example.org")
        reset_brand_cache()
        yield
    reset_brand_cache()


@pytest.fixture
def own_address() -> Iterator[None]:
    with at_own_address():
        yield


def address_of(held: Held, name: str) -> str:
    """The made-up e-mail of the employee held as ``name``."""
    return f"{name}-{held.run[:8]}@example.com".replace(" ", "-")


def employed(
    cast: Cast,
    held: Held,
    key: str,
    name: str,
    *,
    who: str = "",
    **given: str,
) -> UUID:
    """A new member of staff, held as ``name`` (their staff record), and their
    person. ``who``: the walk then signs in as them by this name. ``given``:
    what else the New page is told."""
    address = address_of(held, name)
    with cast.acting(*HR_OFFICER) as ctx:
        said = {"joined_on": ctx.now.date().isoformat()} | given
        make(
            ctx,
            held,
            f"{key}:{name}",
            name,
            "employee",
            given={
                "first_name": "Made-up",
                "last_name": f"{name} {held.run[:8]}",
                "work_email": address,
                **said,
            },
        )
    code = own_code(cast, ADMINISTRATOR)
    with cast.acting(*ADMINISTRATOR) as ctx:
        act(
            ctx,
            held,
            f"{key}:{name}:invite",
            name,
            "employee",
            "invite",
            values={"invite_to": address},
            own_code=code,
        )
    with cast.acting(*HR_OFFICER) as ctx:
        party = ctx.db.scalars(
            select(Employee.party_id).where(Employee.id == UUID(held.ids[name]))
        ).one()
    if who:
        cast.known(who, party)
    return party
