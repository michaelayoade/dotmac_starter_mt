"""Our kinds of complaint under the regulator's categories (J64).

Written from the rules: nothing is dropped, a version in force on the period's
first day, and what a filed return used is never changed.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_compliance_reporting import regulator_categories as categories
from dotmac_compliance_reporting.models import (
    DutyPeriod,
    RegulatorCategory,
    ReportingObligation,
    SentFile,
)
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.models import Base, Tenant
from sqlalchemy import create_engine
from sqlalchemy.orm import Session


def part(value, figure, number=1):
    return SimpleNamespace(
        value=value, figure=None if figure is None else Decimal(figure), number=number
    )


def test_counts_of_one_category_are_added_and_the_rest_is_named():
    found = categories.filed_as(
        {"slow": "Quality", "drops": "Quality"},
        [part("Slow", 2), part("Drops", 3), part("Billing", 4), part("", 1)],
        "count",
    )
    assert found == [
        ("Quality", Decimal(5), ()),
        (categories.NOT_MAPPED, Decimal(5), ("Billing", "not said")),
    ]


def test_an_average_is_weighted_by_its_lines():
    found = categories.filed_as(
        {"slow": "Quality", "drops": "Quality"},
        [part("Slow", 1, 3), part("Drops", 5, 1)],
        "average",
    )
    assert found == [("Quality", Decimal("2.00"), ())]


@pytest.fixture
def db():
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_compliance": None}},
    )
    Base.metadata.create_all(
        engine,
        tables=[
            Tenant.__table__,
            *(
                m.__table__
                for m in (RegulatorCategory, ReportingObligation, DutyPeriod, SentFile)
            ),
        ],
    )
    with Session(engine, expire_on_commit=False) as session:
        yield session


def context(db, tenant):
    return SimpleNamespace(db=db, tenant_id=tenant)


def add(db, tenant, day, ours="Slow", theirs="Quality"):
    record_id = uuid4()
    categories.add(
        context(db, tenant),
        record_id,
        {"from_day": day, "ours": ours, "theirs": theirs},
    )
    return record_id


def filed(db, tenant, start):
    duty = ReportingObligation(
        id=uuid4(),
        tenant_id=tenant,
        code="example",
        jurisdiction="Example",
        title="Example return",
        file_data=categories.DATA_CODE,
    )
    db.add(duty)
    db.flush()
    db.add(
        DutyPeriod(
            id=uuid4(),
            tenant_id=tenant,
            obligation_id=duty.id,
            period_start=start,
            period_end=start,
            due_on=start,
            status="done",
        )
    )
    db.flush()


def test_the_version_is_the_one_in_force_on_the_day(db):
    tenant = uuid4()
    add(db, tenant, date(2030, 1, 1))
    add(db, tenant, date(2030, 4, 1), theirs="Service")
    assert categories.in_force(db, tenant, date(2030, 3, 31)) == {"slow": "Quality"}
    assert categories.in_force(db, tenant, date(2030, 4, 1)) == {"slow": "Service"}


def test_what_a_filed_return_used_is_never_changed(db):
    tenant = uuid4()
    used = add(db, tenant, date(2030, 1, 1))
    filed(db, tenant, date(2030, 2, 1))
    with pytest.raises(ConflictError):
        categories.change(context(db, tenant), used, {"theirs": "Other"})
    with pytest.raises(ConflictError):
        add(db, tenant, date(2030, 2, 1), ours="Drops")
    add(db, tenant, date(2030, 3, 1), theirs="Service")


def test_one_category_a_kind_from_a_day(db):
    tenant = uuid4()
    add(db, tenant, date(2030, 1, 1))
    with pytest.raises(ConflictError):
        add(db, tenant, date(2030, 1, 1), ours="slow ", theirs="Other")
