"""The daily look at who has left while holding a company card."""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from typing import Any

from dotmac_kernel.display import company_day
from sqlalchemy.orm import Session

from dotmac_expenses.cards import end_leavers


def card_leavers_job(session: Session, scope: Any, run_context: Any) -> Any:
    today = company_day(session, scope.tenant_id, datetime.now(UTC))
    ended = end_leavers(session, scope.tenant_id, today)
    outcome = getattr(sys.modules[type(run_context).__module__], "JobOutcome")  # noqa: B009
    return outcome(detail=f"ended {ended}", counters={"ended": ended})
