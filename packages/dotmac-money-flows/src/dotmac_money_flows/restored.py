"""After `confirm-restore` or `detach-copy` a switch that is on charges nothing
until a person presses a new one, also where the database kept its number
(D-1555). After `confirm-restore` a stop notice starts over (D-1627)."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from dotmac_kernel.app_keys import (
    Restore,
    command_session,
    register_detach_hook,
    register_restore_hook,
)

from dotmac_money_flows.charging_switch import ChargingSwitch, SwitchState
from dotmac_money_flows.service_stops import ServiceStopMark


def shut_switches(connection: Any, restore: Restore | None = None) -> int:
    """Empties the mark of every switch that is on; one of a test phase stays
    one. That every module is loaded is the command's own question."""
    table: Any = ChargingSwitch.__table__
    if not sa.inspect(connection).has_table(table.name, schema=table.schema):
        return 0
    with command_session(connection) as db:
        found = db.scalars(
            sa.select(ChargingSwitch).where(ChargingSwitch.status == SwitchState.on)
        ).all()
        for switch in found:
            test = (switch.database_mark or "").startswith("test:")
            switch.database_mark = "test:" if test else None
    return len(found)


def give_notices_anew(connection: Any, restore: Restore) -> int:
    """A notice whose stop was not sent counts as interrupted. The payments of
    the lost hours are read back after the confirm, and the run comes sooner:
    so the notice is given again, with its full days, before any stop."""
    table: Any = ServiceStopMark.__table__
    if not sa.inspect(connection).has_table(table.name, schema=table.schema):
        return 0
    with command_session(connection) as db:
        found = db.scalars(
            sa.select(ServiceStopMark).where(
                ServiceStopMark.told.is_(False), ServiceStopMark.seen_at.is_not(None)
            )
        ).all()
        for mark in found:
            mark.seen_at = None
    return len(found)


register_restore_hook(shut_switches)
register_detach_hook(shut_switches)
register_restore_hook(give_notices_anew)

__all__ = ["give_notices_anew", "shut_switches"]
