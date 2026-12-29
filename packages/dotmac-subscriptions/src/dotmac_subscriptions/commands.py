"""Typed assembly-called inputs; no product models or primitive payload bags."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from dotmac_kernel.cache import Scope
from sqlalchemy.orm import Session

from dotmac_subscriptions.cadence import BillingCadence
from dotmac_subscriptions.contracts import (
    CommercialEntitlementProjectionV1,
    NonCashGrantOutputV1,
    RatedObligationOutputV1,
)
from dotmac_subscriptions.lifecycle import (
    BillingArrangementDecisionStatus,
    BillingArrangementStatus,
    BillingTreatment,
    OccurrenceValidityHold,
    OccurrenceValidityOutcome,
)
from dotmac_subscriptions.values import ExactAmount


@dataclass(frozen=True, slots=True)
class OfferPriceInput:
    price_key: str
    charge_model_code: str
    unit_price: ExactAmount
    quantity: Decimal


class OfferPricingMode(StrEnum):
    """Whether catalogue price evidence is mandatory or contract-owned."""

    catalog_price = "catalog_price"
    contract_price = "contract_price"


@dataclass(frozen=True, slots=True)
class PublishOfferVersionCommand:
    scope: Scope
    offer_id: UUID | None
    offer_code: str
    offer_name: str
    charge_model_code: str
    pricing_mode: OfferPricingMode
    version: int
    prices: tuple[OfferPriceInput, ...]
    effective_from: datetime
    effective_until: datetime | None
    source_code: str
    source_id: UUID
    source_version: int
    command_id: UUID


@dataclass(frozen=True, slots=True)
class WithdrawOfferVersionCommand:
    scope: Scope
    offer_version_id: UUID
    reason: str
    command_id: UUID
    withdrawn_at: datetime


@dataclass(frozen=True, slots=True)
class ContractLineInput:
    contract_line_key: UUID | None
    charge_model_code: str
    source_code: str
    source_id: UUID
    source_version: int
    description: str
    product_link_ref: str
    quantity: Decimal
    unit_price: ExactAmount
    offer_version_id: UUID
    offer_version: int
    entitlement_codes: tuple[str, ...] = ()
    #: Names the published ``OfferVersionPrice`` a ``catalog_price`` offer
    #: version's line copies. Required for a catalog-priced offer version and
    #: refused for a contract-priced one (the line is then the only price).
    price_key: str | None = None
    #: ``PriceSource``: an agreed or carried-over price is for a contract-priced
    #: offer version; a catalogue-priced line is always the plan's.
    price_source: str = "plan_version"
    #: The plan's VAT category ("exempt" is said) and whether the price holds it.
    #: A line without both is never charged.
    tax_category: str | None = None
    price_includes_tax: bool | None = None
    #: Off each billing period's price; ``discount_periods`` empty: always.
    discount_amount: Decimal = Decimal(0)
    discount_periods: int | None = None
    #: The last day a period may begin and still take the discount.
    discount_until: date | None = None
    #: The discount in percent, when said so; the amount stands beside it.
    discount_percent: Decimal | None = None
    #: On top of the service: its waiting never stops the service.
    add_on: bool = False


@dataclass(frozen=True, slots=True)
class RecordSubscriptionContractVersionCommand:
    scope: Scope
    contract_id: UUID | None
    source_code: str
    source_id: UUID
    source_version: int
    starts_at: datetime
    ends_at: datetime | None
    currency: str
    cadence: BillingCadence
    lines: tuple[ContractLineInput, ...]
    actor: str
    reason: str
    recorded_at: datetime
    command_id: UUID
    correlation_id: UUID
    idempotency_key: str


@dataclass(frozen=True, slots=True)
class EndContractVersionCommand:
    scope: Scope
    contract_version_id: UUID
    ended_at: datetime
    actor: str
    reason: str
    command_id: UUID


@dataclass(frozen=True, slots=True)
class GenerateRecurringChargeCommand:
    scope: Scope
    contract_version_id: UUID
    contract_line_key: UUID
    period_index: int
    generation: int
    emitted_at: datetime
    command_id: UUID
    correlation_id: UUID
    coverage: tuple[datetime, datetime] | None = None
    corrects_occurrence_id: UUID | None = None
    #: Hold a capped or prepaid renewal at ``pending_validity``: the occurrence
    #: is stored and blocks its coverage but stages no rated output until the
    #: owner's evidence resolves it (``resolve_occurrence_validity``).
    validity_hold: OccurrenceValidityHold | None = None


@dataclass(frozen=True, slots=True)
class ApprovalPolicySnapshot:
    """The approval horizon the PRODUCT resolved, snapshotted as evidence.

    The module never reads a product setting to find this (ADR-0009/0011): the
    adopter resolves its own registered horizon and hands the exact value in,
    and the arrangement keeps it, so shortening the policy later cannot
    retroactively invalidate why an existing approval satisfied it.
    """

    policy_ref: str
    policy_version: str
    maximum_days: int


@dataclass(frozen=True, slots=True)
class PreviewBillingArrangementCommand:
    scope: Scope
    contract_line_key: UUID
    treatment: BillingTreatment
    reason_code: str
    reason: str
    starts_at: datetime
    ends_at: datetime | None
    approval_policy: ApprovalPolicySnapshot
    sponsor_reference: str | None
    cost_center: str | None
    evaluated_at: datetime


@dataclass(frozen=True, slots=True)
class BillingArrangementPreview:
    scope: Scope
    contract_id: UUID
    contract_line_key: UUID
    authorized_contract_version_id: UUID
    authorized_offer_version_id: UUID
    treatment: BillingTreatment
    reason_code: str
    reason: str
    starts_at: datetime
    ends_at: datetime
    approval_policy: ApprovalPolicySnapshot
    maximum_recurring_amount: ExactAmount
    service_interval_unit: str
    service_interval_count: int
    sponsor_reference: str | None
    cost_center: str | None
    evaluated_at: datetime
    fingerprint: str


@dataclass(frozen=True, slots=True)
class ApproveBillingArrangementCommand:
    scope: Scope
    contract_line_key: UUID
    treatment: BillingTreatment
    reason_code: str
    reason: str
    starts_at: datetime
    ends_at: datetime | None
    approval_policy: ApprovalPolicySnapshot
    sponsor_reference: str | None
    cost_center: str | None
    approved_by: str
    approved_at: datetime
    preview_evaluated_at: datetime
    preview_fingerprint: str
    command_id: UUID
    correlation_id: UUID
    idempotency_key: str


@dataclass(frozen=True, slots=True)
class RevokeBillingArrangementCommand:
    scope: Scope
    arrangement_id: UUID
    reason: str
    revoked_by: str
    revoked_at: datetime
    command_id: UUID
    correlation_id: UUID
    idempotency_key: str


@dataclass(frozen=True, slots=True)
class BillingArrangementResult:
    arrangement_id: UUID
    contract_id: UUID
    contract_line_key: UUID
    treatment: BillingTreatment
    status: BillingArrangementStatus
    starts_at: datetime
    ends_at: datetime
    maximum_recurring_amount: ExactAmount
    replayed: bool


@dataclass(frozen=True, slots=True)
class BillingArrangementDecision:
    """One customer-billing answer for one contract line at one moment."""

    scope: Scope
    contract_id: UUID | None
    contract_line_key: UUID
    status: BillingArrangementDecisionStatus
    treatment: BillingTreatment | None = None
    arrangement_id: UUID | None = None
    authorized_contract_version_id: UUID | None = None
    reason_code: str | None = None
    reason: str | None = None
    starts_at: datetime | None = None
    ends_at: datetime | None = None
    maximum_recurring_amount: ExactAmount | None = None
    contracted_amount: ExactAmount | None = None
    drift_reason: str | None = None

    @property
    def suppress_customer_billing(self) -> bool:
        return self.status is not BillingArrangementDecisionStatus.standard

    @property
    def grantable(self) -> bool:
        return self.status is BillingArrangementDecisionStatus.effective


@dataclass(frozen=True, slots=True)
class RecordNonCashGrantCommand:
    scope: Scope
    arrangement_id: UUID
    recurring_occurrence_id: UUID
    foregone_amount: ExactAmount | None
    actor: str
    recorded_at: datetime
    command_id: UUID
    correlation_id: UUID


@dataclass(frozen=True, slots=True)
class NonCashGrantResult:
    grant_id: UUID
    arrangement_id: UUID
    contract_line_key: UUID
    recurring_occurrence_id: UUID
    replayed: bool
    staged_output: NonCashGrantOutputV1


@dataclass(frozen=True, slots=True)
class PublishOfferVersionResult:
    offer_id: UUID
    offer_version_id: UUID
    was_duplicate: bool


@dataclass(frozen=True, slots=True)
class ContractVersionResult:
    contract_id: UUID
    version_id: UUID
    version: int
    line_keys: tuple[UUID, ...]
    staged_entitlement_outputs: tuple[CommercialEntitlementProjectionV1, ...]
    replayed: bool


@dataclass(frozen=True, slots=True)
class EndContractVersionResult:
    staged_entitlement_outputs: tuple[CommercialEntitlementProjectionV1, ...]
    replayed: bool


@dataclass(frozen=True, slots=True)
class OccurrenceResult:
    occurrence_id: UUID
    replayed: bool
    #: ``None`` while the occurrence is held at ``pending_validity``.
    staged_output: RatedObligationOutputV1 | None


@dataclass(frozen=True, slots=True)
class ResolveOccurrenceValidityCommand:
    """The owner's evidence about one held occurrence.

    ``owner_code`` names the module or product that owns the cap or the
    prepayment and ``evidence_ref`` is that owner's own identifier for the
    evidence. Subscriptions records both and interprets neither: it holds no
    cap, balance or tax logic.  The resolution instant is stamped by the
    database clock, never supplied by the caller.
    """

    scope: Scope
    occurrence_id: UUID
    outcome: OccurrenceValidityOutcome
    owner_code: str
    evidence_ref: UUID
    command_id: UUID
    correlation_id: UUID
    idempotency_key: str
    #: Who resolved it, recorded on the occurrence beside the owner's evidence.
    actor_ref: str


@dataclass(frozen=True, slots=True)
class OccurrenceValidityResult:
    occurrence_id: UUID
    outcome: OccurrenceValidityOutcome
    replayed: bool
    #: The rated output, staged now. ``None`` when the owner rejected the hold.
    staged_output: RatedObligationOutputV1 | None


@dataclass(frozen=True, slots=True)
class TimerScheduleResult:
    generation: int
    due_at: datetime


@dataclass(frozen=True, slots=True)
class TimerCancelResult:
    canceled: bool


@dataclass(frozen=True, slots=True)
class OwnerEvidenceVerdict:
    """The owner's own answer about one evidence reference."""

    verified: bool


