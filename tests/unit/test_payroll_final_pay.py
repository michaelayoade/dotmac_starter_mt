"""Final pay: unused leave valued from the whole month, loans within the limit."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_kernel.audit_record import _steps_by_action
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.money import Currency, Money
from dotmac_kernel.settings_models import DomainSetting
from dotmac_payroll import books, pay, service
from dotmac_payroll.contracts import PayComponentInput, PayRuleInput
from dotmac_payroll.models import PayrollCalculation, PayrollCalculationLine, PayrollRun
from dotmac_payroll.ports import (
    DAYS_SOURCES,
    FINAL_LEAVE,
    DaysSource,
    FinalLeave,
    LeaveOwed,
    PayDays,
)
from dotmac_payroll.records import ComponentSource, Loan, Payslip, Source
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

_MONEY = Currency("XTS", 2)


class _Booked:
    """Stands in for the ledger: keeps nothing, refuses nothing."""

    def book(self, db, **kwargs):
        return "made-up"

    def reverse(self, db, **kwargs):
        return "made-up"


@pytest.fixture(autouse=True)
def _as_an_action() -> Iterator[None]:
    tables = [PayrollRun.__table__, Loan.__table__, Payslip.__table__]
    with _steps_by_action(tables, tables):
        yield


@pytest.fixture
def chosen() -> dict[str, object]:
    """Settings this test changes; every other one is its default."""
    return {}


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch, chosen: dict[str, object]) -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_payroll": None}},
    )
    DomainSetting.__table__.create(engine)  # the company's zone
    Base.metadata.create_all(
        engine,
        tables=[
            table
            for table in Base.metadata.sorted_tables
            if table.schema == "mod_payroll" or table.name in ("tenants", "parties")
        ],
    )
    ports = {
        DAYS_SOURCES: DaysSource("made-up", lambda *a: PayDays(Decimal("0.5"), "half")),
        FINAL_LEAVE: FinalLeave(
            "made-up",
            lambda *a: LeaveOwed(Decimal(4), 20, "working days"),
            lambda *a: None,
            lambda *a: None,
        ),
    }
    monkeypatch.setattr(pay, "_one", lambda point, what: ports[point])
    monkeypatch.setattr(pay, "_record", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        pay,
        "resolve",
        lambda db, spec, **kwargs: chosen.get(spec.key, spec.default),
        raising=True,
    )
    monkeypatch.setattr(books, "bound_ledger", _Booked)
    with Session(engine) as session:
        yield session
    engine.dispose()


def _paid_person(
    db: Session,
    *,
    leave_component: bool = True,
    second_leave: bool = False,
    levy: bool = False,
) -> tuple[Tenant, str]:
    """1000 a month, a component for unused leave and one for loans."""
    tenant = Tenant(slug=f"tenant-{uuid4().hex[:8]}", name="Tenant")
    db.add(tenant)
    db.flush()
    person, actor, now = str(uuid4()), uuid4(), datetime.now(UTC)
    structure = service.create_pay_structure(
        db, tenant_id=tenant.id, code="made_up", name="Made up", currency=_MONEY
    )
    rows = [("basic", "earning", "fixed", True)]
    if leave_component:
        rows.append(("leave", "earning", "input", False))
    if second_leave:
        rows.append(("leave_too", "earning", "input", False))
    rows.append(("loans", "deduction", "input", False))
    if levy:
        # A deduction that stands after the loans line.
        rows.append(("levy", "deduction", "fixed", True))
    rules = []
    for order, (code, kind, method, prorates) in enumerate(rows, 1):
        component = service.create_pay_component(
            db,
            tenant_id=tenant.id,
            command=PayComponentInput(
                component_code=code,
                name=code,
                kind=kind,
                expense_account_ref="made-up",
                liability_account_ref="made-up",
                liability_destination_ref="made-up",
            ),
        )
        rules.append(
            PayRuleInput(
                component_id=component.id,
                sequence=order,
                calculation_method=method,
                fixed_amount=Money(Decimal(1000), _MONEY)
                if method == "fixed"
                else None,
                rate=None,
                basis_component_ids=(),
                prorates=prorates,
                settlement_mode="internal_recovery" if code == "loans" else "external",
            )
        )
    revision = service.publish_pay_structure_revision(
        db,
        tenant_id=tenant.id,
        structure_id=structure.id,
        version=1,
        effective_from=date(2030, 1, 1),
        effective_to=None,
        net_payable_account_ref="made-up",
        rules=tuple(rules),
        published_by_id=actor,
        published_at=now,
    )
    service.assign_employee_pay_structure(
        db,
        tenant_id=tenant.id,
        employee_ref=person,
        revision_id=revision.id,
        effective_from=date(2030, 1, 1),
        effective_to=None,
        source_ref="made-up",
        source_version="1",
    )
    for code, source in (("leave", Source.UNUSED_LEAVE), ("loans", Source.LOANS)):
        if code != "leave" or leave_component:
            db.add(
                ComponentSource(tenant_id=tenant.id, component_code=code, source=source)
            )
    if second_leave:
        db.add(
            ComponentSource(
                tenant_id=tenant.id,
                component_code="leave_too",
                source=Source.UNUSED_LEAVE,
            )
        )
    db.flush()
    return tenant, person


def _lent(db: Session, tenant: Tenant, person: str, principal: int) -> Loan:
    loan = pay.make_loan(
        db,
        tenant_id=tenant.id,
        actor=uuid4(),
        employee_ref=person,
        purpose="made up",
        currency=_MONEY,
        principal=Decimal(principal),
        interest="none",
        yearly_percent=Decimal(0),
        months=12,
        # Starts after the last pay, and is taken from it all the same.
        first_day=date(2030, 9, 1),
    )
    other = uuid4()
    pay.approve_loan(db, tenant_id=tenant.id, actor=other, loan_id=loan.id)
    pay.pay_out_loan(
        db,
        tenant_id=tenant.id,
        actor=other,
        loan_id=loan.id,
        on=date(2030, 1, 1),
        reference="made-up",
    )
    return loan


def _final(db: Session, tenant: Tenant, person: str) -> pay.Proposed:
    return pay.propose_run(
        db,
        tenant_id=tenant.id,
        actor=uuid4(),
        run_ref=f"made-up-{uuid4().hex[:6]}",
        period_start=date(2030, 6, 1),
        period_end=date(2030, 6, 30),
        currency=_MONEY,
        only=(person,),
        final_day=date(2030, 6, 14),
    )


def _lines(db: Session, run_id) -> dict[str, Decimal]:
    rows = db.scalars(
        select(PayrollCalculationLine)
        .join(
            PayrollCalculation,
            PayrollCalculation.id == PayrollCalculationLine.calculation_id,
        )
        .where(PayrollCalculation.run_id == run_id)
    )
    return {row.component_name: row.amount for row in rows}


def test_unused_leave_is_valued_on_the_whole_month(db: Session) -> None:
    tenant, person = _paid_person(db)
    made = _final(db, tenant, person)
    # Half the month is paid; a leave day is a twentieth of the whole 1000.
    assert _lines(db, made.run_id) == {"basic": 500, "leave": 200, "loans": 0}


def test_unused_leave_not_paid_when_the_company_says_so(
    db: Session, chosen: dict[str, object]
) -> None:
    chosen["pay_unused_leave"] = False
    tenant, person = _paid_person(db)
    assert _lines(db, _final(db, tenant, person).run_id)["leave"] == 0


def test_two_components_never_pay_the_same_leave(db: Session) -> None:
    tenant, person = _paid_person(db, second_leave=True)
    proposed = _final(db, tenant, person)
    assert not proposed.made
    assert "Two components pay the same leave" in proposed.refused[0][1]


def test_no_component_for_unused_leave_refuses(db: Session) -> None:
    tenant, person = _paid_person(db, leave_component=False)
    made = _final(db, tenant, person)
    assert made.made == 0
    assert "unused leave" in made.refused[0][1]


@pytest.mark.parametrize(("to_net", "taken"), [(False, 231), (True, 700)])
def test_a_loan_is_taken_within_the_limit_and_the_rest_stays(
    db: Session, chosen: dict[str, object], to_net: bool, taken: int
) -> None:
    chosen["leaver_loans_up_to_net_pay"] = to_net
    tenant, person = _paid_person(db)
    loan = _lent(db, tenant, person, 5000)
    assert _lines(db, _final(db, tenant, person).run_id)["loans"] == taken
    # Nothing is written off: it is still owed until money comes back.
    assert pay.owed(db, loan) == 5000


def test_the_share_counts_a_deduction_that_stands_after_the_loans(
    db: Session, chosen: dict[str, object]
) -> None:
    """Gross 700, 90 percent is 630; the levy of 500 leaves 130 for the loan."""
    chosen["loan_limit_percent"] = 90
    tenant, person = _paid_person(db, levy=True)
    _lent(db, tenant, person, 5000)
    lines = _lines(db, _final(db, tenant, person).run_id)
    assert (lines["loans"], lines["levy"]) == (130, 500)


def test_an_instalment_that_finds_no_room_is_said_to_stay_open(db: Session) -> None:
    """33 percent of 700 is 231 and the levy takes 500: nothing is left."""
    tenant, person = _paid_person(db, levy=True)
    _lent(db, tenant, person, 5000)
    assert _lines(db, _final(db, tenant, person).run_id)["loans"] == 0
    slip = db.scalar(select(Payslip))
    assert "due, no room this month, it stays open" in slip.days_note


def test_final_pay_is_for_one_person(db: Session) -> None:
    tenant, _ = _paid_person(db)
    with pytest.raises(pay.Refused):
        pay.propose_run(
            db,
            tenant_id=tenant.id,
            actor=uuid4(),
            run_ref="made-up",
            period_start=date(2030, 6, 1),
            period_end=date(2030, 6, 30),
            currency=_MONEY,
            final_day=date(2030, 6, 14),
        )


def _ordinary_month_posted(db: Session, tenant: Tenant, person: str) -> None:
    """The whole month is paid before the final pay is made."""
    made = pay.propose_run(
        db,
        tenant_id=tenant.id,
        actor=uuid4(),
        run_ref="made-up-ordinary",
        period_start=date(2030, 6, 1),
        period_end=date(2030, 6, 30),
        currency=_MONEY,
        only=(person,),
    )
    run = db.get(PayrollRun, made.run_id)
    run.status = "finalized"
    db.flush()


def test_a_month_already_paid_gets_only_what_is_left(db: Session) -> None:
    tenant, person = _paid_person(db)
    _ordinary_month_posted(db, tenant, person)
    assert _lines(db, _final(db, tenant, person).run_id) == {
        "basic": 0,
        "leave": 200,
        "loans": 0,
    }


def test_too_much_paid_is_said_and_nothing_is_taken(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant, person = _paid_person(db)
    whole = DaysSource("made-up", lambda *a: PayDays(Decimal(1), "whole"))
    stand_in = pay._one
    monkeypatch.setattr(
        pay,
        "_one",
        lambda point, what: whole if point == DAYS_SOURCES else stand_in(point, what),
    )
    _ordinary_month_posted(db, tenant, person)
    monkeypatch.setattr(pay, "_one", stand_in)
    made = _final(db, tenant, person)
    assert made.made == 0
    assert "500" in made.refused[0][1]
