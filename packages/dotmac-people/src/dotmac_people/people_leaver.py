"""Composed beside the staff directory: the end of an employment ends staff
access by the one leaver road. A leaver who is also a customer keeps the portal.

A Super administrator's sign-in and sessions end on the day too, but the road
never takes the role: another Super administrator does that. So that it is not
silent, the leaver's page says it, the others are told, and it waits for them
under "What waits for me".

This piece is what closes a leaver's sign-in: without it an application with
People can't end an employment.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID

from dotmac_kernel.contributions import Contribution
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.identity import normalize_email
from dotmac_kernel.identity_admin import find_party_normalized_email
from dotmac_kernel.lists import ListContext
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.models import Party, Role, Tenant
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.notice_road import (
    NOTICE_DECLARATIONS_POINT,
    NoticeDeclaration,
    raise_notice,
)
from dotmac_kernel.page_addresses import ADDRESS_NOT_SET, outside_address, page_of
from dotmac_kernel.permissions import SUPER_ROLE
from dotmac_kernel.role_rights import (
    STAFF_ROLE,
    give_staff,
    has_super_role,
    super_administrators,
)
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_staff_workspace import sod_warnings, staff_access
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_people.leaving import (
    LEAVER_DUES,
    LEAVER_ROADS,
    SIGN_IN_ROADS,
    LeaverDues,
    LeaverRoad,
    SignInRoad,
    signs_in,
)


def _close(db: Session, tenant_id: UUID, ordered_by: UUID, leaver: UUID) -> None:
    tenant = db.get(Tenant, tenant_id)
    actor = db.get(Party, ordered_by)
    if tenant is None or actor is None or actor.tenant_id != tenant_id:
        raise ConflictError("Who ordered the leaving is not there.")
    # By a password or through the outside provider. Switching off a person
    # without a staff sign-in would close their portal.
    has_sign_in = signs_in(db, tenant_id, leaver)
    if staff_access.close(db, tenant, actor, party_id=leaver, deactivate=has_sign_in):
        _stuck(
            db,
            tenant_id,
            leaver,
            f"{leaver}:{company_day(db, tenant_id, datetime.now(UTC))}",
        )


_STUCK = NoticeDeclaration(
    code="staff_people.leaver_still_super",
    label="A leaver still holds Super administrator",
    variables=("name",),
    audiences=("super_administrators",),
    outside=(),
    sample={"name": "Ada Obi"},
)


_STUCK_TEXT = MessageText(
    _STUCK.code,
    "Still a Super administrator: {name}",
    "{name} has left and still holds Super administrator. Another Super "
    "administrator has to take it away.",
)


def _stuck(db: Session, tenant_id: UUID, leaver: UUID, period: object) -> None:
    """Once for each leaving: the key holds the later rounds back."""
    person = db.get(Party, leaver)
    if person is None or not has_super_role(db, tenant_id, leaver):
        return
    raise_notice(
        db,
        tenant_id,
        _STUCK.code,
        key=f"{_STUCK.code}:{period}",
        values={"name": person.display_name},
        audiences={
            "super_administrators": sorted(
                super_administrators(db, tenant_id) - {leaver}
            )
        },
        now=datetime.now(UTC),
    )


def _owing(ctx: ListContext, person: UUID) -> list[str]:
    """The lines on the leaver's page."""
    db, tenant_id = ctx.db, ctx.tenant_id
    lines = [
        f"Connection key to renew: {key.label}"
        for key in staff_access.keys(db, tenant_id)
        if key.made_by_party_id == person
    ]
    if has_super_role(db, tenant_id, person):
        lines.append(
            "This is a Super administrator: sign-in and sessions end on the day, "
            "the role stays until another Super administrator takes it away."
        )
    return lines


def _suspend_sign_in(
    db: Session, tenant_id: UUID, ordered_by: UUID, person: UUID
) -> None:
    """Grants are kept; reactivating the user opens it again."""
    tenant = db.get(Tenant, tenant_id)
    actor = db.get(Party, ordered_by)
    held = db.get(Party, person)
    if tenant is None or actor is None or actor.tenant_id != tenant_id:
        raise ConflictError("Who ordered the suspension is not there.")
    if held is None or held.tenant_id != tenant_id or not held.is_active:
        return
    staff_access.suspend(db, tenant, actor, party_id=person)


