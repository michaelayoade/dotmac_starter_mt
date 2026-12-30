"""A month's days and hours on their way to pay: worked out as a proposal for
each person, confirmed by payroll, and only then used by a payslip. Once the
payslip is posted the figures stand still."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionField, ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.record_actions import Step
from dotmac_kernel.record_kind import action
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_payroll import service
from dotmac_payroll.models import (
    EmployeePayAssignment,
    PayrollCalculation,
    PayrollRun,
    PayStructureRule,
)
from dotmac_payroll.ports import DAYS_SOURCES, LEAVERS, MonthFacts
from dotmac_payroll.records import (
    ComponentSource,
    MonthFigures,
    Payslip,
    PayslipTerms,
    Source,
)
from dotmac_payroll.settings import ABSENT_UNPAID, OWN_FIGURES_ELSE

NOT_WORKED_OUT: Final = "Not worked out: "
OWN_SAID: Final = "; confirmed by the person themselves"

_REFUSALS: Final = (
    service.PayrollConflict,
    service.PayrollNotFound,
    service.PayrollRuleViolation,
)


def _month(day: date) -> tuple[date, date]:
    first = day.replace(day=1)
    return first, (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)


def _source() -> Any:
    for source in active_contributions(DAYS_SOURCES):
        if source.month is not None:
            return source
    raise service.PayrollRuleViolation("Nothing here keeps days and hours.")


def work_out(
    db: Session, *, tenant_id: UUID, day: date
) -> tuple[list[UUID], list[tuple[str, str]]]:
    """Proposals for everybody paid in the month of ``day``: ``(rows, without)``.
    A confirmed or used row is left as it is."""
    source = _source()
    first, last = _month(day)
    refs = sorted(
        set(
            db.scalars(
                select(EmployeePayAssignment.employee_ref).where(
                    EmployeePayAssignment.tenant_id == tenant_id,
                    EmployeePayAssignment.status == "active",
                    EmployeePayAssignment.effective_from <= last,
                    (EmployeePayAssignment.effective_to.is_(None))
                    | (EmployeePayAssignment.effective_to >= first),
                )
            )
        )
    )
    held = {
        row.employee_ref: row
        for row in db.scalars(
            select(MonthFigures)
            .where(
                MonthFigures.tenant_id == tenant_id,
                MonthFigures.period_start == first,
            )
            .with_for_update()
        )
    }
    made: list[UUID] = []
    without: list[tuple[str, str]] = []
    for ref in refs:
        row = held.get(ref)
        if row is not None and row.status != "proposed":
            continue
        try:
            facts: MonthFacts = source.month(db, tenant_id, ref, first, last)
        except _REFUSALS as exc:
            # listed with why, so nobody is left out without being named
            without.append((ref, str(exc)))
            zero = Decimal(0)
            facts = MonthFacts(0, zero, zero, zero, zero, f"{NOT_WORKED_OUT}{exc}")
        if row is None:
            row = MonthFigures(
                tenant_id=tenant_id,
                employee_ref=ref,
                period_start=first,
                period_end=last,
                status="proposed",
            )
            db.add(row)
        row.counted_days = facts.counted
        row.present_days = facts.present
        row.absent_days = facts.absent
        row.unpaid_days = facts.unpaid
        row.hours = facts.hours
        row.reasons = facts.reasons[:1000] or None
        db.flush()
        if not (row.reasons or "").startswith(NOT_WORKED_OUT):
            made.append(row.id)
    return made, without


def confirmed(
    db: Session,
    tenant_id: UUID,
    employee_ref: str,
    first: date,
    last: date,
    *,
    used: bool = False,
) -> MonthFigures | None:
    """What payroll confirmed for exactly this period, under its lock. ``used``:
    also figures a posted payslip stands on, for the pay that tops it up."""
    return db.scalar(
        select(MonthFigures)
        .where(
            MonthFigures.tenant_id == tenant_id,
            MonthFigures.employee_ref == employee_ref,
            MonthFigures.period_start == first,
            MonthFigures.period_end == last,
            MonthFigures.status.in_(("confirmed", "used") if used else ("confirmed",)),
        )
        .with_for_update()
    )


def paid_by_hour(db: Session, tenant_id: UUID, employee_ref: str, on: date) -> bool:
    return (
        db.scalar(
            select(ComponentSource.id)
            .join(
                PayStructureRule,
                (PayStructureRule.tenant_id == ComponentSource.tenant_id)
                & (PayStructureRule.component_code == ComponentSource.component_code),
            )
            .join(
                EmployeePayAssignment,
                (EmployeePayAssignment.tenant_id == PayStructureRule.tenant_id)
                & (EmployeePayAssignment.revision_id == PayStructureRule.revision_id),
            )
            .where(
                ComponentSource.tenant_id == tenant_id,
                ComponentSource.source == Source.HOURS,
                (ComponentSource.ended_on.is_(None)) | (ComponentSource.ended_on > on),
                EmployeePayAssignment.employee_ref == employee_ref,
                EmployeePayAssignment.status == "active",
            )
            .limit(1)
        )
        is not None
    )


def counts(db: Session, tenant_id: UUID, employee_ref: str, on: date) -> bool:
    """Whether this person's pay reads the confirmed figures at all."""
    return bool(resolve(db, ABSENT_UNPAID, tenant_id=tenant_id)) or paid_by_hour(
        db, tenant_id, employee_ref, on
    )