class OwnerEvidencePort(Protocol):
    """Assembly adapter over the module that owns the cap or the prepayment.

    Called inside the locked resolution so the evidence is checked against the
    owner, not trusted from the caller.  Subscriptions does not interpret it.
    """

    def verify(
        self,
        db: Session,
        *,
        scope: Scope,
        owner_code: str,
        evidence_ref: UUID,
        occurrence_id: UUID,
        hold_reason: str,
        confirmed: bool,
    ) -> OwnerEvidenceVerdict: ...


class DurableTimerPort(Protocol):
    """Assembly adapter over the independently owned timer module."""

    def schedule(
        self,
        db: Session,
        *,
        scope: Scope,
        contract_line_key: UUID,
        due_at: datetime,
        recorded_at: datetime,
    ) -> TimerScheduleResult: ...

    def cancel(
        self,
        db: Session,
        *,
        scope: Scope,
        contract_line_key: UUID,
        recorded_at: datetime,
    ) -> TimerCancelResult: ...


__all__ = [
    "ApprovalPolicySnapshot",
    "ApproveBillingArrangementCommand",
    "BillingArrangementDecision",
    "BillingArrangementPreview",
    "BillingArrangementResult",
    "ContractLineInput",
    "ContractVersionResult",
    "DurableTimerPort",
    "EndContractVersionCommand",
    "EndContractVersionResult",
    "GenerateRecurringChargeCommand",
    "NonCashGrantResult",
    "OccurrenceResult",
    "OfferPriceInput",
    "OfferPricingMode",
    "OwnerEvidencePort",
    "OwnerEvidenceVerdict",
    "PreviewBillingArrangementCommand",
    "PublishOfferVersionCommand",
    "PublishOfferVersionResult",
    "RecordNonCashGrantCommand",
    "RecordSubscriptionContractVersionCommand",
    "RevokeBillingArrangementCommand",
    "TimerCancelResult",
    "TimerScheduleResult",
    "WithdrawOfferVersionCommand",
]
