"""The network's own link with the integrator: the gate every change to
equipment passes.

It needs no customers, no access server and no other part of the network. With
equipment control off the gate is still asked, and lets through only what shuts
or shortens access from outside.
"""

from __future__ import annotations

from typing import Final
from uuid import UUID

from dotmac_integration import SCHEMA as INTEGRATOR_SCHEMA
from dotmac_integration import equipment
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.module_choice import applied_off
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy.orm import Session

from dotmac_network_control import remote_carrier, sending
from dotmac_network_control.capabilities import (
    READ_CAPABILITIES,
    SENDING_CAPABILITIES,
)

OFF: Final = "not sent: equipment control is switched off"

# without the integrator nothing is sent, and whoever opens from outside says so
remote_carrier.SENDS_THROUGH.add(INTEGRATOR_SCHEMA)


def _gate(
    db: Session,
    tenant_id: UUID,
    connection: str,
    capability_id: str,
    command_id: str,
) -> str:
    # not ``switched_off``: that says no while owed work is running
    if "network_control" in applied_off() and not sending.takes_away_change(
        db, tenant_id, capability_id, command_id
    ):
        return OFF
    return sending.gate(db, tenant_id, connection, capability_id, command_id)


module: Final = ModuleManifest(
    code="network_control_sending",
    version="0.1.0a1",
    core=False,
    joins=("network_control", "integration"),
    # the gate only refuses; what is sent is switched on per connection
    effects=("none",),
    contributions=(
        Contribution(
            equipment.GATE_POINT,
            equipment.SendGate(
                "network_control",
                SENDING_CAPABILITIES,
                _gate,
                reads=READ_CAPABILITIES,
            ),
        ),
    ),
)
