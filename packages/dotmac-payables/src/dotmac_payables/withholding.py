"""Tax withheld from a supplier, worked out by tax's rules and kept by tax as
the evidence. Payables states the fact; it never works out a rate.

Whether tax is withheld at all is a question the company answers once. Until it
has, no supplier is paid: unanswered would pay the tax out too (D-2164).

A return counts it once the money is paid: worked out at approval and taken out
again in the same save, it counts again when the payment is recorded and stops
counting when that is reversed. Every step is a new entry with its own day, so
a filed return stays as filed and the difference goes in the next one."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Final, Literal
from uuid import UUID

from dotmac_kernel.money import Money, currency
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from sqlalchemy.orm import Session

from dotmac_payables.contracts import (
    Refused,
    RefusedAmount,
    SupplierPaymentWithholdingInput,
)
from dotmac_payables.match import AREA
from dotmac_payables.models import SupplierPayment
from dotmac_payables.with_tax import PaidOn, TaxMissing, supplier_tax, tax_runs


def _named(key: str, label: str, default: str) -> SettingSpec[str]:
    return SettingSpec(
        domain=SettingDomain(AREA),
        key=key,
        value_type=SettingValueType.string,
        default=default,
        label=label,
        description=label,
    )


def _places(db: Session, tenant_id: UUID | None) -> list[tuple[str, str]]:
    if tenant_id is None or not tax_runs():
        return []
    return [(str(x.id), x.name) for x in supplier_tax().places(db, tenant_id)]


ANSWER: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="withholding_answer",
    value_type=SettingValueType.string,
    default="not_said",
    allowed={"not_said", "yes", "no"},
    label="The company withholds tax from suppliers",
    description="Until this is answered no supplier is paid. Yes needs Tax.",
)
JURISDICTION: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain(AREA),
    key="withholding_jurisdiction",
    value_type=SettingValueType.string,
    default="",
    label="The authority tax is withheld for",
    description="One of the places Tax has rules for.",
    choices=_places,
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
SPECS: Final = (ANSWER, JURISDICTION, FACT_KIND, BASIS, ACCOUNT, ON_ADVANCES)
register_specs(list(SPECS))


_UNPAID: Final = "unpaid"


PAYMENT: Final = "supplier_payment"
ADVANCE: Final = "supplier_advance"


def _source(payment_number: str, of: str = PAYMENT) -> str:
    return f"payables.{of}:{payment_number}"


@dataclass(frozen=True, slots=True)
class Answered:
    """The company's answer; ``authority`` is None where nothing is withheld."""

    authority: UUID | None

    @property
    def word(self) -> Literal["yes", "no"]:
        return "no" if self.authority is None else "yes"


def answered(db: Session, tenant_id: UUID) -> Answered:
    """Refuses, naming what is missing, until the company can be paid from."""
    said = resolve(db, ANSWER, tenant_id=tenant_id)
    if said == "no":
        return Answered(None)
    if said != "yes":
        raise Refused(
            f'Answer the setting "{ANSWER.label}" first, yes or no: until then '
            "no supplier is paid."
        )
    supplier_tax()  # refused in words where Tax doesn't run
    place = resolve(db, JURISDICTION, tenant_id=tenant_id).strip()
    try:
        return Answered(UUID(place))
    except ValueError:
        raise Refused(
            f'Choose the setting "{JURISDICTION.label}" first: tax is withheld '
            "from suppliers, and nobody says for whom."
        ) from None


def why_not_as_approved(db: Session, payment: SupplierPayment) -> str:
    """What stops an approved payment from leaving; "" where nothing does. Asked
    by hand, when a bank file is made and when it is taken."""
    try:
        now = answered(db, payment.tenant_id)
    except (Refused, TaxMissing) as refused:
        return str(refused)
    if (payment.withholding_answer, payment.withholding_authority) != (
        now.word,
        now.authority,
    ):
        return (
            "the answer about withholding tax from suppliers is another one than "
            "when this payment was approved: cancel it and prepare it again"
        )
    return ""


def for_advances(db: Session, tenant_id: UUID) -> UUID | None:
    """The authority an advance keeps tax back for; None: none is kept back."""
    authority = answered(db, tenant_id).authority
    return authority if resolve(db, ON_ADVANCES, tenant_id=tenant_id) else None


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
    supplier_tax().give_back_withheld(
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
    """The payment is recorded: its tax counts, on the day the money left, which
    may be before the planned day. A refund taken back (``once_ref``) keeps its
    own day at the earliest."""
    supplier_tax().count_again(
        db,
        tenant_id=tenant_id,
        source_ref=_source(payment_number, of),
        once_ref=once_ref,
        day=day,
        now=now,
        was_unpaid=once_ref == _UNPAID,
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
    supplier_tax().take_back(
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
    authority: UUID,
    payment_number: str,
    supplier_ref: str,
    base: Decimal,
    currency_code: str,
    day: date,
    now: datetime,
    party_category: str | None = None,
    of: str = PAYMENT,
) -> tuple[SupplierPaymentWithholdingInput, ...]:
    """What to withhold when ``base`` (the amount tax is charged on) is paid.
    Tax is asked about a base of nothing too, so the nothing has its evidence."""
    account = resolve(db, ACCOUNT, tenant_id=tenant_id).strip()
    if not account:
        raise RefusedAmount("set the account withheld tax is owed on")
    tax = supplier_tax().withhold(
        db,
        tenant_id=tenant_id,
        paid=PaidOn(
            jurisdiction_id=authority,
            fact_kind=resolve(db, FACT_KIND, tenant_id=tenant_id),
            basis=resolve(db, BASIS, tenant_id=tenant_id),
            day=day,
            base=Money.of(base, currency(currency_code)),
            source_ref=_source(payment_number, of),
            evidence_ref=payment_number,
            supplier_ref=supplier_ref,
            party_category=party_category,
        ),
        now=now,
    )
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
    if tax.amount <= 0:
        return ()
    return (
        SupplierPaymentWithholdingInput(
            account_ref=account,
            amount=tax.amount,
            description="Tax withheld",
        ),
    )


__all__ = [
    "ACCOUNT",
    "ADVANCE",
    "ANSWER",
    "ON_ADVANCES",
    "PAYMENT",
    "Answered",
    "answered",
    "for_advances",
    "part_given_back",
    "BASIS",
    "FACT_KIND",
    "JURISDICTION",
    "SPECS",
    "counts_no_more",
    "counts_when_paid",
    "why_not_as_approved",
    "withholdings_for",
]
