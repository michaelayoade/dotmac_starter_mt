"""Staff sign-in through another provider: which connections staff may use, the
links each person made for themselves, and what puts them off.

A connection is named by its own id, so two can be on side by side. Its switch is
off at the start. A link is made only by its own person (the pages of the staff
workspace), is for staff only, and is put off when they leave. Password sign-in
depends on nothing here.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from dotmac_kernel import account_notices
from dotmac_kernel.confirm_self import confirm_self
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.external_identity import disable_external_identity_binding
from dotmac_kernel.identity_admin import lock_parties
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.models import (
    AuthSession,
    ExternalIdentityBinding,
    ExternalSignInState,
    Party,
    SecondStepTicket,
    StaffSignInConnection,
    Tenant,
)

#: How a session began.
PASSWORD: Final = "password"  # nosec B105 — a word, not a secret
OUTSIDE: Final = "outside"
#: Who may switch a connection on, and change one that staff sign in with.
RIGHT: Final = "access_admin.users.manage"


def connection(db: Session, tenant_id: UUID, code: str) -> StaffSignInConnection | None:
    """The row of this connection, locked: linking, signing in and switching
    off wait for one another."""
    return db.scalars(
        select(StaffSignInConnection)
        .where(
            StaffSignInConnection.tenant_id == tenant_id,
            StaffSignInConnection.code == code,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    ).first()


def to_switch_on(db: Session, tenant_id: UUID, code: str) -> StaffSignInConnection:
    """The row a switch on writes, locked; made the first time."""
    row = connection(db, tenant_id, code)
    if row is None:
        row = StaffSignInConnection(tenant_id=tenant_id, code=code)
        db.add(row)
    return row


def on_codes(db: Session, tenant_id: UUID) -> frozenset[str]:
    return frozenset(
        db.scalars(
            select(StaffSignInConnection.code).where(
                StaffSignInConnection.tenant_id == tenant_id,
                StaffSignInConnection.is_on.is_(True),
            )
        )
    )


def links_ever(db: Session, tenant_id: UUID, code: str) -> bool:
    """A link was made under this connection, put off or not: what it points at
    stays as it is."""
    return (
        db.scalar(
            select(ExternalIdentityBinding.id)
            .where(
                ExternalIdentityBinding.tenant_id == tenant_id,
                ExternalIdentityBinding.provider_binding == code,
            )
            .limit(1)
        )
        is not None
    )


def links(
    db: Session,
    tenant_id: UUID,
    *,
    party_id: UUID | None = None,
    code: str | None = None,
) -> list[ExternalIdentityBinding]:
    """The links that are on."""
    where = [
        ExternalIdentityBinding.tenant_id == tenant_id,
        ExternalIdentityBinding.is_active.is_(True),
    ]
    if party_id is not None:
        where.append(ExternalIdentityBinding.party_id == party_id)
    if code is not None:
        where.append(ExternalIdentityBinding.provider_binding == code)
    return list(db.scalars(select(ExternalIdentityBinding).where(*where)))


def usable_link(
    db: Session, tenant_id: UUID, party_id: UUID, binding_id: UUID
) -> ExternalIdentityBinding | None:
    """The person's own link, still on, at a connection still on. Its
    connection's row is held, so a switch-off waits."""
    link = db.scalars(
        select(ExternalIdentityBinding)
        .where(
            ExternalIdentityBinding.tenant_id == tenant_id,
            ExternalIdentityBinding.id == binding_id,
            ExternalIdentityBinding.party_id == party_id,
        )
        .execution_options(populate_existing=True)
    ).first()
    if link is None:
        return None
    row = connection(db, tenant_id, link.provider_binding)
    db.refresh(link)
    return link if row is not None and row.is_on and link.is_active else None


def change_refusal(
    db: Session, tenant: Tenant, party: Party, code: str, own_code: str
) -> str:
    """A connection staff sign in with is paused, replaced, retired, switched on
    again or given another password only by somebody who may manage users, with
    their own code. Nothing when this one is no such connection, else why not."""
    if code not in on_codes(db, tenant.id) and not links(db, tenant.id, code=code):
        return ""
    if not authorize_party(db, tenant=tenant, party=party, code=RIGHT):
        return "Staff sign in with this connection: whoever manages users changes it"
    try:
        confirm_self(tenant.id, str(party.id), own_code)
    except ActionRefused as refused:
        return refused.word.default if refused.word else refused.reason
    return ""


