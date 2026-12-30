"""Requests told: whoever may handle a new one, and the reseller of each step
and answer. Composed where messages are (``module_with_notices``); the words
and who gets them are message rules, changed on screen."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import Contribution
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.record_actions import after_action
from dotmac_kernel.role_rights import roles_with
from dotmac_template_studio import NOTICE_POINT, NoticeType, get_rule, raise_notice
from sqlalchemy import select

from dotmac_reseller_management import definitions
from dotmac_reseller_management.manifest import module
from dotmac_reseller_management.models import (
    ResellerAccount,
    ResellerMemberBinding,
    ResellerRequest,
)

__all__ = ["module_with_notices"]

_HANDLE: Final = "reseller_management.request.change"
_STEPS: Final = ("reopen", "review", "schedule", "complete", "reject")

REQUEST_NEW: Final = NoticeType(
    code="reseller_management.request_new",
    label="A reseller sent a request",
    variables=("number", "reseller"),
    audiences=("handler",),
    outside=(),
    else_right="reseller_management.request.change",
    channels=("email",),
    stale_after_hours=0,
    sample={"number": "RQ-1", "reseller": "Northern Links"},
)
REQUEST_MOVED: Final = NoticeType(
    code="reseller_management.request_moved",
    label="A reseller's request moved on or was answered",
    variables=("number", "status", "answer"),
    audiences=("reseller",),
    outside=("reseller",),
    channels=("email",),
    stale_after_hours=0,
    sample={"number": "RQ-1", "status": "scheduled", "answer": "We come Tuesday."},
)
TEXTS: Final = (
    MessageText(
        REQUEST_NEW.code,
        "Request {number} from {reseller}",
        "{reseller} sent request {number}.",
    ),
    MessageText(
        REQUEST_MOVED.code,
        "Your request {number}: {status}",
        "Your request {number} is now: {status}. {answer}",
    ),
)


def _sent(ctx: Any, request: ResellerRequest) -> None:
    reseller = ctx.db.get(ResellerAccount, request.account_id)
    roles = ()
    if not get_rule(ctx.db, ctx.tenant_id, REQUEST_NEW).roles:
        roles = roles_with(ctx.db, ctx.tenant_id, _HANDLE)
    raise_notice(
        ctx.db,
        ctx.tenant_id,
        REQUEST_NEW,
        key=f"{REQUEST_NEW.code}:{request.id}",
        values={"number": request.number, "reseller": reseller.name},
        roles=roles,
        about=("reseller_request", request.id),
    )


def _moved(ctx: Any, request: ResellerRequest, occurrence: str) -> None:
    """To the people who now act for that reseller, while it is active."""
    members = ctx.db.scalars(
        select(ResellerMemberBinding.member_ref)
        .join(
            ResellerAccount,
            (ResellerAccount.tenant_id == ResellerMemberBinding.tenant_id)
            & (ResellerAccount.id == ResellerMemberBinding.account_id),
        )
        .where(
            ResellerMemberBinding.tenant_id == ctx.tenant_id,
            ResellerMemberBinding.account_id == request.account_id,
            ResellerMemberBinding.ended_at.is_(None),
            ResellerAccount.status == "active",
        )
    ).all()
    raise_notice(
        ctx.db,
        ctx.tenant_id,
        REQUEST_MOVED,
        key=f"{REQUEST_MOVED.code}:{request.id}:{occurrence}"[:200],
        values={
            "number": request.number,
            "status": str(getattr(request.status, "value", request.status)),
            "answer": request.reseller_answer or "",
        },
        audiences={"reseller": [UUID(ref) for ref in members]},
        about=("reseller_request", request.id),
    )


def _told(ctx: Any, request: ResellerRequest, what: str) -> None:
    if what == "sent":
        _sent(ctx, request)
    else:
        _moved(ctx, request, f"answer:{ctx.now.isoformat()}")


def _stepped(ctx: Any, model: type, code: str, record_id: UUID, key: Any) -> None:
    if model is not ResellerRequest or code not in _STEPS:
        return
    request = ctx.db.get(ResellerRequest, record_id)
    if request is not None:
        _moved(ctx, request, f"{code}:{key.value}")


definitions.TOLD.append(_told)
after_action(_stepped)

module_with_notices = replace(
    module,
    dependencies=(*module.dependencies, "template_studio"),
    contributions=(
        *module.contributions,
        Contribution(NOTICE_POINT, REQUEST_NEW),
        Contribution(NOTICE_POINT, REQUEST_MOVED),
        *(Contribution(MESSAGE_TEXTS_POINT, text) for text in TEXTS),
    ),
)
