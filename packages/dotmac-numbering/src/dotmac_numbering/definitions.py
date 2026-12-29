"""Gives the numbers that record definitions declare
(``dotmac_kernel.record_numbers``), and shows their series on the series page.
Importing it installs both; the module's manifest does."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.cache import Scope, TenantScope
from dotmac_kernel.display import load_display
from dotmac_kernel.record_numbers import NumberRule, declared_rules, install_giver
from sqlalchemy.orm import Session

from dotmac_numbering.declared import DeclaredSeries, declare_series
from dotmac_numbering.models import AllocationReceipt
from dotmac_numbering.service import SeriesConfiguration, allocate, ensure_series


def _configuration(rule: NumberRule) -> SeriesConfiguration:
    return SeriesConfiguration(
        series_code=rule.series,
        prefix=rule.prefix,
        min_digits=rule.min_digits,
        include_year=rule.include_year,
        include_month=rule.include_month,
        reset_policy=rule.reset_policy,
    )


def _give(
    db: Session,
    tenant_id: UUID,
    column: sa.Column,
    rule: NumberRule,
    record_id: UUID,
) -> str:
    scope = TenantScope(tenant_id)
    key = f"record:{record_id}:{column.name}"
    # A record that has its number is answered with it on any day: the receipt
    # is the lasting evidence, where the allocation itself is dated. Asked of
    # another series there is none, and the same key is then refused.
    held = db.scalar(
        sa.select(AllocationReceipt.formatted_number).where(
            AllocationReceipt.tenant_id == tenant_id,
            AllocationReceipt.series_code == rule.series,
            AllocationReceipt.idempotency_key == key,
        )
    )
    if held is not None:
        return str(held)
    ensure_series(db, scope=scope, configuration=_configuration(rule))
    today = datetime.now(UTC).astimezone(load_display(db, tenant_id).timezone).date()

    def used(number: str) -> bool:
        # A number typed in by an older road is passed over, never given twice.
        return bool(
            db.scalar(
                sa.select(
                    sa.exists().where(
                        column.table.c.tenant_id == tenant_id, column == number
                    )
                )
            )
        )

    return allocate(
        db,
        scope=scope,
        series_code=rule.series,
        reference_date=today,
        idempotency_key=key,
        is_used=used,
    ).formatted_number


def _series(db: Session, scope: Scope) -> list[DeclaredSeries]:
    if not isinstance(scope, TenantScope):
        return []
    return [
        DeclaredSeries(rule.label, default=_configuration(rule))
        for rule in declared_rules()
    ]


install_giver(_give, module="numbering")
declare_series(_series)

__all__: list[str] = []
