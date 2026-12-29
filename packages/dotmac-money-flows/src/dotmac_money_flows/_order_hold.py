"""Money set aside for one order: the same words whether a person received it or
a provider confirmed it."""

from __future__ import annotations

from datetime import datetime
from typing import Final
from uuid import UUID

from dotmac_billing import EarmarkSettlementV1, SettlementEarmarkTargetV1
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.money import Money
from sqlalchemy.orm import Session

from dotmac_money_flows._billing_road import run_billing

SOURCE: Final = "sales"


def hold_for_order(
    db: Session,
    scope: TenantScope,
    billing_account_id: UUID,
    settlement_id: UUID,
    amount: Money,
    order_id: UUID,
    *,
    key: str,
    at: datetime,
    source_kind: str = "order",
) -> UUID:
    """The claim it made."""
    return run_billing(
        db,
        scope,
        "billing.earmark.hold",
        EarmarkSettlementV1(
            scope=scope,
            billing_account_id=billing_account_id,
            settlement_id=settlement_id,
            amount=amount,
            producer_ref=SOURCE,
            targets=(
                SettlementEarmarkTargetV1(
                    SOURCE, source_kind, str(order_id), "1", amount
                ),
            ),
            source_ref=f"order:{order_id}:{settlement_id}",
            occurred_at=at,
        ),
        key=key,
        at=at,
    )
