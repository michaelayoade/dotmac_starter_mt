"""Purchase tax held: on a deferral account, not claimed yet.

It is in the books and not in the register, so the register page shows it
beside what was filed: in its own column, in no return and in no tax total.
The module that keeps the bills answers, through `HELD_POINT`; without one
there is nothing held. What it releases it registers itself, and then holds it
no longer.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from typing import Final, Protocol
from uuid import UUID

from dotmac_kernel.contributions import (
    ContributionError,
    Partner,
    active_contributions,
)
from dotmac_kernel.money import Money
from dotmac_kernel.point_calls import say_missing
from sqlalchemy.orm import Session

HELD_POINT: Final = "tax.held_purchase_tax"


@dataclass(frozen=True)
class HeldTax:
    """One bill line's deferred tax that no return holds."""

    #: The line, as it will be registered under when claimed.
    source_ref: str
    #: The bill's own day.
    day: date
    tax_code_id: UUID
    counterparty_ref: str
    base: Money
    #: What is not released yet, less what a credit note took back and what was
    #: released before the bill was brought over.
    tax: Money


class HeldSource(Protocol):
    def held(self, db: Session, tenant_id: UUID) -> Sequence[HeldTax]: ...


def held_tax(db: Session, tenant_id: UUID) -> list[HeldTax]:
    say_missing(HELD_POINT)
    try:
        entries = active_contributions(HELD_POINT)
    except ContributionError:
        return []
    return [
        found
        for entry in entries
        if isinstance(entry, Partner)
        for found in entry.target.held(db, tenant_id)  # type: ignore[attr-defined]
    ]


__all__ = [
    "HELD_POINT",
    "HeldSource",
    "HeldTax",
    "held_tax",
]
