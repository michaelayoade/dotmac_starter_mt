"""Tax, as Payables asks it. ``tax_link`` answers.

The register of tax and its rates are Tax's. Payables says what a bill, a
payment or a credit did; it never works out a rate.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Final, Protocol
from uuid import UUID

from dotmac_kernel.contributions import partner
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.module_choice import ModuleSwitchedOff
from dotmac_kernel.money import Money
from sqlalchemy.orm import Session

TAX: Final = "payables.tax"


class TaxRefused(ConflictError):
    """Tax says no, in its own words for the person who pressed."""


class TaxMissing(ConflictError):
    """What was pressed needs Tax, which doesn't run here. Nothing is saved."""

    def __init__(self) -> None:
        super().__init__(
            "This needs Tax, which is not switched on: tax claimed, held or "
            "withheld is kept there. Switch Tax on first.",
            code="switched_off",
        )


@dataclass(frozen=True, slots=True)
class ChargedLine:
    """What one line of a supplier's bill puts in the register. ``source_ref``
    names the line for good."""

    source_ref: str
    tax_code_id: UUID
    day: date
    base: Money
    tax: Money
    evidence_ref: str
    counterparty_ref: str | None = None
    #: The day whose rate holds, where it is not ``day``: held tax is claimed
    #: when it is paid, at the rate of the bill's day.
    rate_day: date | None = None
    #: Part of a line checked whole when it was booked: rounding refuses nothing.
    accepted: bool = False


@dataclass(frozen=True, slots=True)
class Registered:
    """What one line still has in the register."""

    day: date
    base: Money
    tax: Money


@dataclass(frozen=True, slots=True)
class HeldLine:
    """One bill line's deferred tax that no return holds."""

    source_ref: str
    day: date
    tax_code_id: UUID
    counterparty_ref: str
    base: Money
    tax: Money


@dataclass(frozen=True, slots=True)
class Place:
    """Where Tax's rules hold, with its authority: what tax is withheld for."""

    id: UUID
    name: str


@dataclass(frozen=True, slots=True)
class PaidOn:
    """What tax may have to be withheld from: ``base`` is paid to a supplier."""

    jurisdiction_id: UUID
    fact_kind: str
    basis: str
    day: date
    base: Money
    source_ref: str
    evidence_ref: str
    supplier_ref: str
    party_category: str | None = None


class SupplierTax(Protocol):
    """Each refuses with `TaxRefused` what a person can put right."""

    def usual_rate(
        self, db: Session, *, tenant_id: UUID, tax_code_id: UUID, on: date
    ) -> Decimal | None:
        """The one published rate that is a plain share of the price; None:
        there is none, or more than one."""

    def deductible(
        self, db: Session, *, tenant_id: UUID, tax_code_id: UUID, day: date, tax: Money
    ) -> Money: ...

    def record(
        self, db: Session, *, tenant_id: UUID, charged: ChargedLine, now: datetime
    ) -> Money:
        """Into the register, once; the part that is claimed."""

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
        """All that still counts of it. Nothing where nothing counts."""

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
    ) -> Money: ...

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
        """What was taken out as ``once_ref``. ``was_unpaid``: only because it
        wasn't paid yet, so ``day`` may be before the planned one."""

    def registered(
        self, db: Session, *, tenant_id: UUID, source_ref: str
    ) -> Registered | None:
        """None: never registered."""

    def held_unfiled_day(
        self, db: Session, *, tenant_id: UUID, tax_code_id: UUID, day: date
    ) -> date:
        """``day``, or the first after it that no filed return covers; the
        periods are held until the save ends."""

    def hold_periods(self, db: Session, *, tenant_id: UUID) -> None:
        """Every filing period, before a save's first booking."""

    def places(self, db: Session, tenant_id: UUID) -> Sequence[Place]:
        """Those in use, for a person to choose from."""

    def withhold(
        self, db: Session, *, tenant_id: UUID, paid: PaidOn, now: datetime
    ) -> Money:
        """The tax to keep back, kept by Tax with its evidence."""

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
        """Part of what was kept back stops counting."""


def supplier_tax() -> SupplierTax:
    """The one that answers; refused in words where none runs."""
    try:
        found: SupplierTax = partner(TAX)
    except ModuleSwitchedOff:
        raise TaxMissing from None
    return found


def tax_runs() -> bool:
    """For what is only told to Tax where it is there."""
    try:
        supplier_tax()
    except TaxMissing:
        return False
    return True


__all__ = [
    "TAX",
    "ChargedLine",
    "HeldLine",
    "PaidOn",
    "Place",
    "Registered",
    "SupplierTax",
    "TaxMissing",
    "TaxRefused",
    "supplier_tax",
    "tax_runs",
]
