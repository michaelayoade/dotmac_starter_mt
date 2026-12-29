"""Who besides its owner may open a receipt the claimant added to a line."""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

from dotmac_approvals import KernelPeople, StepKind, waiting_for
from dotmac_files import RecordFiles
from dotmac_kernel.cache import TenantScope
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_expenses.approval import CLAIM_PROCESS
from dotmac_expenses.models import ExpenseClaimLine


def _may_see(
    db: Session,
    *,
    scope: TenantScope,
    person_id: UUID,
    holds: Callable[[str], bool],
    record_id: UUID,
) -> bool:
    claim_id = db.scalar(
        select(ExpenseClaimLine.claim_id).where(
            ExpenseClaimLine.tenant_id == scope.tenant_id,
            ExpenseClaimLine.id == record_id,
        )
    )
    if claim_id is None:
        return False
    if holds("expenses.claims.read"):
        return True
    return any(
        item.subject_id == str(claim_id) and item.kind != StepKind.TASK
        for item in waiting_for(
            db,
            tenant_id=scope.tenant_id,
            person_id=person_id,
            declarations={CLAIM_PROCESS.code: CLAIM_PROCESS},
            people=KernelPeople(db, scope.tenant_id),
        )
    )


RECEIPTS_OF_LINES = RecordFiles("expenses.claim_line", _may_see)


def _may_see_received(
    db: Session,
    *,
    scope: TenantScope,
    person_id: UUID,
    holds: Callable[[str], bool],
    record_id: UUID,
) -> bool:
    """While a claim another application sent waits, its receipts are with it."""
    return holds("expenses.claim_received.read")


RECEIPTS_OF_RECEIVED = RecordFiles("expenses.claim_received", _may_see_received)
