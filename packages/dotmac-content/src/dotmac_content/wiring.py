"""Making a post ready uses its approval, in the same save; and the button
that asks for it."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from dotmac_kernel import record_actions
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.commands import DONE, Answer, ConflictError, Locked
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.record_actions import Act, Step, actions_of
from sqlalchemy.orm import object_session

from dotmac_content.approval import NOT_ON, approval_on, ask, clear
from dotmac_content.models import ContentItem
from dotmac_content.screens import CHANGE, NOT_THERE

__all__ = ["wire"]


def _approved(
    locked: Locked, post: ContentItem, value: Act, now: datetime
) -> list[Any]:
    db = object_session(post)
    assert db is not None
    if said := clear(db, post, None):
        raise ConflictError(str(said), code="blocked")
    return []


def _asked(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Any,
    reason: str = "",
    day: Any = None,
    values: Mapping[str, Any] | None = None,
) -> Answer:
    post = ctx.db.get(ContentItem, record_id)
    if not ctx.can(CHANGE) or post is None or post.tenant_id != ctx.tenant_id:
        raise ActionRefused(NOT_THERE)
    ask(ctx, post.id, {})
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_type="user",
        actor_id=str(ctx.actor.id),
        action="content.post.ask_approval",
        entity_type="post",
        entity_id=str(record_id),
        details={},
    )
    return Answer(
        DONE, record_id, ctx.actor_id, datetime.now(UTC), str(post.state.value)
    )


def _off(ctx: ListContext, record_id: UUID, plain: Any) -> str | None:
    if said := plain():
        return str(said)
    return None if approval_on(ctx.db, ctx.tenant_id) else str(NOT_ON)


def wire(module: ModuleManifest) -> None:
    actions_of(ContentItem, module=module, steps={"ready": Step(rule=_approved)})
    record_actions.carried_by(
        ContentItem, "ask_approval", _asked, why_not=_off, moves_value=False
    )
