"""What providers said about one address, and whether it is blocked (ADR-0006
§ 5c/5g, K-7).

A thin, read-only layer over kernel primitives; it owns no table. Every query
carries an explicit `tenant_id` predicate on top of RLS. A block is lifted on
`dotmac-template-studio`'s list of blocked addresses, not here.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from dotmac_kernel.consent import normalize_address, normalize_channel
from dotmac_kernel.consent_models import CommunicationSuppression
from dotmac_kernel.delivery import receipts_for_address
from dotmac_kernel.delivery_models import CommunicationDelivery
from sqlalchemy import select
from sqlalchemy.orm import Session

RECEIPTS_LIMIT = 50


@dataclass(frozen=True, slots=True)
class SuppressionRow:
    id: UUID
    channel: str
    address: str
    scope: str
    reason: str
    note: str | None
    created_at: object
    created_by: str | None


def _view(row: CommunicationSuppression) -> SuppressionRow:
    return SuppressionRow(
        id=row.id,
        channel=row.channel,
        address=row.address,
        scope=row.scope,
        reason=row.reason,
        note=row.note,
        created_at=row.created_at,
        created_by=row.created_by,
    )


def get_suppression(
    db: Session, tenant_id: UUID, *, channel: str, address: str
) -> SuppressionRow | None:
    normalized_channel = normalize_channel(channel)
    row = db.execute(
        select(CommunicationSuppression).where(
            CommunicationSuppression.tenant_id == tenant_id,
            CommunicationSuppression.channel == normalized_channel,
            CommunicationSuppression.address
            == normalize_address(normalized_channel, address),
        )
    ).scalar_one_or_none()
    return None if row is None else _view(row)


@dataclass(frozen=True, slots=True)
class ReceiptRow:
    id: UUID
    dispatch_id: UUID
    provider: str
    provider_message_id: str | None
    status: str
    response_code: str | None
    occurred_at: object


def list_receipts(
    db: Session, tenant_id: UUID, *, channel: str, address: str
) -> list[ReceiptRow]:
    """Recent receipts for one address, newest first (no bodies, no payloads)."""
    rows = receipts_for_address(
        db, tenant_id, channel=channel, address=address, limit=RECEIPTS_LIMIT
    )
    return [_receipt_view(row) for row in rows if row.tenant_id == tenant_id]


def _receipt_view(row: CommunicationDelivery) -> ReceiptRow:
    return ReceiptRow(
        id=row.id,
        dispatch_id=row.dispatch_id,
        provider=row.provider,
        provider_message_id=row.provider_message_id,
        status=row.status,
        response_code=row.response_code,
        occurred_at=row.occurred_at,
    )


__all__ = [
    "ReceiptRow",
    "SuppressionRow",
    "get_suppression",
    "list_receipts",
]