def facts_now(
    db: Session, tenant_id: UUID, employee_ref: str, first: date, last: date
) -> MonthFacts:
    try:
        return _source().month(db, tenant_id, employee_ref, first, last)
    except _REFUSALS as exc:
        raise service.PayrollRuleViolation(str(exc)) from exc


def changed(row: MonthFigures, facts: MonthFacts) -> bool:
    return (row.counted_days, row.absent_days, row.unpaid_days, row.hours) != (
        facts.counted,
        facts.absent,
        facts.unpaid,
        facts.hours,
    )


def quantities(facts: MonthFacts | None, row: MonthFigures) -> dict[str, Decimal]:
    """The month's quantities a payslip is worked out on, to keep on it: as
    noted when it was made, else as confirmed."""
    if facts is None:
        return {
            "counted": Decimal(row.counted_days),
            "absent": row.absent_days,
            "unpaid": row.unpaid_days,
            "hours": row.hours,
        }
    return {
        "counted": Decimal(facts.counted),
        "absent": facts.absent,
        "unpaid": facts.unpaid,
        "hours": facts.hours,
    }


def differs(used: dict[str, Decimal], facts: MonthFacts) -> bool:
    return (used["counted"], used["absent"], used["unpaid"], used["hours"]) != (
        facts.counted,
        facts.absent,
        facts.unpaid,
        facts.hours,
    )


def _last_used(db: Any, row: MonthFigures) -> dict[str, Decimal] | None:
    """The quantities of the newest posted payslip that stands for the month."""
    said = db.scalar(
        select(PayslipTerms.worked_with)
        .join(Payslip, Payslip.id == PayslipTerms.payslip_id)
        .join(PayrollCalculation, PayrollCalculation.id == Payslip.calculation_id)
        .join(PayrollRun, PayrollRun.id == PayrollCalculation.run_id)
        .where(
            PayslipTerms.tenant_id == row.tenant_id,
            Payslip.employee_ref == row.employee_ref,
            Payslip.period_start == row.period_start,
            Payslip.period_end == row.period_end,
            Payslip.reversed_at.is_(None),
            PayrollRun.status == "finalized",
        )
        .order_by(PayrollRun.finalized_at.desc())
        .limit(1)
    )
    month = None if said is None else said.get("month")
    return None if month is None else {k: Decimal(v) for k, v in month.items()}


