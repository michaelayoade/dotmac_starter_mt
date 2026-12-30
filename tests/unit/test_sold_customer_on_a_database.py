"""The two buttons that add an order's customer, and what a project step's visit
is made with, on rows. An in-memory database. Written new, not run.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_customers.models import CustomerAccount
from dotmac_kernel.models import Party, Tenant
from dotmac_projects import sold_customer as project_button
from dotmac_projects.models import Project
from dotmac_sales import projects_sale_link as project_link
from dotmac_sales import work_orders_sale_link as visit_link
from dotmac_sales.models import SalesOrder, SalesOrderLine
from dotmac_work_orders import field, records
from dotmac_work_orders import sold as visit_sold
from dotmac_work_orders import sold_customer as visit_button
from dotmac_work_orders.models import WorkOrder
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

TENANT, PERSON = uuid.uuid4(), uuid.uuid4()
ORDER, LINE, ACCOUNT = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={
            "schema_translate_map": {
                f"mod_{name}": None
                for name in ("customers", "sales", "projects", "workorders")
            }
        },
    )
    for model in (
        Tenant,
        Party,
        CustomerAccount,
        SalesOrder,
        SalesOrderLine,
        Project,
        WorkOrder,
    ):
        model.__table__.create(engine)
    # no service is kept here, and nobody chooses a time online
    monkeypatch.setattr(visit_sold, "partner", lambda _point: None)
    monkeypatch.setattr(visit_button, "customers_choose", lambda *_: False)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="a", name="A"))
        session.add(
            Party(
                id=PERSON,
                tenant_id=TENANT,
                party_type="person",
                display_name="Made-up person",
            )
        )
        session.add(
            CustomerAccount(
                id=ACCOUNT,
                tenant_id=TENANT,
                party_id=PERSON,
                account_number="C-1",
                display_name="Made-up person",
            )
        )
        session.add(
            SalesOrder(
                id=ORDER,
                tenant_id=TENANT,
                number="SO-1",
                quote_id=uuid.uuid4(),
                customer_ref=ACCOUNT,
                status="confirmed",
                currency="NGN",
                subtotal=Decimal(1),
                discount_amount=Decimal(0),
                tax_total=Decimal(0),
                total=Decimal(1),
            )
        )
        session.add(
            SalesOrderLine(
                id=LINE,
                tenant_id=TENANT,
                order_id=ORDER,
                position=1,
                description="Installation",
                quantity=Decimal(1),
                unit_price=Decimal(1),
                discount_amount=Decimal(0),
                tax_amount=Decimal(0),
                amount=Decimal(1),
            )
        )
        session.flush()
        yield session
    engine.dispose()


def _visit(db: Session, **given: object) -> WorkOrder:
    row = WorkOrder(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        public_id=uuid.uuid4().hex[:10],
        title="Visit",
        status="draft",
        priority="normal",
        **given,
    )
    db.add(row)
    db.flush()
    return row


def test_the_visits_button_adds_the_orders_person(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(visit_button, "partner", lambda _p: visit_link.person_of_sale)
    row = _visit(db, order_line_id=LINE, order_id=ORDER)
    ctx: Any = SimpleNamespace(db=db, tenant_id=TENANT)
    visit_button._add(ctx, row.id, {})
    assert row.customer_id == PERSON


def test_the_projects_button_adds_the_orders_person(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        project_button, "partner", lambda _p: project_link.person_of_sale
    )
    row = Project(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        code="P-1",
        name="Install",
        status="planned",
        priority="normal",
        order_id=ORDER,
        order_line_id=LINE,
    )
    db.add(row)
    db.flush()
    ctx: Any = SimpleNamespace(db=db, tenant_id=TENANT)
    project_button._add(ctx, row.id, {})
    assert row.customer_id == PERSON


def test_a_steps_visit_is_made_with_its_customer_and_place(db: Session) -> None:
    was = list(field._PLACE)
    field.bind_place(lambda _db, _row: field.Place(address="1 Made-up Road"))
    try:
        records.visit_asked(
            SimpleNamespace(
                tenant_id=TENANT,
                payload={
                    "task_id": str(uuid.uuid4()),
                    "project_id": str(uuid.uuid4()),
                    "order_line_id": str(LINE),
                    "customer_id": str(PERSON),
                    "title": "Survey",
                },
            ),
            db,
        )
    finally:
        field._PLACE[:] = was
    row = db.scalars(select(WorkOrder)).one()
    assert (row.customer_id, row.address) == (PERSON, "1 Made-up Road")
    assert row.sold_line_id == LINE and row.work_type is None
