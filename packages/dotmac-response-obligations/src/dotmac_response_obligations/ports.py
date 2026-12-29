"""What the application supplies: a bundle of ports, installed once.

The module decides that an obligation is at risk or breached; it does not decide
how that is delivered. The application hands in ``ObligationPorts`` (today only
``events``) the same way Ticketing's ``TicketingPorts`` is installed, and an event
is written there, in the CALLER's save: a port adds or flushes, never commits,
rolls back or opens a savepoint or a connection.

A small default for the reference application (the kernel's outbox) is in
``dotmac_response_obligations.reference``; nothing else here imports it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from dotmac_kernel.cache import TenantScope
from sqlalchemy.orm import Session


@dataclass(frozen=True, slots=True)
class ObligationEvent:
    """One event for the application's bus. Ids and codes only."""

    event_type: str
    payload: Mapping[str, object]


@runtime_checkable
class EventPort(Protocol):
    def emit(self, db: Session, scope: TenantScope, event: ObligationEvent) -> None: ...


@dataclass(frozen=True, slots=True)
class ObligationPorts:
    events: EventPort

    def __post_init__(self) -> None:
        if not isinstance(self.events, EventPort):
            raise TypeError("ObligationPorts.events must implement EventPort")


class ObligationPortsNotInstalled(RuntimeError):
    """The application did not install its ports before a sweep."""


_PORTS: ObligationPorts | None = None


def install_obligation_ports(ports: ObligationPorts) -> None:
    global _PORTS
    if not isinstance(ports, ObligationPorts):
        raise TypeError("install an ObligationPorts bundle")
    _PORTS = ports


def clear_obligation_ports() -> None:
    global _PORTS
    _PORTS = None


def obligation_ports() -> ObligationPorts:
    if _PORTS is None:
        raise ObligationPortsNotInstalled(
            "the ports are not installed; call install_obligation_ports() when the "
            "application is composed"
        )
    return _PORTS


__all__ = [
    "EventPort",
    "ObligationEvent",
    "ObligationPorts",
    "ObligationPortsNotInstalled",
    "clear_obligation_ports",
    "install_obligation_ports",
    "obligation_ports",
]
