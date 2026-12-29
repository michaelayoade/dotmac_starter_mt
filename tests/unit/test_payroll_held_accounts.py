"""A pay structure version holds a ledger account only while it is in use (K1,
K2). Made-up data."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_kernel.models import Base, Party, Tenant
from dotmac_kernel.money import Money
from dotmac_payroll import (
    EmployeeComponentInput,
    PayRuleInput,
    calculate_employee_payroll,
    create_payroll_run,
    held_accounts,
    publish_pay_structure_revision,
)
from dotmac_payroll.models import TENANT_MODELS, EmployeePayAssignment, PayStructure
from dotmac_payroll.records import Payslip
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from tests.unit.test_payroll_service import (
    NGN,
    NOW,
    _as_an_action,  # noqa: F401 - a run's status is moved by hand here
    _configured_payroll,
    _tenant,
)

_OLD, _NEW = "ledger:employee-payable", "ledger:new-payable"


@pytest.fixture
def db() -> Session:
    """With the payslips and the people, which ``held`` reads."""
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_payroll": None}},
    )
    Base.metadata.create_all(
        engine,
        tables=[
            Tenant.__table__,
            Party.__table__,
            Payslip.__table__,
            *(model.__table__ for model in TENANT_MODELS),
        ],
    )
    session = Session(engine)
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


@pytest.fixture(autouse=True)
def _today(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(held_accounts, "company_day", lambda *a: date(2026, 8, 19))


def _second_version(session: Session, tenant_id, structure, base) -> None:
    publish_pay_structure_revision(
        session,
        tenant_id=tenant_id,
        structure_id=structure.id,
        version=2,
        effective_from=date(2026, 9, 1),
        effective_to=None,
        net_payable_account_ref=_NEW,
        rules=(
            PayRuleInput(
                component_id=base.id,
                sequence=1,
                calculation_method="input",
                fixed_amount=None,
                rate=None,
                basis_component_ids=(),
                prorates=True,
            ),
        ),
        published_by_id=uuid4(),
        published_at=NOW,
    )


def test_k1_a_replaced_version_nobody_is_on_holds_nothing(db: Session) -> None:
    tenant = _tenant(db)
    base, _, _, structure, _, assignment = _configured_payroll(db, tenant.id)
    _second_version(db, tenant.id, structure, base)

    # somebody is still on the old version
    assert _OLD in held_accounts.held(db, tenant.id)

    assignment.status = "ended"
    db.flush()
    found = held_accounts.held(db, tenant.id)
    assert _OLD not in found
    assert found[_NEW] == ("a pay structure's net pay", True)


def test_somebody_who_left_unpaid_is_neither_named_nor_dated(db: Session) -> None:
    tenant = _tenant(db)
    base, _, _, structure, _, assignment = _configured_payroll(db, tenant.id)
    _second_version(db, tenant.id, structure, base)
    assignment.effective_to = date(2026, 7, 31)
    db.flush()

    who = held_accounts.held(db, tenant.id)[_OLD][0]

    assert who.endswith(" (somebody who left is not yet paid)")
    assert assignment.employee_ref not in who and "2026" not in who


def test_k2_a_run_not_yet_final_holds_its_versions_accounts(db: Session) -> None:
    tenant = _tenant(db)
    base, _, deduction, structure, _, assignment = _configured_payroll(db, tenant.id)
    run = create_payroll_run(
        db,
        tenant_id=tenant.id,
        run_ref="PAYRUN-HELD",
        period_start=date(2026, 7, 1),
        period_end=date(2026, 7, 31),
        currency=NGN,
        created_by_id=uuid4(),
        created_at=NOW,
    )
    calculate_employee_payroll(
        db,
        tenant_id=tenant.id,
        run_id=run.id,
        employee_ref="employee:opaque-1",
        proration_factor=Decimal("1"),
        inputs=(
            EmployeeComponentInput(
                component_id=base.id,
                amount=Money.of("1000", NGN),
                evidence_ref="compensation:1",
            ),
            EmployeeComponentInput(
                component_id=deduction.id,
                amount=Money.of("100", NGN),
                evidence_ref="tax-determination:3",
            ),
        ),
        calculated_at=NOW,
    )
    _second_version(db, tenant.id, structure, base)
    assignment.status = "ended"
    db.flush()
    assert _OLD in held_accounts.held(db, tenant.id)

    run.status = "cancelled"
    db.flush()
    assert _OLD not in held_accounts.held(db, tenant.id)


def test_h2_a_retired_component_holds_nothing(db: Session) -> None:
    tenant = _tenant(db)
    base, *_ = _configured_payroll(db, tenant.id)
    account = base.expense_account_ref
    assert account in held_accounts.held(db, tenant.id)

    # retired, and no structure version still in use names it
    base.status = "retired"
    for model in (EmployeePayAssignment, PayStructure):
        for row in db.scalars(select(model)):
            row.status = "ended" if model is EmployeePayAssignment else "retired"
    db.flush()

    assert account not in held_accounts.held(db, tenant.id)


def test_e1_a_version_is_held_until_its_months_are_paid(db: Session) -> None:
    tenant = _tenant(db)
    base, _, _, structure, _, assignment = _configured_payroll(db, tenant.id)
    _second_version(db, tenant.id, structure, base)

    # everybody moved on; no run for those months is final yet
    assignment.effective_to = date(2026, 7, 31)
    db.flush()
    assert _OLD in held_accounts.held(db, tenant.id)


def test_e3_one_persons_final_pay_frees_nobody_elses_months(db: Session) -> None:
    tenant = _tenant(db)
    base, _, _, structure, _, assignment = _configured_payroll(db, tenant.id)
    _second_version(db, tenant.id, structure, base)
    assignment.effective_to = date(2026, 7, 31)
    # somebody else was paid, later: that says nothing about this person
    run = create_payroll_run(
        db,
        tenant_id=tenant.id,
        run_ref="PAYRUN-E3",
        period_start=date(2026, 8, 1),
        period_end=date(2026, 8, 31),
        currency=NGN,
        created_by_id=uuid4(),
        created_at=NOW,
    )
    run.status = "finalized"
    db.flush()
    assert _OLD in held_accounts.held(db, tenant.id)


def test_e5_somebody_gone_before_the_first_run_holds_nothing(db: Session) -> None:
    tenant = _tenant(db)
    base, _, _, structure, _, assignment = _configured_payroll(db, tenant.id)
    _second_version(db, tenant.id, structure, base)
    assignment.effective_to = date(2026, 5, 31)
    run = create_payroll_run(
        db,
        tenant_id=tenant.id,
        run_ref="PAYRUN-E5",
        period_start=date(2026, 7, 1),
        period_end=date(2026, 7, 31),
        currency=NGN,
        created_by_id=uuid4(),
        created_at=NOW,
    )
    db.flush()
    # no final run yet: they may still be paid for May
    assert _OLD in held_accounts.held(db, tenant.id)
    run.status = "finalized"
    db.flush()
    assert _OLD not in held_accounts.held(db, tenant.id)


def test_w1_a_cancelled_runs_payslip_keeps_no_version(db: Session) -> None:
    tenant = _tenant(db)
    base, _, _, structure, _, assignment = _configured_payroll(db, tenant.id)
    _second_version(db, tenant.id, structure, base)
    assignment.effective_to = date(2026, 5, 31)
    final = create_payroll_run(
        db,
        tenant_id=tenant.id,
        run_ref="PAYRUN-W1",
        period_start=date(2026, 7, 1),
        period_end=date(2026, 7, 31),
        currency=NGN,
        created_by_id=uuid4(),
        created_at=NOW,
    )
    final.status = "finalized"
    dropped = create_payroll_run(
        db,
        tenant_id=tenant.id,
        run_ref="PAYRUN-W1-DROPPED",
        period_start=date(2026, 5, 1),
        period_end=date(2026, 5, 31),
        currency=NGN,
        created_by_id=uuid4(),
        created_at=NOW,
    )
    result = calculate_employee_payroll(
        db,
        tenant_id=tenant.id,
        run_id=dropped.id,
        employee_ref="employee:opaque-1",
        proration_factor=Decimal("1"),
        inputs=(
            EmployeeComponentInput(
                component_id=base.id,
                amount=Money.of("1000", NGN),
                evidence_ref="compensation:1",
            ),
        ),
        calculated_at=NOW,
    )
    db.add(
        Payslip(
            tenant_id=tenant.id,
            calculation_id=result.id,
            employee_ref="employee:opaque-1",
            period_start=date(2026, 5, 1),
            period_end=date(2026, 5, 31),
            days_note="",
            run_id=dropped.id,
            reversed_at=NOW,
        )
    )
    dropped.status = "cancelled"
    db.flush()
    # taken back on a run that was cancelled: nothing is to be paid again
    assert _OLD not in held_accounts.held(db, tenant.id)


def test_a2_a_month_taken_back_keeps_its_version(db: Session) -> None:
    tenant = _tenant(db)
    base, _, _, structure, _, assignment = _configured_payroll(db, tenant.id)
    _second_version(db, tenant.id, structure, base)
    assignment.effective_to = date(2026, 5, 31)
    final = create_payroll_run(
        db,
        tenant_id=tenant.id,
        run_ref="PAYRUN-A2",
        period_start=date(2026, 7, 1),
        period_end=date(2026, 7, 31),
        currency=NGN,
        created_by_id=uuid4(),
        created_at=NOW,
    )
    final.status = "finalized"
    back = create_payroll_run(
        db,
        tenant_id=tenant.id,
        run_ref="PAYRUN-A2-BACK",
        period_start=date(2026, 5, 1),
        period_end=date(2026, 5, 31),
        currency=NGN,
        created_by_id=uuid4(),
        created_at=NOW,
    )
    result = calculate_employee_payroll(
        db,
        tenant_id=tenant.id,
        run_id=back.id,
        employee_ref="employee:opaque-1",
        proration_factor=Decimal("1"),
        inputs=(
            EmployeeComponentInput(
                component_id=base.id,
                amount=Money.of("1000", NGN),
                evidence_ref="compensation:1",
            ),
        ),
        calculated_at=NOW,
    )
    db.add(
        Payslip(
            tenant_id=tenant.id,
            calculation_id=result.id,
            employee_ref="employee:opaque-1",
            period_start=date(2026, 5, 1),
            period_end=date(2026, 5, 31),
            days_note="",
            run_id=back.id,
            reversed_at=NOW,
        )
    )
    back.status = "finalized"
    db.flush()
    # taken back and not made again: it is still to be paid on this version
    assert _OLD in held_accounts.held(db, tenant.id)
