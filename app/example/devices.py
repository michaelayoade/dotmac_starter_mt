"""How the example company's devices are reached: the integrator carries for
the network module, and the network's records are the only device list."""

from __future__ import annotations

from dotmac_integration.device_carrier import IntegratorCarrier
from dotmac_integration.device_list import install_device_list
from dotmac_network_control import desired
from dotmac_network_control.tasks import install_carrier


def install() -> None:
    install_carrier(IntegratorCarrier())
    install_device_list(desired.listed_addresses)
