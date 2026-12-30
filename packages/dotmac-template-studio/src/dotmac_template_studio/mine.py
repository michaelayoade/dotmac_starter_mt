"""The messages shown to the signed-in person, on the staff pages or a portal.
They are addressed to that person, so being signed in is all it takes; nobody
reads somebody else's."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.role_rights import reads_own_only
from dotmac_kernel.templating import render
from dotmac_kernel.web_deps import require_web_party
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from dotmac_template_studio.models import NoticeMessage
from dotmac_template_studio.notices import (
    SCREEN,
    installed_notices,
    told_to_customers,
)

_PAGE = "template_studio/admin/template_studio/my_messages.html"
_BELL = "template_studio/admin/template_studio/bell.html"
_PER_PAGE = 25


def _own(
    db: Session,
    tenant_id: UUID,
    party_id: UUID,
    now: datetime,
    *,
    customer: bool = False,
) -> tuple[object, ...]:
    """While suspended: only what a kind marks way_in, and only as the one it is
    addressed to, never a copy to a role. Older messages the same.

    ``customer``: a portal shows only what was said to them as a customer, so
    somebody who is or was staff reads none of their work messages there."""
    shut: tuple[object, ...] = ()
    if reads_own_only(db, tenant_id, party_id):
        open_ = [code for code, kind in installed_notices().items() if kind.way_in]
        shut = (
            NoticeMessage.notice_code.in_(open_),
            NoticeMessage.for_customer.is_(True),
        )
    if customer:
        told = [
            code
            for code, kind in installed_notices().items()
            if told_to_customers(kind)
        ]
        # for_customer alone is true of everybody named, staff too
        shut = (
            *shut,
            NoticeMessage.notice_code.in_(told),
            NoticeMessage.for_customer.is_(True),
        )
    return (
        *shut,
        NoticeMessage.tenant_id == tenant_id,
        NoticeMessage.party_id == party_id,
        NoticeMessage.channel == SCREEN,
        NoticeMessage.visible_at <= now,
    )


def messages_of(
    db: Session,
    tenant_id: UUID,
    party_id: UUID,
    *,
    page: int = 1,
    customer: bool = False,
) -> list[NoticeMessage]:
    return list(
        db.scalars(
            select(NoticeMessage)
            .where(*_own(db, tenant_id, party_id, datetime.now(UTC), customer=customer))
            .order_by(NoticeMessage.visible_at.desc(), NoticeMessage.id)
            .offset((max(page, 1) - 1) * _PER_PAGE)
            .limit(_PER_PAGE + 1)
        )
    )


def unread_count(
    db: Session, tenant_id: UUID, party_id: UUID, *, customer: bool = False
) -> int:
    return (
        db.scalar(
            select(func.count())
            .select_from(NoticeMessage)
            .where(
                *_own(db, tenant_id, party_id, datetime.now(UTC), customer=customer),
                NoticeMessage.read_at.is_(None),
            )
        )
        or 0
    )


def mark_read(
    db: Session,
    tenant_id: UUID,
    party_id: UUID,
    message_id: UUID | None = None,
    *,
    customer: bool = False,
) -> None:
    """One of the person's own messages, or all of them."""
    now = datetime.now(UTC)
    statement = update(NoticeMessage).where(
        *_own(db, tenant_id, party_id, now, customer=customer),
        NoticeMessage.read_at.is_(None),
    )
    if message_id is not None:
        statement = statement.where(NoticeMessage.id == message_id)
    db.execute(statement.values(read_at=now))
    db.flush()


def own_router() -> APIRouter:
    """The staff pages; a portal draws its own from the same readers."""
    router = APIRouter(tags=["web"])

    def page_of(
        request: Request, db: Session, tenant: Tenant, party: Party, page: int
    ) -> HTMLResponse:
        rows = messages_of(db, tenant.id, party.id, page=page)
        return render(
            request,
            _PAGE,
            {
                "active_nav": "my_messages",
                "messages": rows[:_PER_PAGE],
                "page_number": max(page, 1),
                "more": len(rows) > _PER_PAGE,
            },
        )

    @router.get("/mine", name="my_messages")
    def my_messages(
        request: Request,
        page: int = 1,
        db: Session = Depends(get_db),
        tenant: Tenant = Depends(require_tenant),
        party: Party = Depends(require_web_party),
    ) -> HTMLResponse:
        return page_of(request, db, tenant, party, page)

    @router.post("/mine/read", response_model=None, name="read_messages")
    def read_messages(
        request: Request,
        message: UUID | None = None,
        db: Session = Depends(get_db),
        tenant: Tenant = Depends(require_tenant),
        party: Party = Depends(require_web_party),
    ) -> HTMLResponse:
        mark_read(db, tenant.id, party.id, message)
        return page_of(request, db, tenant, party, 1)

    @router.get("/bell", name="bell")
    def bell(
        request: Request,
        db: Session = Depends(get_db),
        tenant: Tenant = Depends(require_tenant),
        party: Party = Depends(require_web_party),
    ) -> HTMLResponse:
        return render(request, _BELL, {"unread": unread_count(db, tenant.id, party.id)})

    return router


__all__ = ["mark_read", "messages_of", "own_router", "unread_count"]
