"""A field technician's app sign-in: invited, a password chosen, a token from
the sign-in the app uses; a wrong password gives none, and a sign-out ends the
token. A technician's role needs no second step. Written new, not run.

| Step | Code |
|---|---|
| invitation and password | access.people.send_link, signin.set_password |
| the app's sign-in | signin.service.api_sign_in |
| sign out; all sessions ended | signin.sign_out, signin.withdraw |
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_kernel import one_time_links
from dotmac_kernel.exceptions import UnauthorizedError
from dotmac_kernel.models import AuthSession
from dotmac_kernel.security import hash_token
from dotmac_kernel.testing.kind_conformance import World
from dotmac_staff_workspace.access import people
from dotmac_staff_workspace.signin import service as signin
from sqlalchemy import select

from tests.scenarios.access import (
    ADMIN,
    PASSWORD,
    SIGN_IN_PAGE,
    acting_party,
    addressed,
    mail,
)
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _signs_in(cast: Cast, email: str, password: str) -> object:
    with cast.staff("the app", frozenset()) as ctx:
        tenant, _ = acting_party(ctx)
        return signin.api_sign_in(ctx.db, tenant, email, password)


def _live(cast: Cast, token: str) -> bool:
    with cast.staff("the app", frozenset()) as ctx:
        return (
            ctx.db.scalar(
                select(AuthSession.id).where(
                    AuthSession.tenant_id == ctx.tenant_id,
                    AuthSession.token_hash == hash_token(token),
                    AuthSession.revoked_at.is_(None),
                )
            )
            is not None
        )


@pytest.mark.journey("J54")
def test_a_technician_signs_in_to_the_app(cast: Cast) -> None:
    held = Held()
    technician, email = addressed(cast, "technician", "field_technician", held.run)
    with mail() as sent, cast.acting(*ADMIN) as ctx:
        tenant, admin = acting_party(ctx)
        people.send_link(
            ctx.db,
            tenant,
            admin,
            technician,
            purpose=one_time_links.INVITATION,
            sign_in_url=SIGN_IN_PAGE,
        )
    ((_, link),) = sent
    with cast.staff("the app", frozenset()) as ctx:
        tenant, _ = acting_party(ctx)
        assert signin.set_password(ctx.db, tenant, link, PASSWORD)

    with pytest.raises(UnauthorizedError):
        _signs_in(cast, email, "not-their-password")
    first = _signs_in(cast, email, PASSWORD)
    second = _signs_in(cast, email, PASSWORD)
    assert isinstance(first, str) and isinstance(second, str), "no token"
    assert _live(cast, first) and _live(cast, second)

    with cast.acting("technician", "field_technician") as ctx:
        tenant, _ = acting_party(ctx)
        signin.sign_out(ctx.db, tenant, first)
    assert not _live(cast, first), "signed out, still in"
    assert _live(cast, second), "the other phone was signed out too"
    with cast.acting("technician", "field_technician") as ctx:
        tenant, _ = acting_party(ctx)
        assert signin.withdraw(ctx.db, tenant, technician) == 1
    assert not _live(cast, second)
