"""Hour rates are set by hand, and a case about oneself stays hidden until it is
opened."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_kernel.models import Base, Party, PartyType, Tenant
from dotmac_kernel.settings_models import DomainSetting
from dotmac_people import planning
from dotmac_people.models import Designation, Employee
from dotmac_people.records import HourRate
from sqlalchemy import create_engine
from sqlalchemy.orm import Session


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_people": None}},
    )
    DomainSetting.__table__.create(engine)  # the company's zone
    Base.metadata.create_all(
        engine,
        tables=[
            table
            for table in Base.metadata.sorted_tables
            if table.schema == "mod_people" or table.name in ("tenants", "parties")
        ],
    )
    with Session(engine) as session:
        yield session
    engine.dispose()


def test_an_hour_costs_the_job_titles_rate_from_its_date(db: Session) -> None:
    tenant = Tenant(slug=f"tenant-{uuid4().hex[:8]}", name="Tenant")
    db.add(tenant)
    db.flush()
    party = Party(
        tenant_id=tenant.id, party_type=PartyType.person, display_name="Test Person"
    )
    title = Designation(tenant_id=tenant.id, code="T1", name="Example title")
    db.add_all([party, title])
    db.flush()
    db.add(
        Employee(
            tenant_id=tenant.id,
            party_id=party.id,
            employee_code="E1",
            designation_id=title.id,
            date_of_joining=date(2020, 1, 6),
            status="ACTIVE",
        )
    )
    db.add(
        HourRate(
            tenant_id=tenant.id,
            designation_id=title.id,
            from_day=date(2026, 2, 1),
            rate=Decimal("10"),
            currency_code="NGN",
        )
    )
    db.flush()

    assert planning.rate_for(db, tenant.id, party.id, date(2026, 1, 31)) is None
    assert planning.rate_for(db, tenant.id, party.id, date(2026, 3, 1)) == (
        Decimal("10"),
        "NGN",
    )
