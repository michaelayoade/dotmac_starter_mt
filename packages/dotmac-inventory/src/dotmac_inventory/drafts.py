"""Making and changing a draft of a record with statuses. Once it has left draft
it changes by its actions only."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any
from uuid import UUID

from dotmac_kernel import other_work
from dotmac_kernel.exceptions import ConflictError, NotFoundError
from dotmac_kernel.lists import ListContext


def creating(model: type) -> Callable[[ListContext, UUID, Mapping[str, Any]], None]:
    def create(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        ctx.db.add(model(id=record_id, tenant_id=ctx.tenant_id, **values))
        ctx.db.flush()

    return create


def changing(model: type) -> Callable[[ListContext, UUID, Mapping[str, Any]], None]:
    def change(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        row: Any = ctx.db.get(model, record_id, with_for_update=True)
        if row is None or row.tenant_id != ctx.tenant_id:
            raise NotFoundError("The record is not there.")
        if getattr(row.status, "value", row.status) != "draft":
            raise ConflictError("Only a draft can be changed.", code="locked")
        for name, value in values.items():
            setattr(row, name, value)
        ctx.db.flush()

    return change


def naming_other_work(
    model: type, command: Callable[[ListContext, UUID, Mapping[str, Any]], None]
) -> Callable[[ListContext, UUID, Mapping[str, Any]], None]:
    """``command`` with the box of a job of the other application turned into
    what the record keeps. An untouched box keeps what the record holds."""

    def run(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        if other_work.NAME in values:
            row: Any = ctx.db.get(model, record_id)
            try:
                person = UUID(ctx.actor_id)
            except ValueError:
                person = None
            job = other_work.taken(
                ctx.db,
                ctx.tenant_id,
                person,
                model,
                values[other_work.NAME],
                ctx.now,
                held=other_work.held_by(
                    [row if row and row.tenant_id == ctx.tenant_id else None]
                ),
            )
            values = {**values, **job}
        command(ctx, record_id, values)

    return run


__all__ = ["changing", "creating", "naming_other_work"]
