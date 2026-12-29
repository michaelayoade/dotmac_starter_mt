"""What the sign-in walks share: a person with an address, their second step,
and what the e-mail to them would carry."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

from dotmac_kernel import portal_auth
from dotmac_kernel import second_factor as factor
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.testing.commands import planted
from dotmac_staff_workspace.signin import account_links

from tests.scenarios.people import Cast

PASSWORD = "Made-up-passphrase-41"
NEXT_PASSWORD = "Another-made-up-phrase-42"
SIGN_IN_PAGE = "https://example.com/login"
ADMIN = ("administrator", "admin")


def addressed(cast: Cast, name: str, role: str, run: str) -> tuple[UUID, str]:
    """A person hired into the role, with the address their file has."""
    person = cast.hired(name, role)
    email = f"{name.replace(' ', '-')}-{run[:8]}@example.com"
    with cast.acting(*ADMIN) as ctx:
        ctx.db.get(Party, person).email = email
        ctx.db.flush()
    return person, email


def acting_party(ctx: Any) -> tuple[Tenant, Party]:
    """The organisation and the signed-in person, as a page's route hands them."""
    return ctx.db.get(Tenant, ctx.tenant_id), ctx.db.get(Party, UUID(ctx.actor_id))


@contextmanager
def mail() -> Iterator[list[tuple[str, str]]]:
    """Every account e-mail queued meanwhile, as (address, the link's value):
    what the mail provider would carry."""
    sent: list[tuple[str, str]] = []

    def reading(queue: Any) -> Any:
        def spy(db: Any, tenant_id: Any, **said: Any) -> Any:
            sent.append((said["address"], said["secret"]))
            return queue(db, tenant_id, **said)

        return spy

    with (
        planted(
            account_links, "create_dispatch", reading(account_links.create_dispatch)
        ),
        planted(portal_auth, "create_dispatch", reading(portal_auth.create_dispatch)),
    ):
        yield sent


def own_second_step(cast: Cast, name: str, role: str) -> str:
    """The person sets up their second step; returns the authenticator's secret.
    Where they have one already in this walk, that one."""
    person = cast.hired(name, role)
    if person in cast.seconds:
        return cast.seconds[person][0]
    with cast.acting(name, role) as ctx:
        who = {"tenant_id": ctx.tenant_id, "party_id": person}
        given = factor.issue_ticket(ctx.db, kind=factor.Ticket.ENROLMENT_CODE, **who)
        value = factor.issue_ticket(ctx.db, kind=factor.Ticket.ENROL, **who)
    with cast.acting(name, role) as ctx:
        pending = factor.ticket(
            ctx.db,
            tenant_id=ctx.tenant_id,
            value=value,
            kinds=(factor.Ticket.ENROL,),
        )
        assert pending is not None
        secret = factor.enrolment_secret(ctx.db, pending)
        code = factor.totp_code(secret, factor.current_step(ctx.now))
        factor.confirm_enrolment(ctx.db, pending, code=code, enrolment_code=given)
        cast.seconds[person] = (secret, factor.current_step(ctx.now))
    return secret


def next_code(secret: str, ctx: Any) -> str:
    """The authenticator's next code: one not used to set it up."""
    return factor.totp_code(secret, factor.current_step(ctx.now) + 1)
