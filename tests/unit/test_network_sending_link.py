"""The gate on equipment needs the network module and the integrator, and
nothing else."""

from __future__ import annotations

from dotmac_integration import equipment
from dotmac_network_control.capabilities import SENDING_CAPABILITIES
from dotmac_network_control.manifest import module as network_control
from dotmac_network_control.sending_link import module as link


def test_the_gate_is_the_link_of_two_modules_only() -> None:
    assert set(link.joins) == {"network_control", "integration"}
    [ref] = network_control.links
    assert set(ref.joins) == set(link.joins)
    [gate] = [entry.entry for entry in link.contributions]
    assert isinstance(gate, equipment.SendGate)
    assert set(gate.capabilities) == set(SENDING_CAPABILITIES)
