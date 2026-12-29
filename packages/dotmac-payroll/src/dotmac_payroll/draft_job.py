"""The month's salary run drafted by itself, on the day the company sets. It is
a draft like any other: a person checks, approves and posts it, and nothing is
paid or booked by this. What could not be worked out stands on the run."""

from __future__ import annotations

import sys
from datetime import UTC, date, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.display import company_currency, company_day
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.money import registered_currency
from dotmac_kernel.notice_road import NoticeDeclaration, raise_notice
from dotmac_kernel.role_rights import current_staff
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_payroll import pay, service
from dotmac_payroll.models import PayrollRun
from dotmac_payroll.pay import NOBODY
from dotmac_payroll.records import Payslip
from dotmac_payroll.settings import DRAFT_DAY, SECOND_PERSON
from dotmac_payroll.web import PROPOSE

NOTICE: Final = NoticeDeclaration(
    code="payroll.month_draft",
    label="The month's salary run was, or was not, drafted",
    variables=("month", "said"),
    audiences=("salary_preparers",),
    outside=(),
    sample={"month": "2026-03", "said": "drafted Pay 2026-03: 40 payslips"},
)


TEXT: Final = MessageText(NOTICE.code, "Salary run for {month}", "{month}: {said}")


def month_of(day: date) -> tuple[date, date]:
    first = day.replace(day=1)
    return first, (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)


def _has_the_month(db: Session, tenant_id: UUID, first: date, last: date) -> bool:
    """A run of the month is there: somebody's draft, or one for more than a
    leaver or a correction."""
    runs = db.scalars(
        select(PayrollRun.id).where(
            PayrollRun.tenant_id == tenant_id,
            PayrollRun.status != "cancelled",
            PayrollRun.period_start <= last,
            PayrollRun.period_end >= first,
        )
    ).all()
    for run_id in runs:
        slips = db.execute(
            select(Payslip.final_day, Payslip.corrects_id).where(
                Payslip.tenant_id == tenant_id, Payslip.run_id == run_id
            )
        ).all()
        if not slips or any(f is None and c is None for f, c in slips):
            return True
    return False


def _tell(db: Session, tenant_id: UUID, said: str, now: datetime) -> None:
    """Whoever prepares salaries, once a month for each outcome, so nobody
    waits for a draft that never comes."""
    month = f"{company_day(db, tenant_id, now):%Y-%m}"
    holders = current_staff(db, tenant_id, code=PROPOSE).subquery()
    raise_notice(
        db,
        tenant_id,
        NOTICE.code,
        key=f"{NOTICE.code}:{month}:{'not' if said.startswith('not') else 'drafted'}",
        values={"month": month, "said": said},
        audiences={"salary_preparers": sorted(db.scalars(select(holders.c[0])))},
        now=now,
    )


def draft_month(db: Session, tenant_id: UUID, now: datetime) -> str:
    """What was done, in words for the job's record; empty while there is
    nothing to do. The name of the run keeps a cancelled draft from coming
    back."""
    said = _draft(db, tenant_id, now)
    if said:
        _tell(db, tenant_id, said, now)
    return said


def _draft(db: Session, tenant_id: UUID, now: datetime) -> str:
    on = int(resolve(db, DRAFT_DAY, tenant_id=tenant_id))
    today = company_day(db, tenant_id, now)
    if not on or today.day < on:
        return ""
    first, last = month_of(today)
    name = f"Pay {first:%Y-%m}"
    if db.scalar(
        select(PayrollRun.id).where(
            PayrollRun.tenant_id == tenant_id, PayrollRun.run_ref == name
        )
    ) or _has_the_month(db, tenant_id, first, last):
        return ""
    currency = registered_currency(company_currency(db, tenant_id))
    if currency is None:
        return "not drafted: the company has no currency"
    try:
        with db.begin_nested():
            made = pay.propose_run(
                db,
                tenant_id=tenant_id,
                actor=NOBODY,
                run_ref=name,
                period_start=first,
                period_end=last,
                currency=currency,
                keep_when_missing=True,
            )
    except (
        service.PayrollConflict,
        service.PayrollNotFound,
        service.PayrollRuleViolation,
    ) as exc:
        return f"not drafted: {exc}"
    said = f"drafted {name}: {made.made} payslips, {len(made.refused)} without"
    if resolve(db, SECOND_PERSON, tenant_id=tenant_id):
        said += ". One person checks it and another approves it"
    return said


def tell_take_backs_job(session: Session, scope: Any, run_context: Any) -> Any:
    told = pay.tell_take_backs_again(session, scope.tenant_id)
    outcome = getattr(sys.modules[type(run_context).__module__], "JobOutcome")  # noqa: B009
    return outcome(detail=f"{told} told again" if told else "nobody to tell")


def draft_job(session: Session, scope: Any, run_context: Any) -> Any:
    said = draft_month(session, scope.tenant_id, datetime.now(UTC))
    outcome = getattr(sys.modules[type(run_context).__module__], "JobOutcome")  # noqa: B009
    return outcome(detail=said or "nothing to draft")


__all__ = [
    "NOBODY",
    "NOTICE",
    "draft_job",
    "draft_month",
    "month_of",
    "tell_take_backs_job",
]
