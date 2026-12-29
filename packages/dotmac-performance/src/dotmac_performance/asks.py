"""The questions of this module's forms and actions."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.display import company_day
from dotmac_kernel.lists import ActionField, ListContext
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_people import staff_seen, team_of
from sqlalchemy import select

from dotmac_performance.team import EVERYONE

_MOST = 1000


def words(code: str, text: str) -> LocalizedText:
    return LocalizedText(f"performance.{code}", text)


def ask(
    name: str, label: str, kind: str = "text", required: bool = True, **how: Any
) -> ActionField:
    return ActionField(
        name, words(f"field.{name}", label), kind, required=required, **how
    )


def staff(ctx: ListContext) -> list[tuple[str, str]]:
    """Whom the person may choose: the team, or everybody with that right."""
    seen = staff_seen(ctx.tenant_id).subquery()
    query = select(seen.c.id, seen.c.name)
    if not ctx.can(EVERYONE):
        query = query.where(
            seen.c.id.in_(
                team_of(
                    UUID(ctx.actor_id),
                    company_day(ctx.db, ctx.tenant_id, datetime.now(UTC)),
                )
            )
        )
    rows = ctx.db.execute(query.order_by(seen.c.name).limit(_MOST))
    return [(str(row[0]), str(row[1] or "")) for row in rows]


def anybody(ctx: ListContext) -> list[tuple[str, str]]:
    """Every colleague, by name only (to ask one for feedback or a task)."""
    seen = staff_seen(ctx.tenant_id).subquery()
    rows = ctx.db.execute(
        select(seen.c.id, seen.c.name).order_by(seen.c.name).limit(_MOST)
    )
    return [(str(row[0]), str(row[1] or "")) for row in rows]


__all__ = ["anybody", "ask", "staff", "words"]
