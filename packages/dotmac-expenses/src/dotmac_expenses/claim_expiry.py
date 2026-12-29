"""A claim nobody decided in time goes back to its maker: the company's setting
says after how many days, and 0, the start, never. Nothing is approved, booked or
paid by time. A claim whose approval is finished is somebody's decision and is
left alone."""

from __future__ import annotations

import logging
import sys
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_approvals import RunState, expire_run, lock_run
from dotmac_kernel.audit_record import running_job
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_day
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_expenses import leaver_returns
from dotmac_expenses.contracts import ClaimStatus
from dotmac_expenses.models import ExpenseClaim
from dotmac_expenses.money_settings import CLAIM_EXPIRY_DAYS
from dotmac_expenses.service import _claim, _return_to_draft

logger = logging.getLogger(__name__)

#: ``tell(db, tenant_id, maker, number, days, key)``; set where notices are kept.
Teller = Callable[[Session, UUID, UUID, str, int, str], None]
_tell: Teller | None = None


def use_teller(tell: Teller | None) -> None:
    global _tell
    _tell = tell


def waited_too_long(
    db: Session, tenant_id: UUID, days: int, now: datetime
) -> list[tuple[UUID, UUID]]:
    """``(claim, its approval run)`` of what was handed in ``days`` company days
    ago or more and is still submitted."""
    last = company_day(db, tenant_id, now) - timedelta(days=days)
    rows = db.execute(
        select(
            ExpenseClaim.id,
            ExpenseClaim.approval_run_id,
            ExpenseClaim.submitted_at,
        )
        .where(
            ExpenseClaim.tenant_id == tenant_id,
            ExpenseClaim.status == ClaimStatus.SUBMITTED,
            ExpenseClaim.approval_run_id.is_not(None),
            # a time zone moves a day by less than this
            ExpenseClaim.submitted_at < now - timedelta(days=days - 2),
        )
        .order_by(ExpenseClaim.submitted_at, ExpenseClaim.id)
    )
    return [
        (claim_id, run_id)
        for claim_id, run_id, handed_in in rows
        if company_day(db, tenant_id, handed_in) <= last
    ]


def expire(
    db: Session, tenant_id: UUID, claim_id: UUID, run_id: UUID, days: int, at: datetime
) -> bool:
    """One claim back to its maker, the approval ended in the same save. False:
    it moved meanwhile, or its approval is no longer open."""
    run = lock_run(db, tenant_id=tenant_id, run_id=run_id)
    claim = _claim(db, tenant_id=tenant_id, claim_id=claim_id, lock=True)
    if (
        claim.status != ClaimStatus.SUBMITTED
        or claim.approval_run_id != run_id
        or run.state != RunState.OPEN
    ):
        return False
    reason = f"{leaver_returns.EXPIRED}{days} days."
    expire_run(db, tenant_id=tenant_id, run_id=run_id, reason=reason)
    handed_in = claim.submitted_at
    _return_to_draft(
        db,
        scope=TenantScope(tenant_id),
        claim=claim,
        actor_reference=str(running_job()),
        recorded_at=at,
        reason=reason,
    )
    said = f"{claim.id}:{handed_in.isoformat()}"
    left = leaver_returns.returned(
        db,
        tenant_id,
        leaver_returns.CLAIM,
        claim.claimant_party_id,
        claim.id,
        claim.reference or "",
        said,
        at,
    )
    if not left and _tell is not None:
        _tell(
            db,
            tenant_id,
            claim.claimant_party_id,
            claim.reference or "",
            days,
            said,
        )
    return True


JOB: Final = "expenses.expire_claims"


def expire_claims_job(sessions: Any, scope: Any, run_context: Any) -> Any:
    now = run_context.started_at
    with sessions.transaction() as db:
        days = resolve(db, CLAIM_EXPIRY_DAYS, tenant_id=scope.tenant_id)
        found = waited_too_long(db, scope.tenant_id, days, now) if days > 0 else []
    returned = 0
    for claim_id, run_id in found:
        try:  # one claim's fault is its own
            with sessions.transaction() as db:
                returned += expire(db, scope.tenant_id, claim_id, run_id, days, now)
        except Exception:
            logger.exception("expenses: a claim could not be given back")
    outcome = getattr(sys.modules[type(run_context).__module__], "JobOutcome")  # noqa: B009
    return outcome(detail=f"returned {returned}", counters={"returned": returned})


__all__ = ["JOB", "expire", "expire_claims_job", "use_teller", "waited_too_long"]
