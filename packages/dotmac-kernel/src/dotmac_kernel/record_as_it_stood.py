"""A recorded table's columns as they stood at a moment, read back from the
audit: nothing further is stored.

Every create, change and removal of a recorded table leaves a line with its old
and new values, in the change's own save (`dotmac_kernel.audit_record`). So the
state at a moment is today's, with what was done since undone. Where that can't
be told it is refused with `NotKept`, never guessed: before the first line, and
where a record that was there then has been removed since, or any was written
in bulk since, or the column is private. One made and removed since is left out.
A migration's backfill leaves no values and is not undone.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, date, datetime, tzinfo
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.orm import Session

from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_record import (
    CHANGED_ACTION,
    CREATED_ACTION,
    DELETED_ACTION,
    record_type,
)
from dotmac_kernel.dataset_query import QueryRefused
from dotmac_kernel.exceptions import DomainError

__all__ = ["NotKept", "as_it_stood"]


class NotKept(QueryRefused, DomainError):
    """How it stood then is not known."""


def _plain(value: Any) -> Any:
    """A value as the audit writes it."""
    value = getattr(value, "value", value)
    if value is None or isinstance(value, bool | int | float | str):
        return value
    return value.isoformat() if isinstance(value, date) else str(value)


def _undone(
    current: Mapping[str, Mapping[str, Any]],
    lines: Iterable[tuple[datetime, str, str | None, Mapping[str, Any]]],
    columns: Sequence[str],
    *,
    kind: str = "record",
    zone: tzinfo = UTC,
) -> dict[str, dict[str, Any]]:
    """``current`` before ``lines``: ``(when, action, record, details)`` of
    everything done since, the earliest first."""
    rows = {key: dict(values) for key, values in current.items()}
    lines = list(lines)
    created = {
        record.rsplit(":", 1)[-1]
        for _when, action, record, _details in lines
        if record is not None and action == CREATED_ACTION
    }
    #: (record, column) -> the moment of its first change, and that moment's
    #: (old, new): several in one save share a moment.
    first: dict[tuple[str, str], tuple[datetime, list[tuple[Any, Any]]]] = {}
    for when, action, record, details in lines:
        if record is None:
            raise NotKept(f"not kept: {kind} has been changed or removed in bulk")
        key = record.rsplit(":", 1)[-1]
        if action == CREATED_ACTION:
            continue
        if action == DELETED_ACTION:
            if key in created:  # made since, so it was not there then
                continue
            raise NotKept(
                f"not kept: a record of {kind} was removed on "
                f"{when.astimezone(zone):%d %B %Y}"
            )
        for change in details.get("changes", ()):
            name = change["field"]
            if name not in columns:
                continue
            if change.get("private") or "old" not in change:
                raise NotKept(f"not kept: {name} is not recorded")
            at, pairs = first.setdefault((key, name), (when, []))
            if at == when:
                pairs.append((change["old"], change.get("new")))
    for (key, name), (_at, pairs) in first.items():
        if key not in rows:
            continue
        # the head of the chain: the old value no other change of the save made
        made = [new for _old, new in pairs]
        rows[key][name] = next(
            (old for old, _new in pairs if old not in made), pairs[0][0]
        )
    return {key: values for key, values in rows.items() if key not in created}


def as_it_stood(
    db: Session,
    tenant_id: UUID,
    table: sa.Table,
    columns: Sequence[str],
    moment: datetime,
    *,
    zone: tzinfo,
    now: datetime,
) -> dict[str, dict[str, Any]]:
    """``{record id: {column: value}}`` as they stood just before ``moment``,
    values as the audit writes them (ids and days as text). ``table`` has ``id``
    and ``tenant_id``."""
    found = db.execute(
        sa.select(table.c.id, *(table.c[name] for name in columns)).where(
            table.c.tenant_id == tenant_id
        )
    ).all()
    current = {
        str(row[0]): {
            name: _plain(value) for name, value in zip(columns, row[1:], strict=True)
        }
        for row in found
    }
    if moment > now:
        return current
    mine = (
        AuditEvent.tenant_id == tenant_id,
        AuditEvent.entity_type == record_type(table),
        AuditEvent.action.in_((CREATED_ACTION, CHANGED_ACTION, DELETED_ACTION)),
    )
    kind = table.name.replace("_", " ")
    began = db.scalar(sa.select(sa.func.min(AuditEvent.occurred_at)).where(*mine))
    if began is None:
        if current:
            raise NotKept("not kept: nothing has been recorded yet")
        return {}
    if began.tzinfo is None:
        began = began.replace(tzinfo=UTC)
    if began >= moment:
        raise NotKept(
            f"not kept before {began.astimezone(zone).date():%d %B %Y} for {kind}"
        )
    lines = db.execute(
        sa.select(
            AuditEvent.occurred_at,
            AuditEvent.action,
            AuditEvent.entity_id,
            AuditEvent.details,
        )
        .where(*mine, AuditEvent.occurred_at >= moment)
        .order_by(AuditEvent.occurred_at)
    ).all()
    return _undone(current, lines, columns, kind=kind, zone=zone)  # type: ignore[arg-type]