def mark_used(db: Session, tenant_id: UUID, run_id: UUID) -> None:
    """At posting: each payslip keeps the figures it was worked out on."""
    slips = db.scalars(
        select(Payslip)
        .join(PayrollCalculation, PayrollCalculation.id == Payslip.calculation_id)
        .where(Payslip.tenant_id == tenant_id, PayrollCalculation.run_id == run_id)
    ).all()
    for slip in slips:
        row = confirmed(
            db, tenant_id, slip.employee_ref, slip.period_start, slip.period_end
        )
        if row is None:
            if db.scalar(
                select(MonthFigures.id).where(
                    MonthFigures.tenant_id == tenant_id,
                    MonthFigures.payslip_id == slip.id,
                )
            ):
                raise service.PayrollRuleViolation(
                    "Month figures were reopened after this run was proposed: "
                    "cancel and propose again."
                )
            continue
        if row.payslip_id != slip.id:
            if not counts(db, tenant_id, slip.employee_ref, slip.period_end):
                continue
            raise service.PayrollRuleViolation(
                "Month figures were confirmed after this run was proposed: "
                "cancel and propose again."
            )
        row.status = "used"
    db.flush()


def release(db: Session, tenant_id: UUID, slip_id: UUID) -> None:
    """A reversed payslip gives its figures back."""
    for row in db.scalars(
        select(MonthFigures).where(
            MonthFigures.tenant_id == tenant_id, MonthFigures.payslip_id == slip_id
        )
    ):
        row.status, row.payslip_id = "confirmed", None
    db.flush()


def _on_a_run(db: Session, row: MonthFigures) -> bool:
    return row.payslip_id is not None and bool(
        db.scalar(
            select(Payslip.id)
            .join(PayrollCalculation, PayrollCalculation.id == Payslip.calculation_id)
            .join(PayrollRun, PayrollRun.id == PayrollCalculation.run_id)
            .where(
                Payslip.tenant_id == row.tenant_id,
                Payslip.id == row.payslip_id,
                PayrollRun.status != "cancelled",
            )
        )
    )


def _month_is_over(db: Session, row: Any) -> None:
    """Days not yet worked would be left out for good. A leaver's month is over
    after their last day."""
    last = row.period_end
    for source in active_contributions(LEAVERS):
        if source.leaving is None:  # type: ignore[attr-defined]
            continue
        day = source.leaving(db, row.tenant_id, row.employee_ref)  # type: ignore[attr-defined]
        if day is not None and row.period_start <= day < last:
            last = day
    if company_day(db, row.tenant_id, datetime.now(UTC)) <= last:
        raise ConflictError(
            f"Their days can be confirmed after {last:%-d %B}.", code="blocked"
        )


def _say_confirmed(locked: Any, row: Any) -> None:
    from sqlalchemy.orm import object_session

    db = object_session(row)
    if (row.reasons or "").startswith(NOT_WORKED_OUT):
        raise ConflictError(
            "These figures could not be worked out: work the month out again.",
            code="blocked",
        )
    _month_is_over(db, row)
    actor = UUID(locked.actor_id)
    if str(actor) == row.employee_ref:
        if resolve(db, OWN_FIGURES_ELSE, tenant_id=row.tenant_id):
            raise ConflictError(
                "Somebody else confirms your own figures.", code="blocked"
            )
        row.reasons = f"{row.reasons or ''}{OWN_SAID}"[-1000:]
    row.confirmed_by, row.confirmed_at = actor, datetime.now(UTC)


def _confirm(locked: Any, row: Any, value: Any, now: Any) -> tuple[()]:
    from sqlalchemy.orm import object_session

    if not row.hours and paid_by_hour(
        object_session(row), row.tenant_id, row.employee_ref, row.period_end
    ):
        raise ConflictError(
            "They are paid by the hour and no hours are noted: use 'Confirm no hours'.",
            code="blocked",
        )
    _say_confirmed(locked, row)
    return ()


def _confirm_none(locked: Any, row: Any, value: Any, now: Any) -> tuple[()]:
    if row.hours:
        raise ConflictError("Hours are noted: confirm them.", code="blocked")
    _say_confirmed(locked, row)
    return ()


