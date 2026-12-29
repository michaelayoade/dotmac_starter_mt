"""A list with its filters, search and sort kept under a name: for oneself, or
shared with a role by who may manage lists. A view is an address of the list and
gives no right: whoever opens it sees their own records and columns."""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from dotmac_kernel.models import PartyRoleGrant, Role
from dotmac_kernel.wording import load_views, save_views
from sqlalchemy import select
from sqlalchemy.orm import Session

MANAGE: Final = "staff_workspace.lists.manage"
MOST: Final = 20


def roles(db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
    return [
        (slug, name)
        for slug, name in db.execute(
            select(Role.slug, Role.name)
            .where(Role.tenant_id == tenant_id)
            .order_by(Role.name)
        )
    ]


def _mine(db: Session, tenant_id: UUID, person_id: UUID) -> set[str]:
    return set(
        db.scalars(
            select(Role.slug)
            .join(PartyRoleGrant, PartyRoleGrant.role_id == Role.id)
            .where(
                PartyRoleGrant.tenant_id == tenant_id,
                PartyRoleGrant.party_id == person_id,
                Role.tenant_id == tenant_id,
            )
        )
    )


def shown(
    db: Session, tenant_id: UUID, person_id: UUID, code: str, *, manages: bool
) -> list[dict[str, str]]:
    """The person's own views, then those shared with a role they hold; who
    manages lists sees every shared one."""
    own, shared = load_views(db, tenant_id, person_id, code)
    held = set() if manages else _mine(db, tenant_id, person_id)
    return [
        *({**view, "role": ""} for view in own),
        *(view for view in shared if manages or view.get("role") in held),
    ]


def change(
    db: Session,
    tenant_id: UUID,
    person_id: UUID,
    code: str,
    *,
    name: str,
    query: str,
    role: str,
    remove: bool,
    manages: bool,
) -> None:
    """Keep (or remove) one view; one of the same name is replaced. Raises
    ``ValueError``; a shared one is changed only by who manages lists."""
    if role and not manages:
        raise ValueError("sharing needs the right to manage lists")
    name = name.strip()
    if not name or len(name) > 60:
        raise ValueError("a name of at most 60 letters")
    own, shared = load_views(db, tenant_id, person_id, code)
    views: list[dict[str, Any]] = [
        v
        for v in (shared if role else own)
        if not (v["name"] == name and v.get("role", "") == role)
    ]
    if not remove:
        if role and role not in {slug for slug, _ in roles(db, tenant_id)}:
            raise ValueError("no such role")
        if len(views) >= MOST:
            raise ValueError("too many views")
        views.append({"name": name, "query": query, "role": role})
    save_views(
        db,
        code,
        views,
        tenant_id=tenant_id,
        person_id=None if role else person_id,
    )
