"""VAT on a claim's receipt in the tax register (the ``tax`` extra).

``with_tax_register(manifest)`` composes it onto the manifest the application
takes. With it, the VAT of a line is claimed only where its category names the
tax, and what is claimed is put in the register; a claim cancelled after
booking takes it back.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.money import Money, currency
from dotmac_tax import (
    ChargedTax,
    TaxConflict,
    TaxRuleViolation,
    count_charged_again,
    deductible,
    first_unfiled_day,
    record_charged,
    take_back_charged,
    take_back_charged_part,
)
from sqlalchemy.orm import Session

from dotmac_expenses import booking_claims
from dotmac_expenses.contracts import InvalidLifecycle


def _ref(line_id: UUID) -> str:
    return f"expenses.claim_line:{line_id}"


@contextmanager
def _in_words(number: int) -> Iterator[None]:
    try:
        yield
    except (TaxRuleViolation, TaxConflict) as refused:
        raise InvalidLifecycle(f"Line {number}: {refused}.") from None


class _Register:
    def check(
        self,
        db: Session,
        tenant_id: UUID,
        *,
        number: int,
        line_id: UUID,
        code_id: UUID,
        day: date,
        base: Decimal,
        tax: Decimal,
        code: str,
        at: datetime,
    ) -> None:
        """Asked of the register itself, and undone: refused at hand-in, not
        after everybody has voted."""
        tried = db.begin_nested()
        try:
            with _in_words(number):
                record_charged(
                    db,
                    tenant_id=tenant_id,
                    charged=ChargedTax(
                        source_ref=f"expenses.check:{line_id}",
                        tax_code_id=code_id,
                        day=day,
                        base=Money.of(base, currency(code)),
                        tax=Money.of(tax, currency(code)),
                        evidence_ref="check",
                    ),
                    now=at,
                )
        finally:
            tried.rollback()

    def deductible(
        self,
        db: Session,
        tenant_id: UUID,
        code_id: UUID,
        day: date,
        tax: Decimal,
        code: str,
        number: int = 1,
    ) -> Decimal:
        with _in_words(number):
            return deductible(
                db,
                tenant_id=tenant_id,
                tax_code_id=code_id,
                day=day,
                tax=Money.of(tax, currency(code)),
            ).amount

    def record(
        self,
        db: Session,
        tenant_id: UUID,
        *,
        line_id: UUID,
        code_id: UUID,
        day: date,
        base: Decimal,
        tax: Decimal,
        claimed: Decimal,
        code: str,
        evidence: str,
        at: datetime,
    ) -> None:
        part = record_charged(
            db,
            tenant_id=tenant_id,
            charged=ChargedTax(
                source_ref=_ref(line_id),
                tax_code_id=code_id,
                day=day,
                base=Money.of(base, currency(code)),
                tax=Money.of(tax, currency(code)),
                evidence_ref=evidence,
            ),
            now=at,
        )
        if part.amount != claimed:
            raise InvalidLifecycle("the tax's rate changed: approve the claim again")

    def take_back(
        self,
        db: Session,
        tenant_id: UUID,
        line_id: UUID,
        day: date,
        at: datetime,
        once_ref: str = "",
        code_id: UUID | None = None,
    ) -> None:
        if code_id is not None:
            # a filed return is never changed
            day = first_unfiled_day(
                db, tenant_id=tenant_id, tax_code_id=code_id, day=day
            )
        take_back_charged(
            db,
            tenant_id=tenant_id,
            source_ref=_ref(line_id),
            day=day,
            now=at,
            once_ref=once_ref,
        )

    def take_back_part(
        self,
        db: Session,
        tenant_id: UUID,
        line_id: UUID,
        code_id: UUID | None,
        base: Decimal,
        tax: Decimal,
        code: str,
        day: date,
        at: datetime,
        once_ref: str,
    ) -> Decimal:
        if code_id is not None:
            day = first_unfiled_day(
                db, tenant_id=tenant_id, tax_code_id=code_id, day=day
            )
        return take_back_charged_part(
            db,
            tenant_id=tenant_id,
            source_ref=_ref(line_id),
            once_ref=once_ref,
            day=day,
            base=Money.of(base, currency(code)),
            tax=Money.of(tax, currency(code)),
            now=at,
        ).amount

    def put_back(
        self,
        db: Session,
        tenant_id: UUID,
        line_id: UUID,
        code_id: UUID,
        day: date,
        at: datetime,
        once_ref: str,
    ) -> None:
        """What ``once_ref`` took back counts again, in a month not filed."""
        count_charged_again(
            db,
            tenant_id=tenant_id,
            source_ref=_ref(line_id),
            once_ref=once_ref,
            day=first_unfiled_day(
                db, tenant_id=tenant_id, tax_code_id=code_id, day=day
            ),
            now=at,
        )


def with_tax_register(manifest: ModuleManifest) -> ModuleManifest:
    booking_claims.use_tax_register(_Register())
    return replace(
        manifest,
        dependencies=(*manifest.dependencies, "tax"),
        # needed now, so no longer one it merely works with
        works_with=tuple(m for m in manifest.works_with if m != "tax"),
    )


__all__ = ["with_tax_register"]
