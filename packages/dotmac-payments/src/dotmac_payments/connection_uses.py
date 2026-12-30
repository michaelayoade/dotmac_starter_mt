"""What Payments still has open on one connection."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import Partner
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import and_, func, or_, select

from dotmac_payments.models import (
    PaymentIntent,
    PaymentIntentStatus,
    PaymentReference,
)
from dotmac_payments.references import WATCH_DAYS


class _Holder:
    def uses(
        self, db: Any, tenant_id: UUID, connection_id: UUID
    ) -> list[tuple[str, int, str]]:
        def count(model: Any, *where: Any) -> int:
            query = select(func.count()).select_from(model)
            return int(
                db.scalar(query.where(model.tenant_id == tenant_id, *where)) or 0
            )

        ref = PaymentReference
        of_it = or_(
            ref.connection_id == connection_id,
            ref.issued_by_connection_id == connection_id,
        )
        watched = datetime.now(UTC) - timedelta(
            days=resolve(db, WATCH_DAYS, tenant_id=tenant_id)
        )
        return [
            (
                "payments asked for and not finished",
                count(
                    PaymentIntent,
                    PaymentIntent.connection_id == connection_id,
                    PaymentIntent.status == PaymentIntentStatus.PENDING,
                    PaymentIntent.channel == "ONLINE",
                ),
                "account",
            ),
            (
                "payment references not finished",
                count(
                    ref,
                    of_it,
                    or_(
                        ref.status == "waiting",
                        and_(ref.status == "paid", ref.booked_at.is_(None)),
                    ),
                ),
                "account",
            ),
            # money can still arrive for these, and is asked about
            (
                "cancelled payment references still watched",
                count(
                    ref,
                    of_it,
                    ref.status.in_(("cancelled", "expired")),
                    ref.cancelled_at >= watched,
                ),
                "account",
            ),
        ]


HOLDS_CONNECTIONS: Final = Partner("payments", _Holder())
