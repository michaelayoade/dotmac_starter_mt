"""What `confirm-restore` does with what this module has not yet handed over
(D-1558): an order made before the pause counts as old, though its delivery
would only be made now. What is made since follows the answer for the road
``network``. Each moves by the module's own step, so that nothing is asked
again by itself; the job itself waits while outside work is paused."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.app_keys import Restore, command_session, register_restore_hook
from dotmac_kernel.audit_record import acting

from dotmac_network_control.models import (
    ChangeStatus,
    Custody,
    DeviceAccess,
    DeviceChange,
    DeviceRestart,
    DeviceRollout,
    LoginMove,
    LoginMoveState,
    RolloutStatus,
)

_WHY: Final = "asked before the database was restored: ask again"
_NOT_SENT: Final = "not sent after a restore"
_UNSENT: Final = (ChangeStatus.APPROVAL, ChangeStatus.APPROVED)


def _there(connection: Any, model: Any) -> bool:
    table = model.__table__
    return bool(sa.inspect(connection).has_table(table.name, schema=table.schema))


def _before(restore: Restore, at: datetime) -> bool:
    if restore.before is None:
        return True
    return (at if at.tzinfo else at.replace(tzinfo=restore.before.tzinfo)) < (
        restore.before
    )


def _sorted(restore: Restore, found: list[tuple[Any, datetime | None]]) -> list[Any]:
    """Counts the road and answers what is to end, each with its reason."""
    old = [row for row, at in found if at is None or _before(restore, at)]
    since = [row for row, at in found if at is not None and not _before(restore, at)]
    restore.count("network", old=len(old), since=len(since))
    ended = [(row, _WHY) for row in old]
    if "network" in restore.dont_send:
        ended += [(row, _NOT_SENT) for row in since]
    return ended


def unsent_orders(connection: Any, restore: Restore) -> int:
    """Restarts, resets and firmware a person asked for."""
    if not _there(connection, DeviceRestart):
        return 0
    table: Any = DeviceRestart.__table__
    asked = table.c.state == "asked"
    old = connection.execute(
        sa.update(table)
        .where(asked, restore.is_old(table.c.asked_at))
        .values(state="not_sent", because=_WHY)
    ).rowcount
    since = sa.and_(asked, restore.is_since(table.c.asked_at))
    count = connection.scalar(
        sa.select(sa.func.count()).select_from(table).where(since)
    )
    restore.count("network", old=old, since=count)
    if "network" in restore.dont_send:
        old += connection.execute(
            sa.update(table).where(since).values(state="not_sent", because=_NOT_SENT)
        ).rowcount
    return old


def unsent_changes(connection: Any, restore: Restore) -> int:
    """Device changes planned or approved and not handed over. A group that
    has one from before stops."""
    if not _there(connection, DeviceChange):
        return 0
    # here, not at the top: these import the manifest, which imports the models
    from dotmac_network_control import desired

    with command_session(connection) as db:
        rows = db.scalars(
            sa.select(DeviceChange).where(DeviceChange.state.in_(_UNSENT))
        ).all()
        ended = _sorted(restore, [(row, row.before_at) for row in rows])
        groups: set[tuple[UUID, UUID]] = {
            (row.tenant_id, row.rollout_id) for row, _ in ended if row.rollout_id
        }
        for tenant_id, rollout_id in groups:
            rollout = db.get(DeviceRollout, rollout_id)
            if rollout is not None and rollout.state is RolloutStatus.RUNNING:
                desired.stop_rollout(
                    db, tenant_id=tenant_id, rollout_id=rollout_id, why=_WHY
                )
        for change, why in ended:
            if change.state in _UNSENT:  # its group may have cancelled it
                desired.move_change(change, ChangeStatus.NOT_SENT, why)
    return len(ended)


def unsent_resets(connection: Any, restore: Restore) -> int:
    """A device received back and waiting for its automatic reset: it may have
    been reset and handed out again since the backup. A person looks."""
    if not _there(connection, DeviceAccess):
        return 0
    from dotmac_network_control import desired

    with command_session(connection) as db:
        rows = db.scalars(
            sa.select(DeviceAccess).where(
                DeviceAccess.custody == Custody.CLEARING,
                DeviceAccess.reset_due.is_(True),
            )
        ).all()
        ended = _sorted(restore, [(row, row.custody_since) for row in rows])
        for access, why in ended:
            desired._to_look_at(db, access, why)
            access.custody_because = why
            access.reset_ref = None
    return len(ended)


def unfinished_moves(connection: Any, restore: Restore) -> int:
    """A move of logins under way stops, by its own Stop; a person presses it
    on."""
    if not _there(connection, LoginMove):
        return 0
    # here, not at the top: the manifest imports the models
    from dotmac_network_control.manifest import module

    stops = {
        LoginMoveState.MOVING: "stop_move",
        LoginMoveState.TURNING_BACK: "stop_return",
    }
    to = {
        "stop_move": LoginMoveState.STOPPED,
        "stop_return": LoginMoveState.RETURN_STOPPED,
    }
    with command_session(connection) as db:
        rows = db.scalars(
            sa.select(LoginMove).where(LoginMove.state.in_(tuple(stops)))
        ).all()
        ended = _sorted(restore, [(row, row.started_at) for row in rows])
        for move, _why in ended:
            code = stops[move.state]
            with acting(db, module, LoginMove, code, cause="database_restored"):
                move.state = to[code]
    return len(ended)


def unsent_rekeys(connection: Any, restore: Restore) -> int:
    """A new shared key whose old row is not yet off the router is not carried
    out: a person presses it again. A row already off is put back as wished."""
    from dotmac_network_control.models import WireguardPeer

    if not _there(connection, WireguardPeer):
        return 0
    from dotmac_network_control import peers

    with command_session(connection) as db:
        rows = []
        for peer in db.scalars(
            sa.select(WireguardPeer).where(WireguardPeer.state == "rekey")
        ).all():
            part = peers._section_of(db, peer)
            if part is None or not peers._sent_off(db, part):
                rows.append(peer)
        ended = _sorted(restore, [(peer, peer.unsettled_since) for peer in rows])
        for peer, _why in ended:
            peer.state = "on"
    return len(ended)


for _hook in (
    unsent_orders,
    unsent_changes,
    unsent_resets,
    unfinished_moves,
    unsent_rekeys,
):
    register_restore_hook(_hook)

__all__ = [
    "unfinished_moves",
    "unsent_changes",
    "unsent_orders",
    "unsent_rekeys",
    "unsent_resets",
]
