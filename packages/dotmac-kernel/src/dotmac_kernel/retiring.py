"""Retire and bring back, the same for every plain record.

Retiring destroys nothing: the record and what points at it stay. Where the
kind's ``ends=`` names the field, the record is offered for nothing new.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any
from uuid import UUID

import sqlalchemy as sa

from dotmac_kernel.display import company_day
from dotmac_kernel.doctype import retired_by_word
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.record_kind import Action, action
from dotmac_kernel.web_surfaces import LocalizedText as T


def retiring(
    model: type,
    field: str = "retired_on",
    *,
    gone: str = "retired",
    after: Callable[[ListContext, Any], None] | None = None,
) -> tuple[Action, Action]:
    """The two actions for ``model``, under its change right. ``field`` is a
    day (set today, emptied to bring back), a yes-or-no (no, then yes) or a
    status word (``gone``, then what a new one starts with: ``active``). The
    default one is not retired. ``after``: what follows from either for the
    module, given the record."""
    table = model.__table__  # type: ignore[attr-defined]
    # words have one owner: each module's own
    kind = model.__kind__  # type: ignore[attr-defined]
    # a kernel table has no schema of its own: its record's words
    owner = str(table.schema).removeprefix("mod_") if table.schema else kind.code
    not_now = T(f"{owner}.retiring.not_now", "This is not possible for this one")
    main = T(f"{owner}.retiring.default", "Choose another default first")
    held = table.c[field].type
    if not isinstance(held, sa.Boolean | sa.Date):
        retired_by_word(table, field, gone)

    def values(today: Any) -> tuple[Any, Any]:
        """(what it holds in use, what it holds retired)."""
        if isinstance(held, sa.Boolean):
            return True, False
        if isinstance(held, sa.Date):
            return None, today
        return "active", gone

    def change(back: bool) -> Callable[[ListContext, UUID, Mapping[str, Any]], None]:
        def run(ctx: ListContext, record_id: UUID, given: Mapping[str, Any]) -> None:
            row = ctx.db.scalar(
                sa.select(model)
                .where(
                    model.tenant_id == ctx.tenant_id,  # type: ignore[attr-defined]
                    model.id == record_id,  # type: ignore[attr-defined]
                )
                .with_for_update()
            )
            if row is None:
                raise ActionRefused(not_now)
            live, retired = values(company_day(ctx.db, ctx.tenant_id, ctx.now))
            now = getattr(row, field)
            if (now == live) is back:
                raise ActionRefused(not_now)
            if not back and getattr(row, "is_default", False):
                raise ActionRefused(main)
            setattr(row, field, live if back else retired)
            ctx.db.flush()
            if after is not None:
                after(ctx, row)

        return run

    return (
        action(
            "retire",
            T(f"{owner}.retiring.retire", "Retire"),
            kind.change,
            change(False),
            confirm=T(
                f"{owner}.retiring.retire.effect", "It stays, and is used no further"
            ),
            refusals=(not_now, main),
        ),
        action(
            "bring_back",
            T(f"{owner}.retiring.bring_back", "Bring back"),
            kind.change,
            change(True),
            confirm=T(f"{owner}.retiring.bring_back.effect", "It is in use again"),
            refusals=(not_now,),
        ),
    )


__all__ = ["retiring"]
