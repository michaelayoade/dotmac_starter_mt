"""Numbers for documents another module issues and may not import this one."""

from __future__ import annotations

from datetime import date
from typing import Final
from uuid import UUID

from dotmac_kernel.cache import Scope, TenantScope
from dotmac_kernel.contributions import (
    ContributionError,
    Partner,
    active_contributions,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_numbering.declared import DeclaredSeries, declare_series
from dotmac_numbering.models import NumberSeries
from dotmac_numbering.service import SeriesConfiguration, allocate, ensure_series


class _Numbers:
    def has(self, db: Session, tenant_id: UUID, series_code: str) -> bool:
        return (
            db.scalar(
                select(NumberSeries.id).where(
                    NumberSeries.tenant_id == tenant_id,
                    NumberSeries.series_code == series_code,
                )
            )
            is not None
        )

    def allocate(
        self,
        db: Session,
        tenant_id: UUID,
        *,
        series_code: str,
        prefix: str,
        reference_date: date,
        idempotency_key: str,
        document_reference: str,
    ) -> str:
        """The series is made with ``prefix`` the first time; after that it is as
        its administrator left it."""
        scope = TenantScope(tenant_id)
        ensure_series(
            db,
            scope=scope,
            configuration=SeriesConfiguration(
                series_code=series_code, prefix=prefix, min_digits=6
            ),
        )
        return allocate(
            db,
            scope=scope,
            series_code=series_code,
            reference_date=reference_date,
            idempotency_key=idempotency_key,
            document_reference=document_reference,
        ).formatted_number


def _invoices(db: Session, scope: Scope) -> list[DeclaredSeries]:
    """Declared, so that the series can be answered for before its first
    invoice: a number held after a restore has a page (D-1902)."""
    if not isinstance(scope, TenantScope):
        return []
    try:
        active_contributions("billing.document_numbers")
    except ContributionError:
        return []
    return [
        DeclaredSeries(
            "Invoices",
            default=SeriesConfiguration(
                series_code="billing.invoice", prefix="INV-", min_digits=6
            ),
        )
    ]


declare_series(_invoices)

PARTNER: Final = Partner("numbering", _Numbers())

__all__ = ["PARTNER"]
