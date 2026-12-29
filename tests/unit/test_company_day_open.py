"""The open places of the company's day (D-1874, D-1880, D-1881). Written new, not run.

Lagos is one hour ahead of world time: 23:30 on 31 January is 1 February there.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from dotmac_compliance_reporting import events
from dotmac_kernel import display
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_query import (
    company_today,
    company_zone_name,
    field,
    for_company,
    query_dataset,
)
from dotmac_kernel.dataset_totals import report_totals
from dotmac_kernel.datasets import STAFF, ColumnType, DatasetQuery, Use, Viewer
from sqlalchemy.orm import Session

from tests.unit.test_page_types import _Base, _Bill

_LATE = datetime(2030, 1, 31, 23, 30, tzinfo=UTC)


@pytest.fixture(autouse=True)
def _lagos(monkeypatch: pytest.MonkeyPatch) -> None:
    lagos = SimpleNamespace(timezone=display.zone_named("Africa/Lagos"))
    monkeypatch.setattr(display, "load_display", lambda db, tenant: lagos)


def test_a_statement_is_filled_with_the_company_s_day_and_zone() -> None:
    statement = sa.select(company_today(), company_zone_name())
    filled = for_company(statement, None, uuid.uuid4(), _LATE)
    assert set(filled.compile().params.values()) == {date(2030, 2, 1), "Africa/Lagos"}


def test_a_report_s_totals_are_filled_before_they_run() -> None:
    zone = sa.func.coalesce(company_zone_name(), _Bill.unit)
    data = query_dataset(
        code="probe.bills_by_zone",
        label="Bills",
        permission="probe.read",
        model=_Bill,
        organisation=_Bill.tenant_id,
        key="id",
        every_reader_sees_all=True,
        fields=(
            field("id", _Bill.id, "Id"),
            field("zone", zone, "Zone", uses=Use.LIST | Use.FILE),
            field("unit", _Bill.unit, "Currency", uses=Use.LIST | Use.FILE),
            field(
                "total",
                _Bill.total,
                "Total",
                type=ColumnType.MONEY,
                uses=Use.LIST | Use.FILE,
            ),
        ),
        currencies={"total": "unit"},
    )
    engine = sa.create_engine("sqlite://")
    _Base.metadata.create_all(engine)
    mine = uuid.uuid4()
    asked = DatasetQuery(
        Viewer(uuid.uuid4(), lambda right: True, STAFF),
        ("id",),
        {},
        None,
        1,
        road=Use.LIST,
    )
    with Session(engine) as session:
        session.add(_Bill(id=1, tenant_id=mine, unit="XTS", total=Decimal("2")))
        session.flush()
        (line,) = report_totals(
            session,
            TenantScope(mine),
            data,
            asked,
            totals=("total",),
            group_by="zone",
        )
    assert line.group == "Africa/Lagos"


def test_the_duty_of_an_invoice_starts_on_the_company_s_day(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    said: list[date] = []
    monkeypatch.setattr(
        events.calendar, "record_event", lambda db, **given: said.append(given["on"])
    )
    event = SimpleNamespace(
        tenant_id=uuid.uuid4(),
        payload={
            "document_kind": "invoice",
            "document_state": "issued",
            "issued_at": _LATE.isoformat(),
            "invoice_id": "made-up",
        },
    )
    events.invoice_made(event, None)
    assert said == [date(2030, 2, 1)]
