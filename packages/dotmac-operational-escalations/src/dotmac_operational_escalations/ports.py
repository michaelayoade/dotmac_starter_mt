"""What the application supplies: a bundle of ports, installed once.

The module decides that an escalation is raised, acknowledged, resolved or
cancelled; it does not decide how anyone is told. The application hands in
``EscalationPorts`` (today only ``events``), the same way the clock module's
ports are installed, and an event is written there in the CALLER's save: a port
adds or flushes, never commits, rolls back or opens a savepoint or a connection.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from dotmac_kernel.cache import TenantScope
from sqlalchemy.orm import Session

RAISED_EVENT = "operational_escalations.escalation_raised.v1"
ACKNOWLEDGED_EVENT = "operational_escalations.escalation_acknowledged.v1"
RESOLVED_EVENT = "operational_escalations.escalation_resolved.v1"
CANCELLED_EVENT = "operational_escalations.escalation_cancelled.v1"
EVENT_TYPES = (RAISED_EVENT, ACKNOWLEDGED_EVENT, RESOLVED_EVENT, CANCELLED_EVENT)


@dataclass(frozen=True, slots=True)
class EscalationNotice:
    """One event for the application's bus. Ids and codes only: whoever sends
    the message writes its title, text and link when it sends."""

    event_type: str
    payload: Mapping[str, object]


@runtime_checkable
class EventPort(Protocol):
    def emit(
        self, db: Session, scope: TenantScope, event: EscalationNotice
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class EscalationPorts:
    events: EventPort

    def __post_init__(self) -> None:
        if not isinstance(self.events, EventPort):
            raise TypeError("EscalationPorts.events must implement EventPort")


class EscalationPortsNotInstalled(RuntimeError):
    """The application did not install its ports before using the module."""


_PORTS: EscalationPorts | None = None


def install_escalation_ports(ports: EscalationPorts) -> None:
    global _PORTS
    if not isinstance(ports, EscalationPorts):
        raise TypeError("install an EscalationPorts bundle")
    _PORTS = ports


def default_escalation_ports(ports: EscalationPorts) -> None:
    """``ports``, where nothing else has installed any: what a link brings and
    an application may give otherwise."""
    if _PORTS is None:
        install_escalation_ports(ports)


def clear_escalation_ports() -> None:
    global _PORTS
    _PORTS = None


def escalation_ports() -> EscalationPorts:
    if _PORTS is None:
        raise EscalationPortsNotInstalled(
            "the ports are not installed; call install_escalation_ports() when "
            "the application is composed"
        )
    return _PORTS


__all__ = [
    "ACKNOWLEDGED_EVENT",
    "CANCELLED_EVENT",
    "EVENT_TYPES",
    "RAISED_EVENT",
    "RESOLVED_EVENT",
    "EscalationNotice",
    "EscalationPorts",
    "EscalationPortsNotInstalled",
    "EventPort",
    "clear_escalation_ports",
    "default_escalation_ports",
    "escalation_ports",
    "install_escalation_ports",
]
