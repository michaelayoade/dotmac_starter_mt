"""One press that does several ordinary steps on a conversation.

Not a second rule engine: each part is the conversation's own action, pressed by
this person, under that action's own right and conditions. They stand or fall
together.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.commands import Key
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.record_actions import carry_out
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_kernel.web_surfaces import LocalizedText as T

from dotmac_inbox.models import Conversation, SavedSteps
from dotmac_inbox.screens import ports

REFUSED = {
    "gone": T("inbox.refused.steps_gone", "Those saved steps are not there."),
    "team": T("inbox.refused.steps_team", "The team in those steps is not there."),
}


def choices(ctx: ListContext) -> list[tuple[str, str]]:
    rows = ctx.db.execute(
        sa.select(SavedSteps.id, SavedSteps.name)
        .where(SavedSteps.tenant_id == ctx.tenant_id, SavedSteps.active.is_(True))
        .order_by(SavedSteps.name)
    )
    return [(str(row[0]), row[1]) for row in rows]


def _parts(ctx: ListContext, steps: SavedSteps) -> list[tuple[str, dict[str, Any]]]:
    """``(action code, values)`` in the order they are done: what the record
    is, then the answer, then where it goes, and closing last."""
    parts: list[tuple[str, dict[str, Any]]] = []
    if steps.labels:
        parts.append(("labels", {"label_words": steps.labels}))
    if steps.priority:
        parts.append(("priority", {"level": steps.priority}))
    if steps.answer_id:
        parts.append(("reply", {"body": "", "answer": str(steps.answer_id)}))
    if steps.team:
        port = ports.assignment_port()
        queue = next(
            (i for i, name in port.queues(ctx) if name == steps.team) if port else (),
            None,
        )
        if queue is None:
            raise ActionRefused(REFUSED["team"])
        parts.append(("to_team", {"queue": queue}))
    if steps.closing:
        parts.append((steps.closing, {}))
    return parts


def do(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    steps = ctx.db.get(SavedSteps, UUID(str(values["steps"])))
    if steps is None or steps.tenant_id != ctx.tenant_id or not steps.active:
        raise ActionRefused(REFUSED["gone"])
    with conflict_savepoint(ctx.db):
        for code, given in _parts(ctx, steps):
            carry_out(
                ctx,
                Conversation,
                code,
                record_id,
                key=Key("form", f"{ctx.key}:{code}"),
                values=given,
            )


__all__ = ["REFUSED", "choices", "do"]
