"""People's answers to payroll: every field carried over, refusals in payroll's
own words, private addresses never printed, another company's staff refused.
Written new, not run."""

from __future__ import annotations

import importlib
from contextlib import nullcontext
from dataclasses import fields
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.audit_record import _steps_by_action
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payroll import pay, payroll_days, service
from dotmac_payroll.models import (
    EmployeePayAssignment,
    PayrollCalculation,
    PayrollRun,
)
from dotmac_payroll.ports import DAYS_SOURCES, DaysSource
from dotmac_payroll.records import Payslip
from dotmac_payroll.service import PayrollRuleViolation
from dotmac_people import PayslipStaff, WorkRefused, payslip_address
from dotmac_people.records import (
    EncashStatus,
    LeaveEncashment,
    LeaveRequest,
    LeaveStatus,
    Suspension,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit import test_payroll_final_pay as road
from tests.unit import test_people_leave as people

facts = importlib.import_module("dotmac_people.payroll_fact_calls")

chosen, paid_db, staff_db = road.chosen, road.db, people.db
_as_an_action = road._as_an_action
_JUNE = (date(2030, 6, 1), date(2030, 6, 30))
_NOT_ON = "This person is not on the staff."


@pytest.mark.parametrize(("theirs", "ours"), payroll_days._SHAPES)
def test_every_field_is_carried_over(theirs: type, ours: type) -> None:
    names = [f.name for f in fields(theirs)]
    assert names == [f.name for f in fields(ours)]
    said = {name: Decimal(n + 1) for n, name in enumerate(names)}
    found = payroll_days._people(lambda: theirs(**said))
    assert type(found) is ours
    assert {name: getattr(found, name) for name in names} == said


def test_no_shape_of_people_has_a_start_value() -> None:
    for theirs, _ in payroll_days._SHAPES:
        with pytest.raises(TypeError):
            theirs()


def test_a_refusal_is_payrolls_own_with_the_same_words() -> None:
    def refuses() -> None:
        raise WorkRefused("This person is not on the staff.")

    with pytest.raises(PayrollRuleViolation) as caught:
        payroll_days._people(refuses)
    assert type(caught.value) is PayrollRuleViolation
    assert str(caught.value) == "This person is not on the staff."


def test_an_address_is_not_printed() -> None:
    shape = PayslipStaff(
        employee_id=uuid4(),
        person=uuid4(),
        name="Ada Obi",
        joined=date(2026, 1, 1),
        address="one@private.example",
        since=None,
        waiting="two@private.example",
        answered="three@private.example",
        link_shut=False,
        forgiven=0,
        over=False,
    )
    assert "private.example" not in repr(shape)


@pytest.mark.parametrize("write", ["write", "answered"])
def test_an_address_write_refuses_another_companys_staff(write: str) -> None:
    row = SimpleNamespace(tenant_id=uuid4(), payslip_address_answered=None)
    db = SimpleNamespace(get=lambda *a, **k: row, flush=lambda: None)
    said = ("a@x.example",) if write == "answered" else ()
    with pytest.raises(WorkRefused):
        getattr(payslip_address, write)(db, uuid4(), uuid4(), *said)
    assert row.payslip_address_answered is None


@pytest.mark.parametrize("name", ["leave_paid", "leave_returned", "encash_paid"])
def test_a_leave_write_refuses_who_is_not_this_companys(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    monkeypatch.setattr(facts, "_staff", lambda *a: None)
    days = () if name == "leave_returned" else (Decimal(1),)
    with pytest.raises(WorkRefused):
        getattr(facts, name)(None, uuid4(), uuid4(), str(uuid4()), uuid4(), *days)


def test_one_refused_person_never_undoes_the_others(
    paid_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = paid_db
    tenant, person = road._paid_person(db)
    second = str(uuid4())
    revision = db.scalar(select(EmployeePayAssignment.revision_id))
    service.assign_employee_pay_structure(
        db,
        tenant_id=tenant.id,
        employee_ref=second,
        revision_id=revision,
        effective_from=date(2030, 1, 1),
        effective_to=None,
        source_ref="made-up",
        source_version="1",
    )
    first, other = sorted([person, second])

    def their_days(db: object, tenant_id: object, ref: str, *a: object, **k: object):
        if ref == first:
            raise WorkRefused(_NOT_ON)
        return facts.StaffPaidDays(Decimal("0.5"), "half", 30)

    # payroll's real wrapper, over a stand-in for People's answer only
    source = DaysSource("people", payroll_days.paid_days)
    before = pay._one
    monkeypatch.setattr(
        pay,
        "_one",
        lambda point, what: source if point == DAYS_SOURCES else before(point, what),
    )
    monkeypatch.setattr(
        payroll_days, "_working", stand_in(payroll_days._working, lambda *a: False)
    )
    monkeypatch.setattr(
        payroll_days,
        "payroll_facts",
        SimpleNamespace(paid_days=their_days, pay_changes=lambda *a: ()),
    )
    made = pay.propose_run(
        db,
        tenant_id=tenant.id,
        actor=uuid4(),
        run_ref="june",
        period_start=_JUNE[0],
        period_end=_JUNE[1],
        currency=road._MONEY,
    )
    assert made.made == 1
    assert made.refused == ((first, _NOT_ON),)
    run = db.get(PayrollRun, made.run_id)
    assert run.left_out == [[first, _NOT_ON]]
    (slip,) = db.scalars(select(Payslip)).all()
    assert slip.employee_ref == other
    (worked,) = db.scalars(select(PayrollCalculation)).all()
    assert worked.employee_ref == other
    assert road._lines(db, made.run_id)["basic"] == Decimal("500.00")

    # approving a leave of a paid month goes on
    monkeypatch.setattr(payroll_days, "resolve", lambda *a, **k: 12)
    monkeypatch.setattr(
        payroll_days,
        "paid_months",
        stand_in(payroll_days.paid_months, lambda *a: [_JUNE]),
    )
    monkeypatch.setattr(
        payroll_days,
        "outstanding",
        lambda db, tenant_id, ref, start, end, source: source.days(
            db, tenant_id, ref, start, end
        ),
    )
    found = payroll_days._changed_months(db, tenant.id, first, *_JUNE)
    assert found == [(*_JUNE, False)]


def _on_the_staff(db: Session):
    tenant = people._tenant(db)
    employee, kind = people._staff(db, tenant)
    employee.date_of_joining = date(2030, 1, 1)
    kind.unpaid = True
    db.flush()
    return tenant, employee, kind


def _leave(db: Session, tenant, employee, kind, on: date, half: bool) -> str:
    row = LeaveRequest(
        tenant_id=tenant.id,
        employee_id=employee.id,
        leave_type_id=kind.id,
        from_day=on,
        until_day=on,
        days=Decimal("0.5" if half else 1),
        half_day=half,
        status=LeaveStatus.APPROVED,
    )
    db.add(row)
    db.flush()
    return str(row.id)[:8]


def _suspended(db: Session, tenant, employee, first: date, last: date) -> str:
    row = Suspension(
        tenant_id=tenant.id,
        employee_id=employee.id,
        from_day=first,
        until_day=last,
        with_pay=False,
        explanation="made up",
    )
    db.add(row)
    db.flush()
    return str(row.id)[:8]


@pytest.mark.parametrize(
    (
        "working",
        "joined",
        "halves",
        "suspended",
        "note",
        "proration",
        "counted",
    ),
    [
        (
            False,
            1,
            (3,),
            True,
            "30 calendar days; employed 30; unpaid 2.5 (leave {0}, suspension {s})",
            Decimal("27.5") / 30,
            30,
        ),
        (
            True,
            1,
            (3,),
            True,
            "20 working days; employed 20; unpaid 2.5 (leave {0}, suspension {s})",
            Decimal("0.875"),
            20,
        ),
        (
            False,
            1,
            (3, 4),
            False,
            "30 calendar days; employed 30; unpaid 1.0 (leave {0}, leave {1})",
            Decimal(29) / 30,
            30,
        ),
        (
            False,
            1,
            (10,),
            True,
            "30 calendar days; employed 30; unpaid 2 (leave {0}, suspension {s})",
            Decimal(28) / 30,
            30,
        ),
        (
            False,
            17,
            (),
            False,
            "30 calendar days; employed 14",
            Decimal(14) / 30,
            30,
        ),
    ],
    ids=["calendar", "working", "two-halves", "leave-on-suspended", "joined-17th"],
)
def test_the_days_note_is_word_for_word(
    staff_db: Session,
    monkeypatch: pytest.MonkeyPatch,
    working: bool,
    joined: int,
    halves: tuple[int, ...],
    suspended: bool,
    note: str,
    proration: Decimal,
    counted: int,
) -> None:
    db = staff_db
    tenant, employee, kind = _on_the_staff(db)
    if joined != 1:
        employee.date_of_joining = date(2030, 6, joined)
    monkeypatch.setattr(
        payroll_days, "_working", stand_in(payroll_days._working, lambda *a: working)
    )
    leaves = [
        _leave(db, tenant, employee, kind, date(2030, 6, day), True) for day in halves
    ]
    held = (
        _suspended(db, tenant, employee, date(2030, 6, 10), date(2030, 6, 11))
        if suspended
        else ""
    )
    found = payroll_days.paid_days(db, tenant.id, str(employee.party_id), *_JUNE)
    assert found.note == note.format(*leaves, s=held)
    assert found.proration == proration
    assert found.counted == counted


def test_a_leave_taken_back_makes_the_note_another(
    staff_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = staff_db
    tenant, employee, kind = _on_the_staff(db)
    monkeypatch.setattr(
        payroll_days, "_working", stand_in(payroll_days._working, lambda *a: False)
    )
    _leave(db, tenant, employee, kind, date(2030, 6, 3), True)
    asked = (db, tenant.id, str(employee.party_id), *_JUNE)
    note = payroll_days.paid_days(*asked).note
    said = note + "; unused leave: 2 days, not paid by setting"
    assert pay._same_days(said, note)
    row = db.scalar(select(LeaveRequest))
    with _steps_by_action([LeaveRequest.__table__], ()):
        row.status = LeaveStatus.CANCELLED
        db.flush()
    assert not pay._same_days(said, payroll_days.paid_days(*asked).note)


def test_a_payout_comes_back_only_inside_its_company(
    staff_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = staff_db
    slip = uuid4()
    rows = []
    for _ in range(2):
        tenant, employee, kind = _on_the_staff(db)
        row = LeaveEncashment(
            tenant_id=tenant.id,
            employee_id=employee.id,
            leave_type_id=kind.id,
            year=2030,
            days=Decimal(2),
            status=EncashStatus.PAID,
            payslip_id=slip,
        )
        db.add(row)
        db.flush()
        rows.append((tenant, row))
    (ours, mine), (_, theirs) = rows
    moved: list[str] = []
    monkeypatch.setattr(
        facts, "_moving", lambda _db, step: moved.append(step) or nullcontext()
    )

    def held(row: LeaveEncashment) -> tuple[object, object]:
        db.refresh(row)
        return row.status, row.payslip_id

    with _steps_by_action([LeaveEncashment.__table__], ()):
        # a company with no payout on this payslip
        payroll_days.encash_returned(db, uuid4(), uuid4(), str(uuid4()), slip)
        assert held(mine) == held(theirs) == (EncashStatus.PAID, slip)
        assert not moved
        # its own, and a staff reference nobody has
        payroll_days.encash_returned(db, ours.id, uuid4(), str(uuid4()), slip)
    assert held(mine) == (EncashStatus.APPROVED, None)
    assert held(theirs) == (EncashStatus.PAID, slip)
    assert moved == ["take_back_paid"]


def test_two_suspensions_are_named_in_the_order_they_began(
    staff_db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Saved the later one first: the words follow the days, not the rows."""
    db = staff_db
    tenant, employee, _ = _on_the_staff(db)
    monkeypatch.setattr(
        payroll_days, "_working", stand_in(payroll_days._working, lambda *a: False)
    )
    later = _suspended(db, tenant, employee, date(2030, 6, 20), date(2030, 6, 20))
    earlier = _suspended(db, tenant, employee, date(2030, 6, 10), date(2030, 6, 10))
    found = payroll_days.paid_days(db, tenant.id, str(employee.party_id), *_JUNE)
    assert found.note == (
        "30 calendar days; employed 30; unpaid 2 "
        f"(suspension {earlier}, suspension {later})"
    )
    assert found.proration == Decimal(28) / 30
