"""Opening-fact admission evidence: frozen request and answer contracts (a19).

A read-only, total answer over V5 opening facts: how the fact was admitted
(``pre_seal``, ``post_seal`` or ``held_release``) as STORED on its posting
consequence, bound to the receipt, window, seal, hold admission and variances
that prove it. The reader itself is ``opening_fact_admission``; this module
holds only the shapes and the evidence digest.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from dotmac_kernel.cache import PlatformScope, Scope, TenantScope
from dotmac_kernel.fingerprints import fingerprint_of

from dotmac_billing.errors import BillingRuleViolation

EVIDENCE_DOMAIN = "billing.opening.fact_admission.v1"

Admission = Literal["pre_seal", "post_seal", "held_release"]
#: ``pristine_v2`` is the only route this version builds and reads.
#: ``with_activity_v1`` is reserved and always refused (never returned).
AdmissionRoute = Literal["pristine_v2", "with_activity_v1"]
SUPPORTED_ROUTES = frozenset({"pristine_v2"})
MAX_ADMISSION_PAGE = 500


def _invalid(message: str) -> BillingRuleViolation:
    return BillingRuleViolation("admission_request_invalid", message)


def _require_scope(scope: object) -> None:
    if not isinstance(scope, TenantScope | PlatformScope) or (
        isinstance(scope, TenantScope) and type(scope.tenant_id) is not UUID
    ):
        raise _invalid("an explicit scope is required")


@dataclass(frozen=True, slots=True)
class GetOpeningFactAdmissionV1:
    """One V5 fact, by identity and the digest the caller read from the index."""

    scope: Scope
    fact_id: UUID
    fact_version: Literal[5]
    fact_digest: str

    def __post_init__(self) -> None:
        _require_scope(self.scope)
        if type(self.fact_id) is not UUID:
            raise _invalid("fact_id must be a UUID")
        if type(self.fact_digest) is not str or not self.fact_digest:
            raise _invalid("fact_digest must be the index digest")


@dataclass(frozen=True, slots=True)
class OpeningFactAdmissionCursorV1:
    """Position in (account id, fact id) order; the next page starts after it."""

    billing_account_id: UUID
    fact_id: UUID

    def __post_init__(self) -> None:
        if type(self.billing_account_id) is not UUID or type(self.fact_id) is not UUID:
            raise _invalid("the cursor must name an account and a fact")


@dataclass(frozen=True, slots=True)
class ListOpeningFactAdmissionsV1:
    """Enumerate verified admissions of one window, ordered by account id.

    ``admission="held_release"`` lists only the held-release facts. A by-account
    lookup is ``billing_account_id`` with ``limit=1`` (the same function).
    """

    scope: Scope
    window_id: UUID
    admission: Literal["held_release"] | None = None
    after: OpeningFactAdmissionCursorV1 | None = None
    limit: int = 100
    billing_account_id: UUID | None = None

    def __post_init__(self) -> None:
        _require_scope(self.scope)
        if type(self.window_id) is not UUID:
            raise _invalid("window_id must be a UUID")
        if self.admission not in (None, "held_release"):
            raise _invalid("admission may only filter held_release")
        if self.after is not None and type(self.after) is not (
            OpeningFactAdmissionCursorV1
        ):
            raise BillingRuleViolation(
                "invalid_cursor", "the cursor must be a Billing admission cursor"
            )
        if (
            type(self.limit) is not int
            or isinstance(self.limit, bool)
            or not 1 <= self.limit <= MAX_ADMISSION_PAGE
        ):
            raise BillingRuleViolation(
                "invalid_limit", "page limit is outside the supported range"
            )
        if self.billing_account_id is not None and (
            type(self.billing_account_id) is not UUID
        ):
            raise _invalid("billing_account_id must be a UUID")


@dataclass(frozen=True, slots=True)
class OpeningFactAdmissionV1:
    """The verified admission evidence of one V5 opening fact (all-or-nothing)."""

    # tenant
    scope: Scope
    # fact
    fact_id: UUID
    fact_version: Literal[5]
    fact_digest: str
    effect_kind: Literal["opening_account_imported"]
    posting_group_id: UUID
    committed_at: datetime
    # account
    billing_account_id: UUID
    # window
    window_id: UUID
    manifest_fingerprint: str
    seal_population_digest: str | None  # None only for pre_seal
    # classification: the STORED consequence value, never recomputed from time
    admission: Admission
    on_sealed_hold_list: bool
    # receipt
    receipt_id: UUID
    receipt_kind: Literal["import"]
    request_identity: str
    request_digest: str
    currency: str
    total_residual_minor: int
    total_receivable_minor: int
    # hold admission (held_release only)
    admission_id: UUID | None
    admission_route: AdmissionRoute | None
    import_command_digest: str | None
    content_digest: str | None
    disposition_ref: str | None
    disposition_digest: str | None
    dual_control: Literal["on", "off"] | None
    recorded_at: datetime | None
    # route extension (None for pristine_v2; reserved for with_activity_v1)
    watermark_digest: str | None
    classification_digest: str | None
    # variances of the receipt, any basis, and the V6 facts of those variances
    variance_ids: tuple[UUID, ...]
    variance_fact_ids: tuple[UUID, ...]
    # business date
    occurred_at: datetime
    economic_cutoff: datetime
    # partition
    source_account_key: str
    # seal of the answer
    evidence_digest: str

    def __post_init__(self) -> None:
        held = self.admission == "held_release"
        hold_fields = (
            self.admission_id,
            self.admission_route,
            self.import_command_digest,
            self.content_digest,
            self.disposition_ref,
            self.disposition_digest,
            self.dual_control,
            self.recorded_at,
        )
        if (
            self.admission not in ("pre_seal", "post_seal", "held_release")
            or self.fact_version != 5
            or any((value is not None) != held for value in hold_fields)
            or (self.seal_population_digest is None) != (self.admission == "pre_seal")
            or (held and not self.on_sealed_hold_list)
            or (not held and self.on_sealed_hold_list)
            or self.admission_route not in (None, "pristine_v2")
            or (self.admission_route is None) == held
            or (self.watermark_digest is None) != (self.classification_digest is None)
            or (self.watermark_digest is not None and self.admission_route is None)
            or (
                self.watermark_digest is not None
                and self.admission_route == "pristine_v2"
            )
        ):
            raise BillingRuleViolation(
                "admission_evidence_conflict",
                "opening fact admission fields disagree",
            )


@dataclass(frozen=True, slots=True)
class OpeningFactAdmissionPageV1:
    """One page of verified admissions; ``next_after`` is None on the last page."""

    items: tuple[OpeningFactAdmissionV1, ...]
    next_after: OpeningFactAdmissionCursorV1 | None


def _wire(value: Any) -> Any:
    if isinstance(value, TenantScope):
        return {"kind": "tenant", "id": str(value.tenant_id)}
    if isinstance(value, PlatformScope):
        return {"kind": "platform", "id": "platform"}
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, tuple):
        return [_wire(item) for item in value]
    return value


def opening_fact_admission_evidence_digest(admission: OpeningFactAdmissionV1) -> str:
    """Canonical fingerprint of every field except ``evidence_digest`` itself."""
    return evidence_digest_of(
        {
            field.name: getattr(admission, field.name)
            for field in fields(admission)
            if field.name != "evidence_digest"
        }
    )


def evidence_digest_of(values: dict[str, Any]) -> str:
    """The digest of the answer fields (``values`` excludes ``evidence_digest``)."""
    return fingerprint_of(
        {
            "domain": EVIDENCE_DOMAIN,
            "admission": {name: _wire(value) for name, value in values.items()},
        }
    )


__all__ = [
    "EVIDENCE_DOMAIN",
    "MAX_ADMISSION_PAGE",
    "SUPPORTED_ROUTES",
    "GetOpeningFactAdmissionV1",
    "ListOpeningFactAdmissionsV1",
    "OpeningFactAdmissionCursorV1",
    "OpeningFactAdmissionPageV1",
    "OpeningFactAdmissionV1",
    "evidence_digest_of",
    "opening_fact_admission_evidence_digest",
]
