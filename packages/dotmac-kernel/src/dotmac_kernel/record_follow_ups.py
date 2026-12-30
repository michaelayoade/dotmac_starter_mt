"""What follows an action may fail; the action never fails with it.

The work runs in a savepoint of its own. If it raises, its changes are undone,
an audit entry says it was not done, and the health page shows that line until
somebody marks it done by hand (``kernel.health.marked``)."""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import exists, select
from sqlalchemy.orm import Session, aliased

from dotmac_kernel.audit import AuditEvent, write_audit_event
from dotmac_kernel.transactions import conflict_savepoint

logger = logging.getLogger(__name__)

NOT_DONE = "record.follow_up_not_done"
_MARKED = "kernel.health.marked"


def follow_up(
    db: Session,
    tenant_id: UUID,
    what: str,
    work: Callable[[], None],
    *,
    record_id: UUID,
    record_type: str = "",
) -> None:
    try:
        with conflict_savepoint(db):
            work()
        return
    except Exception:
        logger.exception("follow-up not done: %s %s", what, record_id)
    try:
        with conflict_savepoint(db):
            write_audit_event(
                db,
                tenant_id=tenant_id,
                actor_type="system",
                actor_id="kernel.follow_ups",
                action=NOT_DONE,
                entity_type="follow_up",
                entity_id=uuid4().hex,
                is_success=False,
                details={
                    "what": what,
                    "record": str(record_id),
                    "record_type": record_type,
                },
            )
    except Exception:  # the log above is what remains
        logger.exception("follow-up not recorded: %s %s", what, record_id)


def mark_done(db: Session, tenant_id: UUID, ref: str, person_id: str) -> None:
    """A person says the line is done: it is outstanding no longer."""
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="user",
        actor_id=person_id,
        action=_MARKED,
        entity_type="health_line",
        entity_id=ref,
    )


def followed_types(db: Session, tenant_id: UUID, refs: list[str]) -> dict[str, str]:
    """ref to the type of the record a line not done is about, where said."""
    found = db.scalars(
        select(AuditEvent).where(
            AuditEvent.tenant_id == tenant_id,
            AuditEvent.action == NOT_DONE,
            AuditEvent.entity_id.in_(refs),
        )
    )
    return {
        str(row.entity_id): str((row.details or {}).get("record_type", ""))
        for row in found
    }


def outstanding(
    db: Session, tenant_id: UUID, *, ref: str = "", limit: int = 50
) -> list[tuple[str, str, str, datetime]]:
    """``(ref, what, record, when)`` of what nobody has marked done, oldest
    first."""
    mark = aliased(AuditEvent)
    statement = (
        select(AuditEvent)
        .where(
            AuditEvent.tenant_id == tenant_id,
            AuditEvent.action == NOT_DONE,
            ~exists().where(
                mark.tenant_id == tenant_id,
                mark.action == _MARKED,
                mark.entity_id == AuditEvent.entity_id,
            ),
        )
        .order_by(AuditEvent.occurred_at)
        .limit(limit)
    )
    if ref:
        statement = statement.where(AuditEvent.entity_id == ref)
    return [
        (
            str(row.entity_id),
            str((row.details or {}).get("what", "")),
            str((row.details or {}).get("record", "")),
            row.occurred_at,
        )
        for row in db.scalars(statement)
    ]


__all__ = ["NOT_DONE", "follow_up", "followed_types", "mark_done", "outstanding"]
