"""Mentions: kept when made, waiting on the person's work list until they open
the record, and shown there only while they may."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.doctype_resource import loaded_resources, readable_by
from dotmac_kernel.lists import ListContext
from dotmac_kernel.page_addresses import page_of
from dotmac_kernel.waiting import MINE, MyTeam, WorkItem, WorkRows
from sqlalchemy import select, update

from dotmac_records.models import RecordMention

SOURCE: Final = "records.mentions"
_MOST = 50


def mention(
    ctx: ListContext, kind: str, record_id: UUID, person_ids: Sequence[UUID]
) -> None:
    for person in dict.fromkeys(person_ids):
        ctx.db.add(
            RecordMention(
                tenant_id=ctx.tenant_id,
                record_type=kind,
                record_id=record_id,
                person_id=person,
                mentioned_by=UUID(ctx.actor_id),
                mentioned_at=ctx.now,
            )
        )
    ctx.db.flush()


def seen(ctx: ListContext, kind: str, record_id: UUID) -> None:
    ctx.db.execute(
        update(RecordMention)
        .where(
            RecordMention.tenant_id == ctx.tenant_id,
            RecordMention.record_type == kind,
            RecordMention.record_id == record_id,
            RecordMention.person_id == UUID(ctx.actor_id),
            RecordMention.seen_at.is_(None),
        )
        .values(seen_at=ctx.now)
    )


def _rows(
    ctx: ListContext, view: str, holds: Callable[[Any], bool], team: MyTeam
) -> tuple[WorkItem, ...]:
    # ``holds`` and ``team`` are not asked: each row is read with the rights a
    # mention took, and a mention is one person's
    if view != MINE:
        return ()
    waiting: dict[str, dict[UUID, Any]] = {}
    for row in ctx.db.scalars(
        select(RecordMention)
        .where(
            RecordMention.tenant_id == ctx.tenant_id,
            RecordMention.person_id == UUID(ctx.actor_id),
            RecordMention.seen_at.is_(None),
        )
        .order_by(RecordMention.mentioned_at.desc())
        .limit(_MOST)
    ):
        waiting.setdefault(row.record_type, {}).setdefault(
            row.record_id, row.mentioned_at
        )
    items = {one.code: one for one in loaded_resources()}
    found: list[WorkItem] = []
    for code, records in waiting.items():
        item = items.get(code)
        if item is None:
            continue
        record_kind = item.model.__kind__
        visible = readable_by(
            ctx, UUID(ctx.actor_id), code, [str(one) for one in records]
        )
        for record_id, since in records.items():
            held = visible.get(str(record_id))
            if held is None:
                continue
            found.append(
                WorkItem(
                    source=SOURCE,
                    record_id=str(record_id),
                    title=str(held.get(record_kind.title) or ""),
                    kind=record_kind.name,
                    held=MINE,
                    href=page_of(str(record_id), kind=record_kind.code),
                    since=since,
                )
            )
    return tuple(found)


#: Everybody with a staff account: each row is still read with the rights a
#: mention took (`_rows`).
OWN: Final = "records.mentions.own"
MENTIONS: Final = WorkRows(SOURCE, _rows, right=OWN)

__all__ = ["MENTIONS", "mention", "seen"]
