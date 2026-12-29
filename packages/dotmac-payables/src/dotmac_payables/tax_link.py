"""Payables with Tax: the register, its rates and what is withheld. Runs exactly
when both run. Tax's rules stay Tax's."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.money import Money
from dotmac_tax import (
    HELD_POINT,
    ChargedTax,
    HeldTax,
    ListTaxJurisdictionsV1,
    ListTaxRuleHistoryV1,
    TaxConflict,
    TaxFact,
    TaxRuleViolation,
    charged_standing,
    count_charged_again,
    deductible,
    determine_tax_set,
    held_unfiled_day,
    hold_periods,
    list_tax_jurisdictions,
    list_tax_rule_history,
    record_charged,
    take_back_charged,
    take_back_charged_part,
    take_back_withheld,
)
from sqlalchemy.orm import Session

from dotmac_payables.held_tax import HeldPurchaseTax
from dotmac_payables.with_tax import (
    TAX,
    ChargedLine,
    PaidOn,
    Place,
    Registered,
    TaxRefused,
)


@contextmanager
def _said() -> Iterator[None]:
    """A refusal of tax in words becomes payables' own; a fault of tax, whose
    text nobody may see, goes on as it is."""
    try:
        yield
    except (TaxRuleViolation, TaxConflict) as refused:
        if not isinstance(refused, ConflictError):
            raise
        raise TaxRefused(
            *refused.args, code=refused.code, refusal=refused.refusal
        ) from refused


class _Tax:
    """``payables.tax``."""

    def usual_rate(
        self, db: Session, *, tenant_id: UUID, tax_code_id: UUID, on: date
    ) -> Decimal | None:
        found: list[Decimal] = []
        cursor = None
        while True:
            with _said():
                page = list_tax_rule_history(
                    db,
                    tenant_id=tenant_id,
                    request=ListTaxRuleHistoryV1(
                        tax_code_id=tax_code_id, cursor=cursor
                    ),
                )
            for entry in page.items:
                rule, over = entry.rule, entry.supersession
                if (
                    rule.transaction_side == "input"
                    and rule.calculation_method == "percentage"
                    and not rule.inclusive
                    and rule.rate is not None
                    and rule.effective_from <= on
                    and (rule.effective_to is None or on <= rule.effective_to)
                    and (over is None or on < over.effective_from)
                ):
                    found.append(rule.rate)
            cursor = page.next_cursor
            if cursor is None:
                return found[0] if len(found) == 1 else None

    def deductible(
        self, db: Session, *, tenant_id: UUID, tax_code_id: UUID, day: date, tax: Money
    ) -> Money:
        with _said():
            return deductible(
                db, tenant_id=tenant_id, tax_code_id=tax_code_id, day=day, tax=tax
            )

    def record(
        self, db: Session, *, tenant_id: UUID, charged: ChargedLine, now: datetime
    ) -> Money:
        with _said():
            return record_charged(
                db,
                tenant_id=tenant_id,
                charged=ChargedTax(
                    source_ref=charged.source_ref,
                    tax_code_id=charged.tax_code_id,
                    day=charged.day,
                    base=charged.base,
                    tax=charged.tax,
                    evidence_ref=charged.evidence_ref,
                    counterparty_ref=charged.counterparty_ref,
                    rate_day=charged.rate_day,
                    accepted=charged.accepted,
                ),
                now=now,
            )

    def take_back(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        source_ref: str,
        day: date,
        now: datetime,
        once_ref: str = "",
    ) -> None:
        with _said():
            take_back_charged(
                db,
                tenant_id=tenant_id,
                source_ref=source_ref,
                day=day,
                now=now,
                once_ref=once_ref,
            )

    def take_back_part(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        source_ref: str,
        once_ref: str,
        day: date,
        base: Money,
        tax: Money,
        now: datetime,
    ) -> Money:
        with _said():
            return take_back_charged_part(
                db,
                tenant_id=tenant_id,
                source_ref=source_ref,
                once_ref=once_ref,
                day=day,
                base=base,
                tax=tax,
                now=now,
            )

    def count_again(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        source_ref: str,
        once_ref: str,
        day: date,
        now: datetime,
        was_unpaid: bool = False,
    ) -> None:
        with _said():
            count_charged_again(
                db,
                tenant_id=tenant_id,
                source_ref=source_ref,
                once_ref=once_ref,
                day=day,
                now=now,
                was_unpaid=was_unpaid,
            )

    def registered(
        self, db: Session, *, tenant_id: UUID, source_ref: str
    ) -> Registered | None:
        with _said():
            found = charged_standing(db, tenant_id=tenant_id, source_ref=source_ref)
        return None if found is None else Registered(found.day, found.base, found.tax)

    def held_unfiled_day(
        self, db: Session, *, tenant_id: UUID, tax_code_id: UUID, day: date
    ) -> date:
        with _said():
            return held_unfiled_day(
                db, tenant_id=tenant_id, tax_code_id=tax_code_id, day=day
            )

    def hold_periods(self, db: Session, *, tenant_id: UUID) -> None:
        hold_periods(db, tenant_id=tenant_id)

    def places(self, db: Session, tenant_id: UUID) -> Sequence[Place]:
        found: list[Place] = []
        cursor = None
        while True:
            with _said():
                page = list_tax_jurisdictions(
                    db,
                    tenant_id=tenant_id,
                    request=ListTaxJurisdictionsV1(status="active", cursor=cursor),
                )
            found += [Place(x.jurisdiction_id, x.name) for x in page.items]
            cursor = page.next_cursor
            if cursor is None:
                return found

    def withhold(
        self, db: Session, *, tenant_id: UUID, paid: PaidOn, now: datetime
    ) -> Money:
        with _said():
            return determine_tax_set(
                db,
                tenant_id=tenant_id,
                fact=TaxFact(
                    jurisdiction_id=paid.jurisdiction_id,
                    occurred_on=paid.day,
                    fact_kind=paid.fact_kind,
                    recognition_basis_code=paid.basis,
                    transaction_side="withholding",
                    base_amount=paid.base,
                    source_ref=paid.source_ref,
                    source_version="1",
                    evidence_ref=paid.evidence_ref,
                    party_category=paid.party_category,
                    counterparty_ref=paid.supplier_ref,
                ),
                determined_at=now,
            ).tax_amount

    def give_back_withheld(
        self,
        db: Session,
        *,
        tenant_id: UUID,
        source_ref: str,
        once_ref: str,
        day: date,
        tax: Money,
        now: datetime,
    ) -> None:
        with _said():
            take_back_withheld(
                db,
                tenant_id=tenant_id,
                source_ref=source_ref,
                once_ref=once_ref,
                day=day,
                tax=tax,
                now=now,
            )


class _Held:
    """Tax's register page: bill tax that waits until the bill is paid."""

    def held(self, db: Session, tenant_id: UUID) -> Sequence[HeldTax]:
        return [
            HeldTax(
                source_ref=x.source_ref,
                day=x.day,
                tax_code_id=x.tax_code_id,
                counterparty_ref=x.counterparty_ref,
                base=x.base,
                tax=x.tax,
            )
            for x in HeldPurchaseTax().held(db, tenant_id)
        ]


module = ModuleManifest(
    code="payables_tax",
    version="0.1.0",
    joins=("payables", "tax"),
    effects=("none",),
    contributions=(
        Contribution(TAX, Partner("payables_tax", _Tax())),
        Contribution(HELD_POINT, Partner("payables", _Held(), part="supplier bills")),
    ),
)

__all__ = ["module"]
