"""Typed commands and closed lifecycle vocabulary for durable assets."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID


class AssetState(StrEnum):
    REGISTERED = "registered"
    IN_SERVICE = "in_service"
    IN_STORE = "in_store"
    FAULTY = "faulty"
    UNDER_REPAIR = "under_repair"
    OUT_OF_SERVICE = "out_of_service"
    RETIRED = "retired"
    DISPOSED = "disposed"


class AssetCondition(StrEnum):
    NEW = "new"
    GOOD = "good"
    FAIR = "fair"
    POOR = "poor"
    DAMAGED = "damaged"


class AssignmentStatus(StrEnum):
    ACTIVE = "active"
    RETURNED = "returned"
    TRANSFERRED = "transferred"
    LOST = "lost"


class MaintenanceKind(StrEnum):
    PREVENTIVE = "preventive"
    CORRECTIVE = "corrective"
    INSPECTION = "inspection"
    OTHER = "other"


class MaintenanceStatus(StrEnum):
    SCHEDULED = "scheduled"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class DisposalMethod(StrEnum):
    SALE = "sale"
    SCRAP = "scrap"
    DONATION = "donation"
    THEFT = "theft"
    INSURANCE = "insurance"
    TRADE_IN = "trade_in"
    TRANSFER = "transfer"


class DisposalStatus(StrEnum):
    REQUESTED = "requested"
    APPROVED = "approved"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    BOOKED = "booked"
    REVERSED = "reversed"


@dataclass(frozen=True, slots=True)
class BoughtAsset:
    """What a goods receipt or a supplier's bill hands over for one asset.

    ``bought_ref`` names the line that bought it, so the same line never makes
    two assets. The bill books the cost; nothing is booked here."""

    bought_ref: str
    code: str
    name: str
    category_id: UUID
    #: None: made again without a cost, as it was before it went back.
    cost: Decimal | None
    currency: str
    acquired_on: date
    supplier_ref: str | None = None
    actor_id: UUID | None = None
    serial_number: str | None = None


class AnotherPrice(StrEnum):
    """What happens to a later bill's difference on an asset already in use."""

    COST = "cost"
    EXPENSE = "expense"


@dataclass(frozen=True, slots=True)
class AssetCreate:
    code: str
    name: str
    kind: str
    description: str | None = None
    serial_number: str | None = None
    tag: str | None = None
    manufacturer: str | None = None
    model: str | None = None
    acquired_on: date | None = None
    location_id: UUID | None = None
    condition: AssetCondition = AssetCondition.GOOD
    source_ref: str | None = None
    actor_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class AssetSnapshot:
    id: UUID
    tenant_id: UUID
    code: str
    name: str
    kind: str
    description: str | None
    serial_number: str | None
    tag: str | None
    manufacturer: str | None
    model: str | None
    acquired_on: date | None
    state: AssetState
    condition: AssetCondition
    location_id: UUID | None
    source_ref: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class AssignmentCreate:
    asset_id: UUID
    custodian_id: UUID
    starts_on: date
    expected_return_on: date | None = None
    condition_on_issue: AssetCondition | None = None
    location_id: UUID | None = None
    notes: str | None = None
    actor_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class AssignmentEnd:
    assignment_id: UUID
    expected: AssignmentStatus
    requested: AssignmentStatus
    ended_on: date
    condition_on_return: AssetCondition | None = None
    notes: str | None = None
    actor_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class AssignmentTransfer:
    assignment_id: UUID
    new_custodian_id: UUID
    transferred_on: date
    expected: AssignmentStatus = AssignmentStatus.ACTIVE
    expected_return_on: date | None = None
    condition_on_issue: AssetCondition | None = None
    new_location_id: UUID | None = None
    notes: str | None = None
    actor_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class MaintenanceSchedule:
    asset_id: UUID
    kind: MaintenanceKind
    summary: str
    scheduled_for: date
    description: str | None = None
    provider_ref: str | None = None
    actor_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class MaintenanceComplete:
    maintenance_id: UUID
    expected: MaintenanceStatus
    completed_on: date
    work_performed: str
    next_due_on: date | None = None
    return_to_service: bool = True
    notes: str | None = None
    actor_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class MaintenanceCancel:
    maintenance_id: UUID
    expected: MaintenanceStatus
    reason: str
    actor_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class DisposalRequest:
    asset_id: UUID
    method: DisposalMethod
    requested_on: date
    reason: str
    recipient_ref: str | None = None
    external_authorization_ref: str | None = None
    notes: str | None = None
    #: What comes in and what selling costs, in the asset's currency, and the
    #: account that receives it: the bank, or what we are owed.
    proceeds: Decimal = Decimal(0)
    selling_costs: Decimal = Decimal(0)
    money_account_id: UUID | None = None
    invoice_ref: str | None = None


__all__ = [
    "BoughtAsset",
    "AssetCondition",
    "AssetCreate",
    "AssetSnapshot",
    "AssetState",
    "AssignmentCreate",
    "AssignmentEnd",
    "AssignmentStatus",
    "AssignmentTransfer",
    "DisposalMethod",
    "DisposalRequest",
    "DisposalStatus",
    "MaintenanceComplete",
    "MaintenanceCancel",
    "MaintenanceKind",
    "MaintenanceSchedule",
    "MaintenanceStatus",
]
