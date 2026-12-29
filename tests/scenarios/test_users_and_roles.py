"""A role is made, given a right and given to a user, and the user is switched
off: each by the administrator, on the page that does it. The role is made at a
browser on the Roles page; the rights, the giving and the switching off are the
presses of those lists, with the presser's own code where one is asked. The user
signs in by the invitation's letter first, and no longer after. The mail server
is the only stand-in. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from uuid import UUID

import pytest
from dotmac_kernel import role_rights
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import ListSpec
from dotmac_kernel.models import Role
from dotmac_kernel.testing.commands import refused_saying
from dotmac_kernel.testing.kind_conformance import World
from dotmac_staff_workspace.access.role_rights_list import LIST_SPEC as RIGHTS_LIST
from dotmac_staff_workspace.access.users_list import USERS_LIST
from sqlalchemy import select

from tests.scenarios.browser import browsers, said
from tests.scenarios.hired_staff import (
    ADMINISTRATOR,
    address_of,
    employed,
    own_address,
)
from tests.scenarios.journey import Held
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast
from tests.scenarios.second_step import own_code, signs_in_as
from tests.scenarios.staff_browser import mailed_link
from tests.scenarios.test_sign_in_pages import (
    FIRST,
    PROFILE,
    _chooses,
    _signs_in,
)

ROLES = "/admin/access/roles"
RIGHT = "access_admin.users.read"

__all__ = ["own_address"]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _press(
    cast: Cast,
    spec: ListSpec,
    action: str,
    record: str,
    values: dict[str, str],
    *,
    key: str,
    confirmed: bool = False,
) -> Any:
    """The administrator's press of a list's action on one row. ``confirmed``:
    the action asks their own code."""
    code = own_code(cast, ADMINISTRATOR) if confirmed else ""
    with cast.app_key(), cast.acting(*ADMINISTRATOR) as ctx:
        version = spec.version
        assert version is not None and version.read is not None
        return run_action(
            ctx,
            spec,
            action,
            record,
            values,
            version.read(ctx, record),
            key=key,
            own_code=code,
        )


def _held(cast: Cast, person: UUID) -> tuple[frozenset[str], list[str]]:
    with cast.staff("setup", frozenset()) as ctx:
        return (
            role_rights.held_codes(ctx.db, ctx.tenant_id, person),
            role_rights.role_slugs(ctx.db, ctx.tenant_id, person),
        )


@pytest.mark.journey("E79", "J70")
def test_a_user_is_given_a_role_and_switched_off(
    cast: Cast, database: dict[str, str], own_address: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    slug = f"walk-{held.run[:8]}"
    user = employed(cast, held, key, "user")
    address = address_of(held, "user")

    with mail_server(cast, database) as mail, browsers(cast) as another:
        theirs = another()
        _chooses(theirs, mailed_link(mail, address), FIRST)
        assert _signs_in(theirs, address, FIRST).status_code == 303  # type: ignore[attr-defined]
        assert theirs.client.get(ROLES).status_code == 403, "open to anybody"

        # the role, on the Roles page
        admin = another()
        signs_in_as(cast, admin, ADMINISTRATOR)
        page = admin.open(ROLES)
        made = admin.send(
            page,
            ROLES,
            slug=slug,
            name="Walk",
            own_code=own_code(cast, ADMINISTRATOR),
        )
        assert made.status_code == 303, "no role was made"
        with cast.staff("setup", frozenset()) as ctx:
            role = str(
                ctx.db.scalars(
                    select(Role.id).where(
                        Role.tenant_id == ctx.tenant_id, Role.slug == slug
                    )
                ).one()
            )

        _press(
            cast,
            RIGHTS_LIST,
            "give",
            f"{role}:{RIGHT}",
            {"reason": ""},
            key=f"{key}:right",
            confirmed=True,
        )
        rights, _ = _held(cast, user)
        assert RIGHT not in rights, "held before the role was given"

        _press(
            cast,
            USERS_LIST,
            "give_role",
            str(user),
            {"role": role, "reason": ""},
            key=f"{key}:give",
            confirmed=True,
        )
        rights, slugs = _held(cast, user)
        assert RIGHT in rights and slugs.count(slug) == 1
        with refused_saying("Role already assigned"):
            _press(
                cast,
                USERS_LIST,
                "give_role",
                str(user),
                {"role": role, "reason": ""},
                key=f"{key}:again",
                confirmed=True,
            )

        theirs.open("/admin/access")  # the right opens the page, still signed in
        _press(cast, USERS_LIST, "deactivate", str(user), {}, key=f"{key}:off")
        assert theirs.client.get(PROFILE).status_code != 200, "still signed in"
        refused = _signs_in(another(), address, FIRST)
        assert said(refused, "Invalid e-mail or password"), "still signs in"
