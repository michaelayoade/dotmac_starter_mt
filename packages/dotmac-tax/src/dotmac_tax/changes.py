"""Changing a published rate from a date, and saying what something is for tax.

Each by the service's own function: what was published stays as it was.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from dotmac_kernel.audit_record import person_asking
from dotmac_kernel.exceptions import ConflictError, NotFoundError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import Money, currency
from sqlalchemy import func, select

from dotmac_tax import service
from dotmac_tax.contracts import (
    TaxRuleInput,
    TaxRuleSupersessionInput,
    TaxSubjectClassificationInput,
)
from dotmac_tax.forms import refused
from dotmac_tax.models import (
    TaxCode,
    TaxJurisdiction,
    TaxRule,
    TaxSubjectClassification,
)


def _mine(ctx: ListContext, model: Any, record_id: Any, what: str) -> Any:
    row = ctx.db.get(model, UUID(str(record_id)))
    if row is None or row.tenant_id != ctx.tenant_id:
        raise NotFoundError(f"There is no such {what}.")
    return row


def _day(value: Any) -> date:
    try:
        return value if isinstance(value, date) else date.fromisoformat(str(value))
    except ValueError as exc:
        raise ConflictError("Give the day.", code="blocked") from exc


def change_rate(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    """A new rate from a day on, in place of this one."""
    old = _mine(ctx, TaxRule, record_id, "rate")
    code = _mine(ctx, TaxCode, old.tax_code_id, "tax")
    place = _mine(ctx, TaxJurisdiction, code.jurisdiction_id, "jurisdiction")
    start = _day(values.get("from"))
    why = str(values.get("why") or "").strip()
    said = str(values.get("value") or "").strip()
    try:
        number = Decimal(said)
    except InvalidOperation as exc:
        raise ConflictError("Give the new figure.", code="blocked") from exc
    if old.calculation_method not in ("percentage", "fixed"):
        raise ConflictError("Rates by bands are changed by import.", code="blocked")
    percentage = old.calculation_method == "percentage"
    version = old.version + 1

    def make() -> Any:
        replacement = TaxRuleInput(
            tax_code_id=code.id,
            version=version,
            effective_from=start,
            effective_to=old.effective_to,
            priority=old.priority,
            fact_kind=old.fact_kind,
            recognition_basis_code=old.recognition_basis_code,
            transaction_side=old.transaction_side,
            calculation_method=old.calculation_method,
            # a percentage is typed as on the page that publishes it
            rate=number if percentage else None,
            fixed_amount=None
            if percentage
            else Money.of(number, currency(place.currency_code)),
            inclusive=old.inclusive,
            recoverable_rate=old.recoverable_rate,
            party_category=old.party_category,
            supply_category=old.supply_category,
            place_code=old.place_code,
            treatment_code=old.treatment_code,
            calculation_sequence=old.calculation_sequence,
            calculation_base_code=old.calculation_base_code,
        )
        return service.supersede_tax_rule(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=TaxRuleSupersessionInput(
                predecessor_rule_id=old.id,
                predecessor_version=old.version,
                replacement=replacement,
                effective_from=start,
                actor_id=UUID(ctx.actor_id),
                published_by_ref=person_asking(ctx.db) or ctx.actor_id,
                reason=why,
                evidence_ref=why,
                source_ref=f"page:{old.id}",
                source_version=str(version),
            ),
            published_at=ctx.now,
        )

    refused(make)


def classify(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    """What a party, a supply or a place is for this tax, from a day on."""
    code = _mine(ctx, TaxCode, record_id, "tax")
    kind = str(values.get("subject_kind") or "")
    subject = str(values.get("subject") or "").strip()
    basis = str(values.get("basis") or "").strip()
    last = ctx.db.scalar(
        select(func.max(TaxSubjectClassification.version)).where(
            TaxSubjectClassification.tenant_id == ctx.tenant_id,
            TaxSubjectClassification.tax_code_id == code.id,
            TaxSubjectClassification.subject_kind == kind,
            TaxSubjectClassification.subject_ref == subject,
        )
    )
    version = (last or 0) + 1
    command = TaxSubjectClassificationInput(
        tax_code_id=code.id,
        subject_kind=kind,
        subject_ref=subject,
        category_code=str(values.get("category") or ""),
        version=version,
        effective_from=_day(values.get("from")),
        effective_to=None,
        basis_code=basis,
        evidence_ref=basis,
        published_by_ref=person_asking(ctx.db) or ctx.actor_id,
        source_ref=f"page:{code.id}:{kind}:{subject}"[:240],
        source_version=str(version),
    )
    refused(
        lambda: service.publish_tax_subject_classification(
            ctx.db, tenant_id=ctx.tenant_id, command=command, published_at=ctx.now
        )
    )


__all__ = ["change_rate", "classify"]
