"""Whether a kind of outsider may come in: customers, resellers, contractors,
website visitors. Asked on every request, so an open session ends with it."""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from fastapi import HTTPException, Request
from sqlalchemy.orm import Session

from dotmac_kernel.lists import PORTAL_OPEN
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import STAFF


def portal_open(db: Session, tenant_id: UUID, audience: str) -> bool:
    """A kind of outsider nobody named is shut."""
    spec = PORTAL_OPEN.get(audience)
    return spec is not None and resolve(db, spec, tenant_id=tenant_id) is True


def refuse_shut(request: Request, db: Session, audiences: Iterable[str]) -> None:
    """Answered as a page that does not exist, where the route is for outsiders
    only and none of them may come in."""
    asked = frozenset(audiences)
    tenant = getattr(request.state, "tenant", None)
    if tenant is None or not asked or STAFF in asked:
        return
    if not any(portal_open(db, tenant.id, who) for who in asked):
        raise HTTPException(status_code=404, detail="Not Found")


__all__ = ["portal_open", "refuse_shut"]
