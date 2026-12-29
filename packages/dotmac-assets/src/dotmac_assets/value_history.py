"""The order of an asset's value changes: assessments and later prices share one
count per asset, so what came after what never depends on a clock."""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

from dotmac_kernel.money import DEFAULT_ROUNDING
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_assets.models import AssetCostChange, AssetValuation


def next_seq(db: Session, tenant_id: UUID, asset_id: UUID) -> int:
    """Asked with the asset locked."""
    return 1 + max(
        db.scalar(
            select(func.max(model.seq)).where(
                model.tenant_id == tenant_id, model.asset_id == asset_id
            )
        )
        or 0
        for model in (AssetValuation, AssetCostChange)
    )


def follow_told(
    told: Decimal, cost: Decimal, paid_before: Decimal, paid: Decimal
) -> Decimal:
    """What a book told to count ``told`` counts when what was really paid moves:
    the said amount, at most what was paid. A cost an assessment has moved stays,
    whatever the bill does."""
    if cost != min(told, paid_before):
        return cost
    return max(min(told, paid), Decimal(0))


def cost_since(
    db: Session,
    tenant_id: UUID,
    book_id: UUID,
    after: int,
    cost: Decimal,
    residual: Decimal | None,
    step: Decimal,
    told: Decimal | None = None,
    paid: Decimal | None = None,
) -> tuple[Decimal, Decimal | None]:
    """``cost`` and rest value with the later prices that went to the cost since
    place ``after``: undoing an assessment may not lose them."""
    if told is not None:  # ``paid`` is what was paid for it by now
        later = list(
            db.scalars(
                select(AssetCostChange)
                .where(
                    AssetCostChange.tenant_id == tenant_id,
                    AssetCostChange.book_id == book_id,
                    AssetCostChange.seq > after,
                )
                .order_by(AssetCostChange.seq)
            )
        )
        then = paid - sum((row.difference for row in later), Decimal(0))
        now = follow_told(told, cost, then, paid)
        if now != cost:
            percent = later[-1].residual_percent
            residual = min(
                (now * percent / 100).quantize(step, rounding=DEFAULT_ROUNDING), now
            )
        return now, residual
    for row in db.scalars(
        select(AssetCostChange)
        .where(
            AssetCostChange.tenant_id == tenant_id,
            AssetCostChange.book_id == book_id,
            AssetCostChange.seq > after,
            AssetCostChange.to_cost.is_(True),
        )
        .order_by(AssetCostChange.seq)
    ):
        cost = max(cost + row.difference, Decimal(0))  # as it was applied
        residual = min(
            (cost * row.residual_percent / 100).quantize(
                step, rounding=DEFAULT_ROUNDING
            ),
            cost,
        )
    return cost, residual
