"""A supplier's company as payables opens it, and which suppliers are likely the
one another application sent.

Suppliers have no tax number sent to them, so the likeness is by name, e-mail and
phone only.
"""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.models import Party
from dotmac_party import (
    Merged,
    MergeRefused,
    Opener,
    PartyInvariantError,
    normalised,
    ways_seen,
)

from dotmac_payables.records import SupplierTerms

SUPPLIER_OPENER: Final = Opener(
    code="supplier",
    schema=SupplierTerms.__table__.schema,
    table=SupplierTerms.__tablename__,
    party_column="supplier",
    # a supplier does not end: no value of this column says so
    state_column="payment_days",
    ended=("none",),
    read_right="payables.supplier.read",
    change_right="payables.supplier.change",
    identity_right="payables.supplier.identity",
)


def likely(db: Any, tenant_id: UUID, offer: Any) -> list[tuple[UUID, str]]:
    """``(party, name)`` of suppliers with the offer's name, e-mail or phone,
    whatever else the person may see."""
    same: list[Any] = []
    if (offer.name or "").strip():
        same.append(sa.func.lower(Party.display_name) == offer.name.strip().lower())
    values = []
    for channel, value in (("email", offer.email), ("phone", offer.phone)):
        if value:
            try:
                values.append(normalised(channel, value))
            except PartyInvariantError:
                continue
    if values:
        ways = ways_seen(tenant_id, ended=True).subquery()
        same.append(
            Party.id.in_(sa.select(ways.c.party_id).where(ways.c.value.in_(values)))
        )
    if not same:
        return []
    rows = db.execute(
        sa.select(Party.id, Party.display_name)
        .join(SupplierTerms, SupplierTerms.supplier == Party.id)
        .where(
            SupplierTerms.tenant_id == tenant_id,
            Party.tenant_id == tenant_id,
            sa.or_(*same),
        )
        .order_by(Party.display_name, Party.id)
        .limit(20)
    )
    return [(row[0], row[1]) for row in rows]


def _no_supplier_merged_away(
    db: Any, tenant_id: UUID, keep_id: UUID, drop_id: UUID
) -> None:
    """Bills and bank accounts do not move, so a supplier is never the one that
    goes; merge the other way round."""
    if db.scalar(
        sa.select(SupplierTerms.id).where(
            SupplierTerms.tenant_id == tenant_id, SupplierTerms.supplier == drop_id
        )
    ):
        raise MergeRefused("A supplier stays: merge the other way round")


MERGE_GUARD: Final = Merged("payables.supplier", _no_supplier_merged_away)
