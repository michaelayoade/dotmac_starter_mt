"""The nightly run that makes the coming periods."""

from __future__ import annotations

import sys
from typing import Any

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_day
from sqlalchemy.orm import Session

from dotmac_compliance_reporting import calendar, headcount
from dotmac_compliance_reporting.models import OtherHeadcount
from dotmac_compliance_reporting.other_figures import current, mark_last_known


def run_fill_periods(session: Session, scope: TenantScope, run_context: Any) -> Any:
    made = calendar.fill_periods(
        session,
        tenant_id=scope.tenant_id,
        today=company_day(session, scope.tenant_id, run_context.started_at),
    )
    calendar.check_proofs(
        session, tenant_id=scope.tenant_id, now=run_context.started_at
    )
    outcome = sys.modules[type(run_context).__module__].JobOutcome
    return outcome(detail=f"made {made}", counters={"made": made})


def run_other_figures_current(
    session: Session, scope: TenantScope, run_context: Any
) -> Any:
    """Figures of a connection that is not current are shown as last known."""
    outcome = sys.modules[type(run_context).__module__].JobOutcome
    on = current(session, scope.tenant_id, run_context.started_at)
    changed = mark_last_known(session, scope.tenant_id, on)
    on = current(
        session, scope.tenant_id, run_context.started_at, headcount.SOURCES_POINT
    )
    changed += mark_last_known(session, scope.tenant_id, on, OtherHeadcount)
    return outcome(counters={"figure_rows": changed})
