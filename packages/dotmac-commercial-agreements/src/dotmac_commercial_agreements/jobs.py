"""The clock: an agreement whose term has ended is expired."""

from __future__ import annotations

from datetime import UTC, date, datetime

from dotmac_kernel.display import company_day
from dotmac_kernel.jobs import JobOutcome
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_commercial_agreements import service
from dotmac_commercial_agreements.models import Agreement, AgreementStatus

_PER_RUN = 500


def expire_ended(db: Session, scope: object, context: object) -> JobOutcome:
    """``expiry_date`` is inclusive: the day after it is the first."""
    today = company_day(db, scope.tenant_id, datetime.now(UTC))
    due = db.execute(
        select(Agreement.id, Agreement.status, Agreement.expiry_date)
        .where(
            Agreement.status.in_(
                (AgreementStatus.ACTIVE.value, AgreementStatus.SUSPENDED.value)
            ),
            Agreement.expiry_date < today,
        )
        .order_by(Agreement.expiry_date)
        .limit(_PER_RUN)
    ).all()
    for agreement_id, status, expiry in due:
        _expire(db, agreement_id, str(getattr(status, "value", status)), expiry, today)
    return JobOutcome(detail="expired", counters={"agreements": len(due)})


def _expire(
    db: Session, agreement_id: object, status: str, expiry: date, today: date
) -> None:
    service.expire(
        db,
        service.TransitionCommand(
            command_id=f"expire:{agreement_id}:{expiry.isoformat()}",
            agreement_id=agreement_id,  # type: ignore[arg-type]
            expected_status=status,
        ),
        as_of=today,
    )
