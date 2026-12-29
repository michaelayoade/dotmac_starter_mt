"""The two planes of a connection: an organisation's and the platform's.

There is one set of functions. ``PLATFORM`` as a ``tenant_id`` means the
deployment's own connections, whose rows carry no organisation; any other value
is an organisation, whose rows live in the ``tenant_`` tables under row
security. A function given a row takes the plane from the row, so the two
cannot be mixed by a caller.
"""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from dotmac_integration.models import (
    CapabilityBinding,
    ConnectorConfigRevision,
    ConnectorInstallation,
    ConnectorSecret,
    DeliveryAttempt,
    InboxReceipt,
    PollingCheckpoint,
    TenantCapabilityBinding,
    TenantConnectorConfigRevision,
    TenantConnectorInstallation,
    TenantConnectorSecret,
    TenantDeliveryAttempt,
    TenantInboxReceipt,
    TenantPollingCheckpoint,
)

#: Stands where an organisation's id would, for the deployment's own work.
PLATFORM: Final = UUID(int=0)

Installation = ConnectorInstallation | TenantConnectorInstallation
Revision = ConnectorConfigRevision | TenantConnectorConfigRevision
Binding = CapabilityBinding | TenantCapabilityBinding
Receipt = InboxReceipt | TenantInboxReceipt
Delivery = DeliveryAttempt | TenantDeliveryAttempt
Checkpoint = PollingCheckpoint | TenantPollingCheckpoint

_PLATFORM_ROWS = (
    ConnectorInstallation,
    ConnectorConfigRevision,
    CapabilityBinding,
    ConnectorSecret,
    InboxReceipt,
    DeliveryAttempt,
    PollingCheckpoint,
)
_ORGANISATION_ROWS = (
    TenantConnectorInstallation,
    TenantConnectorConfigRevision,
    TenantCapabilityBinding,
    TenantConnectorSecret,
    TenantInboxReceipt,
    TenantDeliveryAttempt,
    TenantPollingCheckpoint,
)


def scope_of(row: object) -> UUID:
    """Whose row this is. A row of neither side is refused, never guessed."""
    if isinstance(row, _PLATFORM_ROWS):
        return PLATFORM
    if not isinstance(row, _ORGANISATION_ROWS):
        raise TypeError(f"{type(row).__name__} is not a row of either side")
    if row.tenant_id is None or row.tenant_id == PLATFORM:
        raise ValueError("an organisation's row without its organisation")
    return row.tenant_id


def installations(tenant_id: UUID) -> Any:
    return (
        ConnectorInstallation if tenant_id == PLATFORM else TenantConnectorInstallation
    )


def revisions(tenant_id: UUID) -> Any:
    return (
        ConnectorConfigRevision
        if tenant_id == PLATFORM
        else TenantConnectorConfigRevision
    )


def bindings(tenant_id: UUID) -> Any:
    return CapabilityBinding if tenant_id == PLATFORM else TenantCapabilityBinding


def secrets_of(tenant_id: UUID) -> Any:
    return ConnectorSecret if tenant_id == PLATFORM else TenantConnectorSecret


def receipts(tenant_id: UUID) -> Any:
    return InboxReceipt if tenant_id == PLATFORM else TenantInboxReceipt


def deliveries(tenant_id: UUID) -> Any:
    return DeliveryAttempt if tenant_id == PLATFORM else TenantDeliveryAttempt


def checkpoints(tenant_id: UUID) -> Any:
    return PollingCheckpoint if tenant_id == PLATFORM else TenantPollingCheckpoint


def owner(tenant_id: UUID) -> dict[str, UUID]:
    """The column a new row of this plane carries."""
    if tenant_id is None:
        raise ValueError("say whose connection this is, or PLATFORM")
    return {} if tenant_id == PLATFORM else {"tenant_id": tenant_id}


__all__ = [
    "PLATFORM",
    "Binding",
    "Checkpoint",
    "Delivery",
    "Installation",
    "Receipt",
    "Revision",
    "bindings",
    "checkpoints",
    "deliveries",
    "installations",
    "receipts",
    "owner",
    "revisions",
    "scope_of",
    "secrets_of",
]
