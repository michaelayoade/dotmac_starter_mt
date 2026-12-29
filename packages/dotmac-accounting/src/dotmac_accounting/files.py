"""Who may open the files on a month: composed where accounting and files are.

A report kept on a closed month shows the company's figures, so whoever opens it
may see months and may read the financial reports. Without this module nobody
downloads them.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from dotmac_files import (
    RECORD_FILES_POINT,
    RecordFiles,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_accounting.models import FiscalPeriod

_MONTHS = "accounting.fiscal_period"


def _may_see(
    db: Session,
    *,
    scope: TenantScope,
    person_id: UUID,
    holds: Any,
    record_id: UUID,
) -> bool:
    if not (holds("accounting.fiscal_year.read") and holds("accounting.report.read")):
        return False
    found = db.scalar(
        select(FiscalPeriod.id).where(
            FiscalPeriod.tenant_id == scope.tenant_id, FiscalPeriod.id == record_id
        )
    )
    return found is not None


module = ModuleManifest(
    code="accounting_files",
    version="0.1.0",
    dependencies=("accounting", "files"),
    contributions=(Contribution(RECORD_FILES_POINT, RecordFiles(_MONTHS, _may_see)),),
)

__all__ = ["module"]
