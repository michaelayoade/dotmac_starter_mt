"""A list nobody has read well for too long is said: daily, to super
administrators and whoever keeps connections, until it is good again. A silent
read is how an application goes on acting on what it heard last."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.display import company_zone
from dotmac_kernel.lists import ListContext
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.models import Party, PartyRoleGrant, Role
from dotmac_kernel.notice_road import NoticeDeclaration, raise_notice
from dotmac_kernel.page_addresses import page_of
from dotmac_kernel.permissions import SUPER_ROLE
from dotmac_kernel.role_rights import GIVE_ROLES, roles_with
from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_kernel.waiting import LIMIT, MINE, MyTeam, WorkItem, WorkRows

from dotmac_integration.planes import bindings, checkpoints, installations

KEEPS: Final = "integration.connections.manage"
SILENT_AFTER: Final = SettingSpec[int](
    domain=SettingDomain("integration"),
    key="reads.silent_after_hours",
    value_type=SettingValueType("integer"),
    default=24,
    label="Say that a list is not being read after (hours)",
    min_value=1,
    max_value=720,
)
register_specs([SILENT_AFTER])

SILENT: Final = "integration.reads_silent"
NOTICE: Final = NoticeDeclaration(
    code=SILENT,
    label="A connected list is not being read",
    variables=("lists", "hours"),
    audiences=("staff",),
    outside=(),
    channels=("screen", "email"),
    sample={"lists": "Books: suppliers", "hours": "24"},
)
TEXTS: Final = tuple(
    MessageText(
        SILENT,
        "Not read for {hours} hours",
        "No good read for {hours} hours: {lists}. What it would have said is not "
        "known here.",
        channel,
    )
    for channel in NOTICE.channels
)
_CODE: Final = "integration.silent_reads"


def silent(db: Any, tenant_id: UUID, now: datetime) -> list[tuple[Any, ...]]:
    """``(connection id, connection, list, last good read or when it was made)``
    of every list that is on, is past the time its own rhythm and allowed delay
    give it, and has no good read for the set hours. A paused or quarantined one
    counts: it is not being read. One a person switched off does not."""
    before = now - timedelta(hours=resolve(db, SILENT_AFTER, tenant_id=tenant_id))
    lists, bound = checkpoints(tenant_id), bindings(tenant_id)
    connected = installations(tenant_id)
    last = sa.func.coalesce(lists.last_success_at, lists.created_at)
    return [
        tuple(row)
        for row in db.execute(
            sa.select(connected.id, connected.name, lists.job_key, last)
            .join(bound, bound.id == lists.capability_binding_id)
            .join(connected, connected.id == bound.installation_id)
            .where(
                lists.tenant_id == tenant_id,
                # late by its own rhythm too; a flow that is off has no due time,
                # and one just switched on has it ahead
                lists.success_due_by < now,
                connected.state.not_in(("draft", "disabled", "retired")),
                last < before,
            )
            .order_by(connected.name, lists.job_key)
        )
    ]


def _told(db: Any, tenant_id: UUID) -> list[UUID]:
    """Super administrators, the connection keepers and whoever gives roles."""
    roles = {
        SUPER_ROLE,
        *roles_with(db, tenant_id, KEEPS),
        *roles_with(db, tenant_id, GIVE_ROLES),
    }
    return list(
        db.scalars(
            sa.select(Party.id)
            .join(PartyRoleGrant, PartyRoleGrant.party_id == Party.id)
            .join(Role, Role.id == PartyRoleGrant.role_id)
            .where(
                Party.tenant_id == tenant_id,
                Party.is_active.is_(True),
                Role.slug.in_(roles),
            )
            .distinct()
        ).all()
    )


def tell_silent(db: Any, tenant_id: UUID, now: datetime | None = None) -> int:
    """Once a company day while any list is silent; how many are."""
    now = now or datetime.now(UTC)
    found = silent(db, tenant_id, now)
    if not found:
        return 0
    day = now.astimezone(company_zone(db, tenant_id)).date()
    raise_notice(
        db,
        tenant_id,
        SILENT,
        key=f"{SILENT}:{day.isoformat()}",
        values={
            "lists": "; ".join(f"{name}: {what}" for _, name, what, _ in found[:20]),
            "hours": str(resolve(db, SILENT_AFTER, tenant_id=tenant_id)),
        },
        audiences={"staff": _told(db, tenant_id)},
        now=now,
    )
    return len(found)


def _rows(
    ctx: ListContext, view: str, holds: Callable[[Any], bool], team: MyTeam
) -> list[WorkItem]:
    """The same in "what waits for me", which no message rule switches off."""
    if view != MINE or not holds(KEEPS):
        return []
    return [
        WorkItem(
            source=_CODE,
            record_id=str(connection),
            title=f"Not being read: {name}, {what}",
            kind="Connection",
            held=MINE,
            href=page_of(str(connection), kind="connector_installation"),
            since=since,
        )
        for connection, name, what, since in silent(ctx.db, ctx.tenant_id, ctx.now)[
            :LIMIT
        ]
    ]


WAITING: Final = WorkRows(_CODE, _rows, right=KEEPS)
