"""Which of an organisation's connections would reach real people: asked by
what must stay shut on an installation that is not production."""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.channels import install_outward

from dotmac_integration.connector_source import connector_registry
from dotmac_integration.payments import _mode
from dotmac_integration.planes import bindings, installations
from dotmac_integration.spi import ConnectorMode

_PAYMENTS: Final = "payments."
#: An installation's ``environment`` that reaches nobody.
NOT_REAL: Final = frozenset({"sandbox", "test"})


#: What changes something outside: a send, or a change on a device.
_WRITES: Final = frozenset({ConnectorMode.DELIVERY, ConnectorMode.PROVISION})


def _writes(connector_key: str, capability_id: str) -> bool:
    """Whether this capability sends or changes something outside."""
    try:
        plugin = connector_registry().plugin(connector_key)
        if capability_id in getattr(plugin, "message_channels", {}).values():
            return True
        declared = plugin.manifest.require_declares(capability_id)
        modes = plugin.modes if declared.modes is None else declared.modes
        return bool(_WRITES & modes)
    except Exception:  # what it does can't be read: counted
        return True


def live_outward(db: Any, tenant_id: UUID) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """``(real, said test)``: names of the switched-on connections that take or
    move real money (a payment connection that does not say test, demo or
    sandbox) or that send or change something outside, network devices too; and
    of those that would but were said to reach nobody real."""
    held, bound = installations(tenant_id), bindings(tenant_id)
    table = held.__table__
    if not sa.inspect(db.connection()).has_table(table.name, schema=table.schema):
        return (), ()  # connections are not part of this installation
    rows = db.execute(
        sa.select(held, bound.capability_id)
        .join(bound, bound.installation_id == held.id)
        .where(
            held.tenant_id == tenant_id,
            held.state == "enabled",
            bound.state == "enabled",
        )
    ).all()
    real: set[str] = set()
    test: set[str] = set()
    for installation, capability_id in rows:
        if capability_id.startswith(_PAYMENTS):
            # its own mode alone, whatever the connection is marked
            if _mode(db, tenant_id, installation) is not False:
                real.add(installation.name)
        elif _writes(installation.connector_key, capability_id):
            found = test if installation.environment in NOT_REAL else real
            found.add(installation.name)
    return tuple(sorted(real)), tuple(sorted(test - real))


install_outward(live_outward)

__all__ = ["live_outward"]