def _reopen(locked: Any, row: Any, value: Any, now: Any) -> tuple[()]:
    from sqlalchemy.orm import object_session

    if _on_a_run(object_session(row), row):
        raise ConflictError(
            "These figures are on a salary run: cancel the run first.", code="blocked"
        )
    row.confirmed_by, row.confirmed_at, row.payslip_id = None, None, None
    row.reasons = (row.reasons or "").replace(OWN_SAID, "") or None
    return ()


STEPS: Final = {
    "confirm": Step(rule=_confirm),
    "confirm_none": Step(rule=_confirm_none),
    "reopen": Step(rule=_reopen),
}


def _work_out_month(ctx: ListContext, values: Any) -> UUID:
    try:
        made, without = work_out(
            ctx.db,
            tenant_id=ctx.tenant_id,
            day=date.fromisoformat(str(values["month_of"])),
        )
    except _REFUSALS as exc:
        raise ConflictError(str(exc), code="blocked") from exc
    if not made:
        # with nobody worked out nothing is kept, so the first reason is said
        said = without[0][1] if without else "Nothing is left to work out."
        raise ConflictError(said, code="blocked")
    return made[0]


def _names(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    held = dict(
        db.execute(
            select(MonthFigures.id, MonthFigures.employee_ref).where(
                MonthFigures.tenant_id == scope.tenant_id, MonthFigures.id.in_(ids)
            )
        ).all()
    )
    people: dict[Any, UUID] = {}
    for key, ref in held.items():
        try:
            people[key] = UUID(ref)
        except ValueError:
            continue
    named = dict(
        db.execute(
            select(Party.id, Party.display_name).where(
                Party.tenant_id == scope.tenant_id, Party.id.in_(set(people.values()))
            )
        ).all()
    )
    return {key: named.get(people.get(key), ref) for key, ref in held.items()}


NAME: Final = computed("person_name", "Name", _names)


def _since_pay(db: Any, scope: Any, ids: Any, viewer: Any) -> dict[Any, str]:
    """Of figures a payslip used: what is noted differently now, and the paid
    days where they are not those the pay stands on."""
    # here, not at the top: differences reads this file
    from dotmac_payroll import differences

    out: dict[Any, str] = {}
    sources = active_contributions(DAYS_SOURCES)
    for row in db.scalars(
        select(MonthFigures).where(
            MonthFigures.tenant_id == scope.tenant_id,
            MonthFigures.id.in_(ids),
            MonthFigures.status == "used",
        )
    ):
        try:
            facts = facts_now(
                db, row.tenant_id, row.employee_ref, row.period_start, row.period_end
            )
        except service.PayrollRuleViolation:
            continue
        used = _last_used(db, row)
        said = []
        if changed(row, facts) if used is None else differs(used, facts):
            said.append(
                f"now {facts.hours.normalize():f} hours, "
                f"{facts.absent.normalize():f} absent, "
                f"{facts.unpaid.normalize():f} unpaid"
            )
        if sources and (
            days := differences.paid_days_since(
                db,
                row.tenant_id,
                row.employee_ref,
                row.period_start,
                row.period_end,
                sources[0],
            )
        ):
            said.append(days)
        if said:
            out[row.id] = "; ".join(said)
    return out


SINCE_PAY: Final = computed("since_pay", "Changed after pay", _since_pay)

WORK_OUT: Final = action(
    "work_out_month",
    T("payroll.action.work_out_month", "Work out a month"),
    "payroll.month_figures.change",
    _work_out_month,
    ask=(
        ActionField(
            "month_of",
            T("payroll.field.month_of", "A day of the month"),
            "date",
            required=True,
        ),
    ),
    on="list",
)

__all__ = [
    "NAME",
    "STEPS",
    "WORK_OUT",
    "confirmed",
    "mark_used",
    "release",
    "work_out",
]
