"""Publications that still need a connection, said to the integrator."""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import Partner
from sqlalchemy import func, select

from dotmac_publishing.lifecycle import DeliveryState
from dotmac_publishing.models import PublicationDelivery

#: Planned, handed over or taken, and not yet known to be out or not.
_OPEN: Final = (
    DeliveryState.PENDING,
    DeliveryState.INTENT_PUBLISHED,
    DeliveryState.ACCEPTED,
)


class _Holder:
    def uses(
        self, db: Any, tenant_id: UUID, connection_id: UUID
    ) -> list[tuple[str, int, str]]:
        found = db.scalar(
            select(func.count())
            .select_from(PublicationDelivery)
            .where(
                PublicationDelivery.tenant_id == tenant_id,
                PublicationDelivery.target_ref == str(connection_id),
                PublicationDelivery.state.in_(_OPEN),
            )
        )
        return [("publications planned or on their way", int(found or 0), "")]


HOLDS_CONNECTIONS: Final = Partner("publishing", _Holder())

__all__ = ["HOLDS_CONNECTIONS"]