def _drop_waiting(db: Session, *where: object) -> None:
    db.execute(
        delete(ExternalSignInState)
        .where(*where)  # type: ignore[arg-type]
        .execution_options(synchronize_session=False)
    )


def unlink(db: Session, tenant: Tenant, link: ExternalIdentityBinding) -> None:
    """Put one link off: its sessions and its waiting code pages end, and the
    person is told at every address."""
    party_id = link.party_id
    db.flush()
    disable_external_identity_binding(db, tenant=tenant, binding_id=link.id)
    db.execute(
        delete(SecondStepTicket)
        .where(
            SecondStepTicket.tenant_id == tenant.id,
            SecondStepTicket.party_id == party_id,
            SecondStepTicket.binding_id == link.id,
        )
        .execution_options(synchronize_session=False)
    )
    account_notices.tell(db, tenant.id, party_id, "unlinked")


def close_links(db: Session, tenant_id: UUID, party_id: UUID) -> int:
    """For leaving and switching a person off: every link goes off and whatever
    waits for an answer is dropped. Coming back means linking again."""
    _drop_waiting(
        db,
        ExternalSignInState.tenant_id == tenant_id,
        ExternalSignInState.party_id == party_id,
    )
    held = links(db, tenant_id, party_id=party_id)
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        return 0
    for link in held:
        unlink(db, tenant, link)
    return len(held)


def stop(db: Session, tenant: Tenant, code: str, *, by: UUID) -> int:
    """Switch one connection off for staff. Asks the provider nothing, so it
    works when that one is gone or can't be trusted."""
    # the people first, in order of id, as a sign-in takes them: then the
    # connection, so neither waits for the other in a ring
    people = {link.party_id for link in links(db, tenant.id, code=code)}
    if people:
        lock_parties(db, tenant_id=tenant.id, party_ids=tuple(sorted(people)))
    row = connection(db, tenant.id, code)
    if row is not None:
        row.is_on = False
        row.changed_by = by
    _drop_waiting(
        db,
        ExternalSignInState.tenant_id == tenant.id,
        ExternalSignInState.connection_code == code,
    )
    held = links(db, tenant.id, code=code)
    for link in held:
        unlink(db, tenant, link)
    db.flush()
    return len(held)


@dataclass(frozen=True, slots=True)
class Readiness:
    """Active staff, before a connection goes off."""

    #: Has finished a sign-in through another switched-on link.
    through_new: tuple[str, ...]
    #: Has not, but has signed in with a password.
    by_password: tuple[str, ...]
    neither: tuple[str, ...]


def readiness(
    db: Session, tenant_id: UUID, old: str, staff: Iterable[tuple[UUID, str]]
) -> Readiness:
    """``staff``: ``(person, name)`` of the active ones. A sign-in counts when
    it made a session, through a link as it is now."""
    began: set[tuple[UUID, str]] = set()
    since: dict[UUID, tuple[UUID, datetime]] = {
        link.id: (link.party_id, link.bound_at)
        for link in links(db, tenant_id)
        if link.provider_binding != old
        and link.provider_binding in on_codes(db, tenant_id)
    }
    for party_id, how, link_id, at in db.execute(
        select(
            AuthSession.party_id,
            AuthSession.began,
            AuthSession.external_identity_binding_id,
            AuthSession.created_at,
        ).where(AuthSession.tenant_id == tenant_id)
    ):
        if how == PASSWORD:
            began.add((party_id, PASSWORD))
        elif link_id in since and at >= since[link_id][1]:
            began.add((party_id, OUTSIDE))
    found: tuple[list[str], list[str], list[str]] = ([], [], [])
    for party_id, name in staff:
        group = (
            0
            if (party_id, OUTSIDE) in began
            else 1
            if (party_id, PASSWORD) in began
            else 2
        )
        found[group].append(name)
    return Readiness(*(tuple(sorted(names)) for names in found))


__all__ = [
    "OUTSIDE",
    "PASSWORD",
    "RIGHT",
    "Readiness",
    "change_refusal",
    "close_links",
    "connection",
    "links",
    "links_ever",
    "on_codes",
    "readiness",
    "stop",
    "unlink",
    "usable_link",
]
