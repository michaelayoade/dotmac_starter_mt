"""What `confirm-restore` and `detach-copy` do with the outside work of this
module. Registered when the package is imported, so that no other module's hook
can stand in for it (D-1555)."""

from __future__ import annotations

from typing import Any, Final

import sqlalchemy as sa
from dotmac_kernel.app_keys import (
    Restore,
    command_session,
    register_detach_hook,
    register_restore_hook,
)

from dotmac_integration.models import (
    ConnectorInstallation,
    DeliveryAttempt,
    TenantConnectorInstallation,
    TenantDeliveryAttempt,
    TenantRecordSend,
)
from dotmac_integration.provisioning import (
    ProvisionOperation,
    ProvisionStepAttempt,
    TenantProvisionOperation,
    TenantProvisionStepAttempt,
)

#: The end of a send or order that may have gone out since the backup.
_UNKNOWN: Final = ("reconciliation_required", "database_restored")
_NOT_SENT: Final = "not_sent"
#: Sends that are not over: whether they went out is no longer known.
_OPEN: Final = ("pending", "retryable", "in_flight")
_DELIVERIES: Final = (DeliveryAttempt, TenantDeliveryAttempt)
#: Network orders and their steps that are not over.
_PROVISIONING: Final = (
    ((ProvisionOperation, TenantProvisionOperation), ("planned", "applying")),
    (
        (ProvisionStepAttempt, TenantProvisionStepAttempt),
        ("pending", "in_flight", "observing", "retryable", "ambiguous"),
    ),
)
_INSTALLATIONS: Final = (ConnectorInstallation, TenantConnectorInstallation)


def _present(connection: Any, table: Any) -> bool:
    return sa.inspect(connection).has_table(table.name, schema=table.schema)


def _end(
    connection: Any, table: Any, where: Any, state: str, code: str, stamp: str
) -> int:
    return connection.execute(
        sa.update(table)
        .where(where)
        .values(
            state=state,
            leased_until=None,
            next_attempt_at=None,
            error_code=code,
            **{stamp: sa.func.now()},
        )
    ).rowcount


def _end_sends(connection: Any, state: str, code: str) -> int:
    changed = 0
    for model in _DELIVERIES:
        table: Any = model.__table__
        if not _present(connection, table):
            continue
        where = table.c.state.in_(_OPEN)
        changed += _end(connection, table, where, state, code, "terminal_at")
    return changed


def _end_orders(connection: Any, state: str, code: str) -> int:
    changed = 0
    for models, open_states in _PROVISIONING:
        for model in models:
            table: Any = model.__table__
            if not _present(connection, table):
                continue
            where = table.c.state.in_(open_states)
            changed += _end(connection, table, where, state, code, "finished_at")
    return changed


def _restored_sends(connection: Any, restore: Restore) -> int:
    """Old sends are for a person; a new one goes out unless "don't send"."""
    changed = 0
    for model in _DELIVERIES:
        table: Any = model.__table__
        if not _present(connection, table):
            continue
        open_ = table.c.state.in_(_OPEN)
        old = _end(
            connection,
            table,
            sa.and_(open_, restore.is_old(table.c.created_at)),
            *_UNKNOWN,
            "terminal_at",
        )
        since = sa.and_(open_, restore.is_since(table.c.created_at))
        waiting = connection.scalar(
            sa.select(sa.func.count()).select_from(table).where(since)
        )
        restore.count("outside", old=old, since=waiting)
        if "outside" in restore.dont_send:
            old += _end(
                connection, table, since, "dead_letter", _NOT_SENT, "terminal_at"
            )
        changed += old
    return changed


def _restored_orders(connection: Any, restore: Restore) -> int:
    """Network orders and their steps; a step of an old order is old too."""
    changed = 0
    (operations, op_states), (steps, step_states) = _PROVISIONING
    for operation, step in zip(operations, steps, strict=True):
        ops: Any = operation.__table__
        parts: Any = step.__table__
        if not _present(connection, ops):
            continue
        open_ = ops.c.state.in_(op_states)
        old_order = sa.select(ops.c.id).where(restore.is_old(ops.c.created_at))
        if _present(connection, parts):
            old_step = sa.or_(
                restore.is_old(parts.c.created_at),
                parts.c.operation_id.in_(old_order),
            )
            mine = parts.c.state.in_(step_states)
            changed += _end(
                connection, parts, sa.and_(mine, old_step), *_UNKNOWN, "finished_at"
            )
            if "network" in restore.dont_send:
                changed += _end(
                    connection,
                    parts,
                    sa.and_(mine, sa.not_(old_step)),
                    "cancelled",
                    _NOT_SENT,
                    "finished_at",
                )
        old = _end(
            connection,
            ops,
            sa.and_(open_, restore.is_old(ops.c.created_at)),
            *_UNKNOWN,
            "finished_at",
        )
        since = sa.and_(open_, restore.is_since(ops.c.created_at))
        waiting = connection.scalar(
            sa.select(sa.func.count()).select_from(ops).where(since)
        )
        restore.count("network", old=old, since=waiting)
        if "network" in restore.dont_send:
            old += _end(connection, ops, since, "cancelled", _NOT_SENT, "finished_at")
        changed += old
    return changed


def _restored_records(connection: Any, restore: Restore) -> int:
    """A telling of a record that waits to be handed over is an order too."""
    table: Any = TenantRecordSend.__table__
    if not _present(connection, table):
        return 0
    waiting = table.c.status == "waiting"
    old = connection.execute(
        sa.update(table)
        .where(waiting, restore.is_old(table.c.occurred_at))
        .values(status="failed")
    ).rowcount
    since = sa.and_(waiting, restore.is_since(table.c.occurred_at))
    count = connection.scalar(
        sa.select(sa.func.count()).select_from(table).where(since)
    )
    restore.count("records", old=old, since=count)
    if "records" in restore.dont_send:
        old += connection.execute(
            sa.update(table).where(since).values(status="dropped")
        ).rowcount
    return old


def after_restore(connection: Any, restore: Restore) -> int:
    """Sent or not since the backup: for a person, never sent again by itself."""
    return (
        _restored_sends(connection, restore)
        + _restored_orders(connection, restore)
        + _restored_records(connection, restore)
    )


def after_copy(connection: Any) -> int:
    """A copy sends nothing: waiting sends end and connections go off."""
    changed = _end_sends(connection, "dead_letter", "database_copied")
    changed += _end_orders(connection, "cancelled", "database_copied")
    with command_session(connection) as db:
        for model in _INSTALLATIONS:
            if not _present(connection, model.__table__):
                continue
            entity: Any = model
            for row in db.scalars(sa.select(entity).where(entity.state == "enabled")):
                row.state = "disabled"
                row.state_reason = "this database is a copy"
                changed += 1
    return changed


register_restore_hook(after_restore)
register_detach_hook(after_copy)

__all__ = ["after_copy", "after_restore"]