def _invite(ctx: ListContext, party_id: UUID, address: str) -> None:
    """The ordinary staff invitation, for somebody added without an account. It
    gives no role. Somebody who has a sign-in is handled on the Users page."""
    tenant = ctx.db.get(Tenant, ctx.tenant_id)
    actor = ctx.db.get(Party, UUID(ctx.actor_id))
    held = ctx.db.get(Party, party_id)
    if (
        tenant is None
        or actor is None
        or held is None
        or held.tenant_id != ctx.tenant_id
    ):
        raise ConflictError("The person is not there.", code="blocked")
    if signs_in(ctx.db, ctx.tenant_id, party_id):
        raise ConflictError("They have a sign-in: see Users.", code="blocked")
    typed = normalize_email(address.strip())
    if not typed:
        raise ConflictError("Say an e-mail address.", code="blocked")
    if held.email and held.email != typed:
        raise ConflictError(
            "They are known by another address: see Users.", code="blocked"
        )
    base = outside_address(ctx.db, ctx.tenant_id, page_of("-", link="/login"))
    if not base.startswith(("https://", "http://")):
        raise ConflictError(ADDRESS_NOT_SET.default, code="blocked")
    with conflict_savepoint(ctx.db):
        if not held.email:
            if find_party_normalized_email(
                ctx.db, tenant_id=ctx.tenant_id, normalized_email=typed
            ):
                raise ConflictError("Somebody else has it.", code="blocked")
            held.email = typed
            ctx.db.flush()
        staff_access.invite(ctx.db, tenant, actor, party_id, sign_in_url=base)
        # the stored role Staff: the door and their own things, nothing else
        give_staff(
            ctx.db,
            tenant_id=ctx.tenant_id,
            party_id=party_id,
            road="invited",
            actor_party_id=actor.id,
        )


def _roles(db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
    """The company's own roles, as the pack or an administrator made them.
    Super administrator is never proposed; Staff comes with the invitation."""
    return [
        (slug, name)
        for slug, name in db.execute(
            select(Role.slug, Role.name)
            .where(Role.tenant_id == tenant_id, Role.retired_at.is_(None))
            .order_by(Role.name)
        )
        if slug not in (SUPER_ROLE, STAFF_ROLE)
    ]


def _give(ctx: ListContext, party_id: UUID, slugs: Sequence[str]) -> None:
    tenant = ctx.db.get(Tenant, ctx.tenant_id)
    actor = ctx.db.get(Party, UUID(ctx.actor_id))
    if tenant is None or actor is None:
        raise ConflictError("Who confirms is not there.", code="blocked")
    allowed = dict(_roles(ctx.db, ctx.tenant_id))
    for slug in slugs:
        role_id = ctx.db.scalar(
            select(Role.id).where(Role.tenant_id == ctx.tenant_id, Role.slug == slug)
        )
        if slug not in allowed or role_id is None:
            raise ConflictError("A proposed role is not there.", code="blocked")
        staff_access.give(ctx.db, tenant, actor, party_id=party_id, role_id=role_id)


def _warns(
    db: Session, tenant_id: UUID, party_id: UUID, slugs: Sequence[str]
) -> list[str]:
    together = [*staff_access.held(db, tenant_id, party_id), *slugs]
    return [" and ".join(sorted(w.roles)) for w in sod_warnings(together)]


module = ModuleManifest(
    code="staff_people",
    version="0.1.0",
    dependencies=("people", "staff_workspace"),
    works_with=("template_studio",),
    contributions=(
        Contribution(LEAVER_ROADS, LeaverRoad(code="staff", run=_close, stuck=_stuck)),
        Contribution(LEAVER_DUES, LeaverDues(code="staff", owing=_owing)),
        Contribution(NOTICE_DECLARATIONS_POINT, _STUCK),
        Contribution(MESSAGE_TEXTS_POINT, _STUCK_TEXT),
        Contribution(
            SIGN_IN_ROADS,
            SignInRoad(
                code="staff",
                close=_suspend_sign_in,
                invite=_invite,
                roles=_roles,
                held=staff_access.held,
                give=_give,
                warns=_warns,
            ),
        ),
    ),
)

__all__ = ["module"]
