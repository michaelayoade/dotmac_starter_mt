"""The newest version of another application's record that was applied.

A change list is read again, and a record that failed is tried again later, so
an older version can arrive after a newer one. It is skipped here, for every
flow. A version counts only within the publisher's restore mark: a restored
publisher counts again, and under its new mark a lower number is a change. A
record received under an earlier mark, before what was applied, is older too.
Versions are compared per sending application, so that a replaced connection
can't bring back what the new one has applied. Which mark is taken at all is
``source_marks``.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa

from dotmac_integration.models import TenantAppliedRecord

#: The events of a change list another application publishes.
_FEED_EVENTS = "app.feed."


def _key(record: Any) -> tuple[str, str, str, int] | None:
    """(list, record id, restore mark, version) of a change-list record."""
    said = record.payload
    name, record_id, version = (
        said.get("resource"),
        said.get("id"),
        said.get("version"),
    )
    if not (
        record.event_type.startswith(_FEED_EVENTS)
        and isinstance(name, str)
        and isinstance(record_id, str)
        and type(version) is int
    ):
        return None
    return name, record_id, str(said.get("restore") or ""), version


def _rows(db: Any, record: Any, name: str, record_id: str) -> list[Any]:
    """What was applied of this record, over every connection of its sender."""
    row = TenantAppliedRecord
    application = _application(record)
    mine = row.installation_id == record.installation_id
    return list(
        db.scalars(
            sa.select(row)
            .where(
                row.tenant_id == record.tenant_id,
                row.resource == name,
                row.record_id == record_id,
                sa.or_(mine, row.source_application == application)
                if application
                else mine,
            )
            .with_for_update()
        )
    )


def _application(record: Any) -> str:
    return str(record.payload.get("source_application") or "")


def _moment(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def superseded(db: Any, record: Any, received_at: datetime) -> bool:
    """A newer state of this record has been applied already."""
    key = _key(record)
    if key is None:
        return False
    name, record_id, mark, version = key
    held = _rows(db, record, name, record_id)
    if not held:
        return False
    latest = max(held, key=lambda row: _moment(row.received_at))
    if latest.mark == mark:
        return any(row.mark == mark and version < row.version for row in held)
    return _moment(received_at) < _moment(latest.received_at)


def applied(db: Any, record: Any, received_at: datetime) -> None:
    """In the save that applied the record."""
    key = _key(record)
    if key is None:
        return
    name, record_id, mark, version = key
    held = next(
        (
            row
            for row in _rows(db, record, name, record_id)
            if row.installation_id == record.installation_id
        ),
        None,
    )
    if held is None:
        db.add(
            TenantAppliedRecord(
                tenant_id=record.tenant_id,
                installation_id=record.installation_id,
                source_application=_application(record),
                resource=name,
                record_id=record_id,
                mark=mark,
                version=version,
                received_at=received_at,
            )
        )
        return
    held.source_application = _application(record)
    held.mark, held.version, held.received_at = mark, version, received_at


__all__ = ["applied", "superseded"]
