"""A salary run against the pay before it, and whoever got no payslip."""

# ruff: noqa: F811  (a fixture imported from the neighbouring test)

from __future__ import annotations

from datetime import date
from uuid import uuid4

from dotmac_payroll import compare, pay
from dotmac_payroll.models import PayrollRun
from sqlalchemy.orm import Session

from tests.unit.test_payroll_final_pay import (  # noqa: F401  (fixtures)
    _MONEY,
    _as_an_action,
    _paid_person,
    chosen,
    db,
)


def _run(db: Session, tenant, person: str, month: int) -> PayrollRun:
    made = pay.propose_run(
        db,
        tenant_id=tenant.id,
        actor=uuid4(),
        run_ref=f"made-up-{month}",
        period_start=date(2030, month, 1),
        period_end=date(2030, month, 28),
        currency=_MONEY,
        only=(person,),
    )
    return db.get(PayrollRun, made.run_id)


def test_the_first_payslip_is_marked_and_an_unchanged_one_is_not(
    db: Session,
) -> None:
    tenant, person = _paid_person(db)
    first = _run(db, tenant, person, 6)
    [(_, much, said, slip)] = compare.rows(db_ctx(db, tenant), first, 10)
    assert much and said.endswith("first payslip") and slip is not None
    first.status = "finalized"
    db.flush()
    [(_, much, said, _)] = compare.rows(
        db_ctx(db, tenant), _run(db, tenant, person, 7), 10
    )
    assert not much and "to 2030-06-28" in said


def test_who_got_no_payslip_stays_on_the_run(db: Session) -> None:
    tenant, person = _paid_person(db, leave_component=False)
    made = pay.propose_run(
        db,
        tenant_id=tenant.id,
        actor=uuid4(),
        run_ref="made-up",
        period_start=date(2030, 6, 1),
        period_end=date(2030, 6, 30),
        currency=_MONEY,
        only=(person,),
        final_day=date(2030, 6, 14),
    )
    [(ref, why)] = db.get(PayrollRun, made.run_id).left_out
    assert ref == person and why


def db_ctx(db: Session, tenant):
    from types import SimpleNamespace

    return SimpleNamespace(db=db, tenant_id=tenant.id)
