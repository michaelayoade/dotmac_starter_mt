"""Which entries of the register count the other way: said once, for the
return, its clearing entry and the register."""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_tax.models import TaxDeterminationSet

#: In the name of tax claimed after its bill was booked. A return whose report
#: was made before such an entry of its period arrived is made again.
RELEASED: Final = ".tax_release:"


def counts_the_other_way() -> Any:
    """The one rule for an entry that takes something off, for every reader: it
    takes an entry of this register back, or arrived saying it takes back what
    another application sold."""
    return or_(
        TaxDeterminationSet.takes_back_id.is_not(None),
        TaxDeterminationSet.sent_back.is_(True),
    )


def taking_back(db: Session, tenant_id: UUID) -> set[UUID]:
    """The entries that count the other way."""
    return set(
        db.scalars(
            select(TaxDeterminationSet.id).where(
                TaxDeterminationSet.tenant_id == tenant_id,
                counts_the_other_way(),
            )
        )
    )
