"""Ticket categories and reasons as records, written by ticketing's own
commands (`categories.save_category`, `reasons.save_reason`)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.lists import ActionRefused, ListContext, SaidRefusal
from dotmac_kernel.records import Entry
from dotmac_kernel.web_surfaces import LocalizedText as T

from dotmac_ticketing import (
    TicketActor,
    categories,
    category_hours,
    names_by_kind,
    reasons,
    settings,
)
from dotmac_ticketing.contracts import (
    NeededLinkGroup,
    Priority,
    SaveCategory,
    SaveReason,
)
from dotmac_ticketing.lifecycle import Status
from dotmac_ticketing.models import TicketCategory, TicketReason, TicketSettingsRow

READ = "ticketing.read"
REFUSED = T(
    "tickets.refused.setup", "These values are not valid, or the code is taken."
)


def _said(call: Any) -> UUID:
    try:
        return call()
    except Exception as exc:
        if type(exc).__module__.startswith("dotmac_kernel.exceptions") or isinstance(
            exc, ValueError
        ):
            raise ActionRefused(str(exc) or REFUSED) from exc
        raise


def _category(
    ctx: ListContext, values: Mapping[str, Any], row: TicketCategory | None
) -> UUID:
    def pick(name: str, default: Any = None) -> Any:
        if name in values:
            return values[name]
        return getattr(row, name) if row is not None else default

    priority = pick("default_priority")
    command = SaveCategory(
        code=pick("code", ""),
        name=pick("name", ""),
        description=pick("description") or None,
        colour=pick("colour"),
        icon=pick("icon"),
        position=int(pick("position", 0) or 0),
        default_priority=Priority(priority) if priority else None,
        default_team_id=pick("default_team_id"),
        parent_code=_parent(ctx, row),
        active=bool(pick("active", True)),
        counts_as_complaint=bool(pick("counts_as_complaint", False)),
        stops_waiting=bool(pick("stops_waiting", True)),
        stops_on_hold=bool(pick("stops_on_hold", False)),
        stops_pending=bool(pick("stops_pending", False)),
    )
    return _said(
        lambda: categories.save_category(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            actor=TicketActor.staff(ctx.actor.id),
            holds=ctx.can,
            category=command,
            expected_version=None if row is None else row.version,
        )
    )


def _parent(ctx: ListContext, row: TicketCategory | None) -> str | None:
    if row is None or row.parent_id is None:
        return None
    parent = ctx.db.get(TicketCategory, row.parent_id)
    return None if parent is None else parent.code


def _held(ctx: ListContext, model: Any, record_id: UUID) -> Any:
    row = ctx.db.get(model, record_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(REFUSED)
    return row


def create_category(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    return _category(ctx, values, None)


def change_category(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    _category(ctx, values, _held(ctx, TicketCategory, record_id))


def _reason(
    ctx: ListContext, values: Mapping[str, Any], row: TicketReason | None
) -> UUID:
    fits = values.get("fits")
    statuses = [fits] if fits else (row.statuses if row is not None else [])
    command = SaveReason(
        code=values.get("code") or (row.code if row is not None else ""),
        label=values.get("label") or (row.label if row is not None else ""),
        statuses=tuple(Status(value) for value in statuses),
        position=int(values.get("position", row.position if row else 0) or 0),
        active=bool(values.get("active", row.active if row else True)),
    )
    return _said(
        lambda: reasons.save_reason(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            actor=TicketActor.staff(ctx.actor.id),
            holds=ctx.can,
            reason=command,
            expected_version=None if row is None else row.version,
        )
    )


def create_reason(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    return _reason(ctx, values, None)


def change_reason(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _reason(ctx, values, _held(ctx, TicketReason, record_id))


def change_settings(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """``values`` holds only what was changed; the rest stays as it is."""
    row = _held(ctx, TicketSettingsRow, record_id)
    scope = TenantScope(ctx.tenant_id)
    held = settings.read_settings(ctx.db, scope=scope)
    changed = replace(held, **{k: v for k, v in values.items() if v is not None})
    _said(
        lambda: settings.save_settings(
            ctx.db,
            scope=scope,
            actor=TicketActor.staff(ctx.actor.id),
            holds=ctx.can,
            settings=changed,
            expected_version=row.version,
        )
    )


def create_settings(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    """The organisation's one row, made with the defaults; asked again it only
    changes what was said."""
    scope = TenantScope(ctx.tenant_id)
    settings.ensure_defaults(ctx.db, scope=scope)
    row = ctx.db.scalar(
        sa.select(TicketSettingsRow).where(TicketSettingsRow.tenant_id == ctx.tenant_id)
    )
    change_settings(ctx, row.id, values)
    return row.id


def set_hours(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = _held(ctx, TicketCategory, record_id)

    def number(name: str) -> int | None:
        given = values.get(name)
        return None if given in (None, "") else int(given)

    def call() -> UUID:
        day = values.get("from_day") or category_hours.company_day(
            ctx.db, ctx.tenant_id, ctx.now
        )
        category_hours.set_hours(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            actor=TicketActor.staff(ctx.actor.id),
            holds=ctx.can,
            category_id=row.id,
            from_day=date.fromisoformat(day) if isinstance(day, str) else day,
            priority=values.get("priority") or None,
            response_hours=number("response_hours"),
            resolution_hours=number("resolution_hours"),
            now=ctx.now,
        )
        return row.id

    try:
        call()
    except (BadRequestError, ValueError) as refused:  # the sentence reaches them
        raise SaidRefusal(str(refused)) from None


def hours_entries(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> Sequence[Entry]:
    """The category's hours by the day they count from, the newest first."""
    if not ctx.can(READ):
        return ()
    scope = TenantScope(ctx.tenant_id)
    rows = category_hours.history(ctx.db, scope=scope, category_id=UUID(record_id))
    today = category_hours.company_day(ctx.db, ctx.tenant_id, ctx.now)
    current: dict[str | None, Any] = {}
    for r in rows:
        if r.from_day <= today:
            current.setdefault(r.priority, r)
    names = names_by_kind(ctx.db, scope, [(r.set_by, "staff") for r in rows])

    def said(hours: int | None, priority: str | None) -> str:
        if priority and hours is None:
            return "as the category"
        return f"{hours} hours" if hours else "none"

    return tuple(
        Entry(
            id=str(r.id),
            when=r.set_at,
            who=names.get(r.set_by) or "" if r.set_by else "",
            text=(
                f"From {r.from_day:%d %b %Y}"
                f"{f', {r.priority} priority' if r.priority else ''}: "
                f"first answer {said(r.response_hours, r.priority)}, "
                f"solution {said(r.resolution_hours, r.priority)}"
            ),
            badge="Now"
            if r is current.get(r.priority)
            else "Later"
            if r.from_day > today
            else "Past",
            tone="info" if r is current.get(r.priority) else "neutral",
        )
        for r in rows[offset : offset + limit]
    )


def require(*, clear: bool):  # noqa: ANN201
    """What a ticket of this category must be linked to: one more kind, or none."""

    def command(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
        row = _held(ctx, TicketCategory, record_id)
        scope = TenantScope(ctx.tenant_id)
        held = categories.needed_links(ctx.db, scope=scope, category_id=row.id)
        _said(
            lambda: categories.set_needed_links(
                ctx.db,
                scope=scope,
                actor=TicketActor.staff(ctx.actor.id),
                holds=ctx.can,
                category_id=row.id,
                expected_version=row.version,
                groups=()
                if clear
                else (*held, NeededLinkGroup((str(values["link_kind"]),))),
            )
        )

    return command
