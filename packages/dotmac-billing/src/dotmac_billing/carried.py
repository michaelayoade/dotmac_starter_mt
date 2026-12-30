"""The answer of an action that a function of this module carries out."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from dotmac_kernel.commands import DONE, Answer
from dotmac_kernel.doctype import kind_of
from dotmac_kernel.lists import ListContext


def answered(ctx: ListContext, model: type, record_id: UUID) -> Answer:
    """The record's answer once its action was done (`carried_by`). A refusal is
    raised before this, so there is no other outcome to say."""
    table: Any = model
    kind = kind_of(table.__table__)
    column = "" if kind is None else kind.lifecycle.column
    row = ctx.db.get(model, record_id)
    state = getattr(row, column) if column and row is not None else None
    said = None if state is None else str(state)
    return Answer(DONE, record_id, ctx.actor_id, ctx.now, said)


__all__ = ["answered"]
