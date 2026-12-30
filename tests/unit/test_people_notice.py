"""Notice of leaving: the last day by the contract, one standing at a time, and
taken over by ending the employment."""

# ruff: noqa: F811  (a fixture imported from the neighbouring test)

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from uuid import uuid4

import pytest
from dotmac_people import work
from dotmac_people.records import EmploymentContract, Ending, Giver
from sqlalchemy.orm import Session

from tests.unit.test_people_leave import _staff, _tenant, db  # noqa: F401


def _today() -> date:
    """The day of a company that has set no time zone: world time."""
    return datetime.now(UTC).date()


def _give(db: Session, tenant, employee, **said):
    return work.give_notice(
        db,
        tenant_id=tenant.id,
        actor=uuid4(),
        employee_id=employee.id,
        given_by=Giver.PERSON,
        how=Ending.RESIGNED,
        given_on=_today(),
        **said,
    )


def test_the_contract_proposes_the_day_and_a_shorter_one_needs_a_reason(
    db: Session,
) -> None:
    tenant = _tenant(db)
    employee, _ = _staff(db, tenant)
    db.add(
        EmploymentContract(
            tenant_id=tenant.id,
            employee_id=employee.id,
            reference="made-up",
            starts_on=employee.date_of_joining,
            notice_days=30,
        )
    )
    db.flush()
    with pytest.raises(work.Refused):
        _give(db, tenant, employee, last_day=_today() + timedelta(days=10))
    row = _give(db, tenant, employee)
    assert row.last_day == _today() + timedelta(days=30)
    with pytest.raises(work.Refused):
        _give(db, tenant, employee)  # one stands already
    work.take_back_notice(db, tenant_id=tenant.id, actor=uuid4(), notice_id=row.id)
    assert row.withdrawn_on == _today()
    with pytest.raises(work.Refused):
        work.take_back_notice(db, tenant_id=tenant.id, actor=uuid4(), notice_id=row.id)


def test_without_notice_days_the_day_is_said(db: Session) -> None:
    tenant = _tenant(db)
    employee, _ = _staff(db, tenant)
    with pytest.raises(work.Refused):
        _give(db, tenant, employee)
