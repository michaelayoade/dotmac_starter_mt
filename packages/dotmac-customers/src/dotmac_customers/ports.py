"""What the customer screens are given: the standard ports, or an application's
own, installed once at start.

The module owns accounts only. Record kinds and their addresses, the next
account number, the relations a customer has with other modules (tickets, ...)
and reachability all belong to the host, so they arrive through one value.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_ui.entities import EntityTable
from dotmac_ui.previews import PreviewViewer
from dotmac_ui.relations import Relation

from dotmac_customers.contracts import ContactPort

__all__ = [
    "CustomerPorts",
    "current_ports",
    "install_customer_ports",
    "reset_customer_ports",
]


@dataclass(frozen=True, slots=True)
class CustomerPorts:
    entities: EntityTable
    next_number: Callable[[Any, TenantScope, str], str]
    relations: Callable[[Any, TenantScope, UUID, PreviewViewer], Sequence[Relation]]
    contacts: ContactPort | None = None


_installed: CustomerPorts | None = None


def install_customer_ports(ports: CustomerPorts) -> None:
    """Install the ports once. A second, different installation is refused."""
    global _installed
    if not isinstance(ports, CustomerPorts):
        raise TypeError("install_customer_ports needs CustomerPorts")
    if _installed is not None and _installed is not ports:
        raise RuntimeError("customer ports are already installed")
    if "customer" not in ports.entities.kinds:
        raise ValueError("the entity table must declare the 'customer' kind")
    _installed = ports


def current_ports() -> CustomerPorts:
    """The application's own ports, else the standard ones."""
    if _installed is None:
        from dotmac_customers.standard import STANDARD_PORTS  # it imports this file

        return STANDARD_PORTS
    return _installed


def reset_customer_ports() -> None:
    """For tests: forget the installed ports."""
    global _installed
    _installed = None
