"""Hours noted after the payslip was posted: paid once, never lost; hours paid
too much are proposed as a take-back. Written from the rules; not run."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_kernel.models import Tenant
from dotmac_kernel.money import Money
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payroll import differences, month_figures, pay, service, worked
from dotmac_payroll.contracts import PayComponentInput, PayRuleInput
from dotmac_payroll.ports import DAYS_SOURCES, DaysSource, MonthFacts, PayDays
from dotmac_payroll.records import (
    AgreedAmount,
    ComponentSource,
    MonthFigures,
    PayDifference,
    Source,
)
from dotmac_payroll.settings import TAKE_BACK
from sqlalchemy import select

from tests.unit import test_payroll_differences as plus
from tests.unit import test_payroll_final_pay as road

chosen, db, _as_an_action = road.chosen, road.db, road._as_an_action
_HOURLY = {"work": worked.SourceOf(Source.HOURS, None)}


def _terms(*, on: bool) -> worked.Terms:
    return worked.Terms(
        proration=Decimal(1),
        sources=_HOURLY,
        settings={"take_back_changed_days": on},
        month={"hours": Decimal(100)},
        agreed={"work": worked.Agreed(Decimal(10), "made-up", date(2030, 1, 1))},
    )


def test_the_components_paid_by_the_hour_are_those_the_payslip_used() -> None:
    assert differences._hourly(_terms(on=True)) == ["work"]
    unused = _terms(on=True)
    unused.agreed = {}
    assert differences._hourly(unused) == []


def test_a_kept_month_takes_the_hours_as_they_are_now(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    zero = Decimal(0)
    monkeypatch.setattr(
        month_figures,
        "facts_now",
        stand_in(
            month_figures.facts_now,
            lambda *a: MonthFacts(22, zero, zero, zero, Decimal(108), ""),
        ),
    )
    source = type("S", (), {})()
    source.days = lambda *a: pay.PayDays(Decimal(1), "", counted=30)
    _, part, month = differences._part_now(
        None, uuid4(), "p", date(2030, 6, 1), date(2030, 6, 30), source, _terms(on=True)
    )
    assert (part, month) == (1, {"hours": Decimal(108)})


@pytest.mark.parametrize("on", [False, True])
def test_pay_by_the_hour_needs_the_switch(on: bool, db, chosen) -> None:
    """Refused while pay found too high can't be taken back."""
    tenant, person = _hourly_person(db, chosen, on=on)
    made = plus._month(db, tenant, person, 6, "june")
    assert made.made == (1 if on else 0)
    if not on:
        assert "Pay by the hour is not in use yet." in made.refused[0][1]


def test_late_hours_are_paid_once_and_hours_too_many_are_taken_back(
    db, chosen, noted: dict[int, Decimal]
) -> None:
    """100 paid, then 108, 105, 107: +8, then 3 too many, then +2 once the
    take-back of 3 is approved. Ten an hour."""
    tenant, person = _hourly_person(db, chosen, on=True)
    plus._posted(db, plus._month(db, tenant, person, 6, "june"))
    june = (date(2030, 6, 1), date(2030, 6, 30))
    noted[6] = Decimal(108)
    july = plus._month(db, tenant, person, 7, "july")
    plus._posted(db, july)
    (row,) = db.scalars(select(PayDifference))
    assert [Decimal(line[4]) for line in row.lines] == [80]
    noted[6] = Decimal(105)
    found = differences.outstanding(db, tenant.id, person, *june, _source(noted))
    assert isinstance(found, differences.Back)
    assert (found.net, found.hours) == (30, 3)
    # the take-back of those 3, as approved
    loan = pay.make_loan(
        db,
        tenant_id=tenant.id,
        actor=uuid4(),
        employee_ref=person,
        purpose="made up",
        currency=road._MONEY,
        principal=found.net,
        interest="none",
        yearly_percent=Decimal(0),
        months=1,
        first_day=date(2030, 8, 1),
    )
    loan.over_payslip_id, loan.status = found.payslip_id, "paid_out"
    db.add(differences.take_back_row(tenant.id, loan.id, found))
    db.flush()
    noted[6] = Decimal(107)
    again = differences.outstanding(db, tenant.id, person, *june, _source(noted))
    assert isinstance(again, differences.Due)
    assert [line[3] for line in again.lines.values()] == [20]


