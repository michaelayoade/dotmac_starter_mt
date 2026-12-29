"""Tax withheld from a supplier, worked out by tax's rules and kept by tax as
the evidence. Payables states the fact; it never works out a rate.

A return counts it once the money is paid: worked out at approval and taken out
again in the same save, it counts again when the payment is recorded and stops
counting when that is reversed. Every step is a new entry with its own day, so
a filed return stays as filed and the difference goes in the next one."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Final
from uuid import UUID

from dotmac_kernel.money import Money, currency
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_tax import (
    TaxFact,
    count_charged_again,
    determine_tax_set,
    take_back_charged,
    take_back_withheld,
)
from sqlalchemy.orm import Session

from dotmac_payables.contracts import (
    RefusedAmount,
    SupplierPaymentWithholdingInput,
)
from dotmac_payables.match import AREA


def _named(key: str, label: str, default: str) -> SettingSpec[str]:
    return SettingSpec(
        domain=SettingDomain(AREA),
        key=key,
        value_type=SettingValueType.string,
        default=default,
        label=label,
        description=label,
    )


JURISDICTION: Final = _named(
    "withholding_jurisdiction", "Where tax is withheld from suppliers (none: not)", ""
)
FACT_KIND: Final = _named(
    "withholding_fact_kind",
    "What the tax rules call a supplier payment",
    "supplier_payment",
)
BASIS: Final = _named("withholding_basis", "When the tax rules see it", "payment")
ACCOUNT: Final = _named("withholding_account", "Account withheld tax is owed on", "")
ON_ADVANCES: Final = SettingSpec(
    domain=SettingDomain(AREA),
    key="withhold_on_advances",
    value_type=SettingValueType.boolean,
    default=True,
    label="Withhold tax on advances to suppliers",
    description="Only where tax is withheld from suppliers at all.",
)
SPECS: Final = (JURISDICTION, FACT_KIND, BASIS, ACCOUNT, ON_ADVANCES)
register_specs(list(SPECS))


_UNPAID: Final = "unpaid"


PAYMENT: Final = "supplier_payment"
ADVANCE: Final = "supplier_advance"


def _source(payment_number: str, of: str = PAYMENT) -> str:
    return f"payables.{of}:{payment_number}"


def on_advances(db: Session, tenant_id: UUID) -> bool:
    return bool(resolve(db, JURISDICTION, tenant_id=tenant_id).strip()) and bool(
        resolve(db, ON_ADVANCES, tenant_id=tenant_id)
    )


def part_given_back(
    db: Session,
    *,
    tenant_id: UUID,
    payment_number: str,
    refund_ref: str,
    tax: Money,
    day: date,
    now: datetime,
) -> None:
    """A supplier paid part of an advance back: its tax stops counting."""
    take_back_withheld(
        db,
        tenant_id=tenant_id,
        source_ref=_source(payment_number, ADVANCE),
        once_ref=refund_ref,
        day=day,
        tax=tax,
        now=now,
    )


def counts_when_paid(
    db: Session,
    *,
    tenant_id: UUID,
    payment_number: str,
    day: date,
    now: datetime,
    of: str = PAYMENT,
    once_ref: str = _UNPAID,
) -> None:
    """The payment is recorded: its tax counts, on the payment's day."""
    count_charged_again(
        db,
        tenant_id=tenant_id,
        source_ref=_source(payment_number, of),
        once_ref=once_ref,
        day=day,
        now=now,
    )


def counts_no_more(
    db: Session,
    *,
    tenant_id: UUID,
    payment_number: str,
    day: date,
    now: datetime,
    why: str,
    of: str = PAYMENT,
) -> None:
    """Cancelled or reversed (``why``): whatever still counts is taken out on
    ``day``. Nothing where nothing counts."""
    take_back_charged(
        db,
        tenant_id=tenant_id,
        source_ref=_source(payment_number, of),
        day=day,
        now=now,
        once_ref=why,
    )


def withholdings_for(
    db: Session,
    *,
    tenant_id: UUID,
    payment_number: str,
    supplier_ref: str,
    base: Decimal,
    currency_code: str,
    day: date,
    now: datetime,
    party_category: str | None = None,
    of: str = PAYMENT,
) -> tuple[SupplierPaymentWithholdingInput, ...]:
    """What to withhold when ``base`` (the amount tax is charged on) is paid."""
    place = resolve(db, JURISDICTION, tenant_id=tenant_id).strip()
    if not place:
        return ()
    account = resolve(db, ACCOUNT, tenant_id=tenant_id).strip()
    if not account:
        raise RefusedAmount("set the account withheld tax is owed on")
    found = determine_tax_set(
        db,
        tenant_id=tenant_id,
        fact=TaxFact(
            jurisdiction_id=UUID(place),
            occurred_on=day,
            fact_kind=resolve(db, FACT_KIND, tenant_id=tenant_id),
            recognition_basis_code=resolve(db, BASIS, tenant_id=tenant_id),
            transaction_side="withholding",
            base_amount=Money.of(base, currency(currency_code)),
            source_ref=_source(payment_number, of),
            source_version="1",
            evidence_ref=payment_number,
            party_category=party_category,
            counterparty_ref=supplier_ref,
        ),
        determined_at=now,
    )
    if found.tax_amount.amount <= 0:
        return ()
    # not paid yet: no return counts it until `counts_when_paid`
    counts_no_more(
        db,
        tenant_id=tenant_id,
        payment_number=payment_number,
        day=day,
        now=now,
        why=_UNPAID,
        of=of,
    )
    return (
        SupplierPaymentWithholdingInput(
            account_ref=account,
            amount=found.tax_amount.amount,
            description="Tax withheld",
        ),
    )


__all__ = [
    "ACCOUNT",
    "ADVANCE",
    "ON_ADVANCES",
    "PAYMENT",
    "on_advances",
    "part_given_back",
    "BASIS",
    "FACT_KIND",
    "JURISDICTION",
    "SPECS",
    "counts_no_more",
    "counts_when_paid",
    "withholdings_for",
]
