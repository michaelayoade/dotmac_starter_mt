"""Nothing is sent to equipment unless its owner says it may, at that moment.

A change to a router, an OLT, a configuration server or a sign-in server is a
provision operation, and every one of them passes ``why_not`` twice: as it is
queued and as the engine is about to call the connector. A capability no gate
answers for is refused, so a new kind of send is off until somebody says who
decides it.

``require_gated`` is the same rule at start: an application that declares a
capability an installed connector carries out, and no gate for it, does not
start.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from dotmac_kernel.contributions import (
    Absence,
    Ask,
    ContributionError,
    ExtensionPoint,
    active_contributions,
)
from sqlalchemy.orm import Session

from dotmac_integration.capability_registry import (
    CapabilityRegistryError,
    CapabilityRegistryNotInstalled,
    capability_registry,
)
from dotmac_integration.connector_source import connector_registry
from dotmac_integration.discovery import ConnectorRegistry
from dotmac_integration.spi import ConnectorMode

GATE_POINT = "integration.send_gates"
NO_GATE = "not sent: nothing decides whether this may be sent"
FAILED = "not sent: whether this may be sent could not be asked"


#: What any gate ever built here answers for, a switched-off module's too: it is
#: refused as it is sent, and doesn't stop the application from starting.
_ANSWERED: set[str] = set()
#: Those it says only read, the same way.
_READS: set[str] = set()


class UngatedSend(CapabilityRegistryError):
    """A capability that sends to equipment with no gate to say it may."""


@dataclass(frozen=True)
class SendGate:
    code: str
    capabilities: tuple[str, ...]
    #: ``(db, tenant_id, connection, capability_id, command_id) -> str``:
    #: why it may not be sent, or "".
    why_not: Callable[[Session, UUID, str, str, str], str]
    #: The other capabilities of the same owner: each changes nothing. One that
    #: is in neither list stops the application from starting.
    reads: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _ANSWERED.update(self.capabilities)
        _READS.update(self.reads)


def _gates(entries: tuple[object, ...] | None = None) -> list[SendGate]:
    if entries is None:
        try:
            entries = active_contributions(GATE_POINT)
        except ContributionError:
            return []
    return [entry for entry in entries if isinstance(entry, SendGate)]


def why_not(
    db: Session,
    tenant_id: UUID,
    connection: str,
    capability_id: str,
    command_id: str,
) -> str:
    gates = [g for g in _gates() if capability_id in g.capabilities]
    if not gates:
        return NO_GATE
    for gate in gates:
        try:
            said = gate.why_not(db, tenant_id, connection, capability_id, command_id)
        except Exception:  # unanswered is refused
            return FAILED
        if said:
            return said
    return ""


def require_gated(
    entries: tuple[object, ...] | None = None,
    connectors: ConnectorRegistry | None = None,
) -> None:
    try:
        registry = capability_registry()
    except CapabilityRegistryNotInstalled:
        return
    declared = registry.declared_ids
    gated = _ANSWERED | {c for gate in _gates(entries) for c in gate.capabilities}
    reads = _READS | {c for gate in _gates(entries) for c in gate.reads}
    # whoever owns a gated capability owns equipment: all of theirs are said
    owners = {registry.get(c).owner.module for c in gated & declared}
    found = connectors or connector_registry()
    unsaid: set[str] = set()
    ungated: set[str] = set()
    past_the_gate: set[str] = set()
    for plugin in found.plugins:
        for capability in plugin.manifest.capabilities:
            name = capability.capability_id
            if name not in declared:
                continue
            # a declaration with no modes is served by all the plugin's modes
            modes = set(capability.modes or getattr(plugin, "modes", ()))
            if ConnectorMode.PROVISION in modes and name not in gated:
                ungated.add(name)
            # the gate is asked on provisioning only, so a change to equipment
            # (a gated capability, or one that takes a named operation) is
            # carried out no other way
            schema = registry.get(name).command_schema or {}
            changes = name in gated or "operation" in schema.get("required", ())
            if changes and modes - {ConnectorMode.PROVISION}:
                past_the_gate.add(name)
            elif not changes and name not in reads:
                if registry.get(name).owner.module in owners:
                    unsaid.add(name)
    if ungated:
        raise UngatedSend(
            f"sends to equipment with no gate: {', '.join(sorted(ungated))}"
        )
    if past_the_gate:
        raise UngatedSend(
            "writes to equipment other than by provisioning: "
            f"{', '.join(sorted(past_the_gate))}"
        )
    if unsaid:
        raise UngatedSend(
            "of equipment, and said neither to change it (a gate) nor only to "
            f"read: {', '.join(sorted(unsaid))}"
        )


#: A gate is a guard: it is asked while its module is off too, and then says
#: what still may go.
SEND_GATE_EXTENSION_POINT = ExtensionPoint(
    GATE_POINT,
    SendGate,
    absent=Absence.STILL_ASKED,
    on_install=require_gated,
    # a fault is a refusal (`why_not` above): nothing is sent
    asks=(
        Ask("why_not", when="save", shown="asker:integration.connector_installation"),
    ),
)