def test_a_run_holding_more_hours_than_are_still_due_is_not_posted(
    db, chosen, noted: dict[int, Decimal]
) -> None:
    tenant, person = _hourly_person(db, chosen, on=True)
    plus._posted(db, plus._month(db, tenant, person, 6, "june"))
    noted[6] = Decimal(108)
    july = plus._month(db, tenant, person, 7, "july")
    noted[6] = Decimal(105)
    assert differences.too_much(db, tenant.id, july.run_id, _source(noted))


@pytest.fixture
def noted() -> dict[int, Decimal]:
    """Hours of each month as they are noted now."""
    return {6: Decimal(100), 7: Decimal(100)}


def _source(noted: dict[int, Decimal]) -> DaysSource:
    zero = Decimal(0)
    return DaysSource(
        "made-up",
        lambda *a: PayDays(Decimal(1), "whole", counted=30),
        month=lambda db, tenant, ref, first, last: MonthFacts(
            22, zero, zero, zero, noted[first.month], ""
        ),
        changes=lambda db, tenant, ref, first, last, since: (
            (("attendance", uuid4(), "attendance corrected"),)
            if first.month == 6
            else ()
        ),
    )


@pytest.fixture(autouse=True)
def _ports(monkeypatch: pytest.MonkeyPatch, noted: dict[int, Decimal], request) -> None:
    if "db" not in request.fixturenames:
        return
    request.getfixturevalue("db")  # its patches first, these over them
    source, before = _source(noted), pay._one
    monkeypatch.setattr(
        pay,
        "_one",
        lambda point, what: source if point == DAYS_SOURCES else before(point, what),
    )
    monkeypatch.setattr(pay, "active_contributions", lambda point: ())
    monkeypatch.setattr(month_figures, "active_contributions", lambda point: (source,))
    for module in (differences, month_figures):
        monkeypatch.setattr(module, "resolve", pay.resolve)


def _hourly_person(db, chosen: dict[str, object], *, on: bool):
    """Ten an hour, with June and July confirmed as noted."""
    chosen[TAKE_BACK.key] = on
    tenant = Tenant(slug=f"tenant-{uuid4().hex[:8]}", name="Tenant")
    db.add(tenant)
    db.flush()
    person, actor, now = str(uuid4()), uuid4(), datetime.now(UTC)
    structure = service.create_pay_structure(
        db, tenant_id=tenant.id, code="made_up", name="Made up", currency=road._MONEY
    )
    component = service.create_pay_component(
        db,
        tenant_id=tenant.id,
        command=PayComponentInput(
            component_code="work",
            name="work",
            kind="earning",
            expense_account_ref="made-up",
            liability_account_ref="made-up",
            liability_destination_ref="made-up",
        ),
    )
    revision = service.publish_pay_structure_revision(
        db,
        tenant_id=tenant.id,
        structure_id=structure.id,
        version=1,
        effective_from=date(2030, 1, 1),
        effective_to=None,
        net_payable_account_ref="made-up",
        rules=(
            PayRuleInput(
                component_id=component.id,
                sequence=1,
                calculation_method="input",
                fixed_amount=None,
                rate=None,
                basis_component_ids=(),
                prorates=False,
                settlement_mode="external",
            ),
        ),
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
    db.add(
        ComponentSource(tenant_id=tenant.id, component_code="work", source=Source.HOURS)
    )
    db.add(
        AgreedAmount(
            tenant_id=tenant.id,
            employee_ref=person,
            component_code="work",
            amount=Money(Decimal(10), road._MONEY).amount,
            from_day=date(2030, 1, 1),
        )
    )
    for month, last in ((6, 30), (7, 31)):
        db.add(
            MonthFigures(
                tenant_id=tenant.id,
                employee_ref=person,
                period_start=date(2030, month, 1),
                period_end=date(2030, month, last),
                status="confirmed",
                counted_days=22,
                present_days=Decimal(0),
                absent_days=Decimal(0),
                unpaid_days=Decimal(0),
                hours=Decimal(100),
            )
        )
    db.flush()
    return tenant, person
