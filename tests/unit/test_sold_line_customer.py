"""D-576: a sold line names a customer account; the project and the visit made
for it name the person behind that account."""

from __future__ import annotations

import uuid
from importlib import import_module
from types import SimpleNamespace

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_projects import customer_link as project_link
from dotmac_projects import sold as project_sold
from dotmac_work_orders import customer_link as visit_link
from dotmac_work_orders import ready
from dotmac_work_orders import sold as visit_sold
from dotmac_work_orders import sold_customer as visit_button

TENANT, ACCOUNT, PERSON = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


class _Accounts:
    def get(self, _model: object, key: uuid.UUID) -> object:
        if key != ACCOUNT:
            return None
        return SimpleNamespace(tenant_id=TENANT, party_id=PERSON)


@pytest.mark.parametrize(
    ("sold", "link"), [(project_sold, project_link), (visit_sold, visit_link)]
)
def test_the_account_of_a_sale_is_read_as_its_person(
    sold: object, link: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sold, "partner", lambda _point: link.person_of)
    db = _Accounts()
    assert sold._person(db, TENANT, str(ACCOUNT)) == PERSON
    assert sold._person(db, TENANT, str(uuid.uuid4())) is None
    assert sold._person(db, uuid.uuid4(), str(ACCOUNT)) is None
    assert sold._person(db, TENANT, None) is None


@pytest.mark.parametrize("sold", [project_sold, visit_sold])
def test_without_customers_nobody_is_guessed(
    sold: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sold, "partner", lambda _point: None)
    assert sold._person(_Accounts(), TENANT, str(ACCOUNT)) is None


@pytest.mark.parametrize("package", ["projects", "work_orders"])
def test_the_button_reads_the_person_of_the_order(package: str) -> None:
    person_of_sale = import_module(f"dotmac_sales.{package}_sale_link").person_of_sale

    class _Db:
        def scalar(self, _question: object) -> object:
            return PERSON

    assert person_of_sale(_Db(), TENANT, uuid.uuid4(), None) == PERSON
    assert person_of_sale(_Db(), TENANT, None, None) is None


@pytest.mark.parametrize("package", ["projects", "work_orders"])
def test_the_button_joins_the_orders_account(package: str) -> None:
    """D-1193: the order names a customer account, in ``customer_ref``."""
    person_of_sale = import_module(f"dotmac_sales.{package}_sale_link").person_of_sale
    asked: list[object] = []

    class _Db:
        def scalar(self, question: object) -> object:
            asked.append(question)
            return PERSON

    person_of_sale(_Db(), TENANT, uuid.uuid4(), None)
    assert "sales_orders.customer_ref = " in str(asked[-1])


def test_a_survey_before_the_installation_starts_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    said: list[object] = []
    monkeypatch.setattr(visit_sold, "partner", lambda _point: lambda *_: "service")
    monkeypatch.setattr(
        ready,
        "enqueue_event",
        stand_in(ready.enqueue_event, lambda *a, **k: said.append(a)),
    )
    survey = SimpleNamespace(
        tenant_id=TENANT,
        order_line_id=None,
        sold_line_id=uuid.uuid4(),
        service_ref=None,
        work_type=None,
    )
    db = SimpleNamespace(flush=lambda: None)
    assert visit_sold.name_service(db, survey)
    assert survey.service_ref == "service" and survey.work_type is None
    # even where somebody set the sort by hand, the marked step decides
    survey.work_type = "installation"
    ready.say_ready(db, survey, checked=True)
    assert said == []


def test_the_button_stands_only_where_a_sale_made_the_visit() -> None:
    assert not visit_button._without({})
    assert visit_button._without({"sold_line_id": uuid.uuid4()})
    assert not visit_button._without(
        {"order_line_id": uuid.uuid4(), "customer_id": PERSON}
    )


@pytest.mark.parametrize(
    ("held", "start", "asked"),
    [(False, None, 1), (True, None, 0), (False, object(), 0)],
)
def test_the_press_asks_for_a_time_as_the_sale_does(
    monkeypatch: pytest.MonkeyPatch, held: bool, start: object, asked: int
) -> None:
    offered: list[object] = []
    monkeypatch.setattr(visit_button, "customers_choose", lambda *_: True)
    monkeypatch.setattr(visit_button, "order_held", lambda *_: held)
    monkeypatch.setattr(
        visit_button, "offer_time", lambda _db, row: offered.append(row)
    )
    row = SimpleNamespace(
        order_line_id=uuid.uuid4(),
        sold_line_id=None,
        status="draft",
        scheduled_start=start,
    )
    ctx = SimpleNamespace(db=None, tenant_id=TENANT)
    visit_button._ask_time(ctx, row)  # type: ignore[arg-type]
    assert len(offered) == asked


def test_a_project_steps_visit_asks_nobody_for_a_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    offered: list[object] = []
    monkeypatch.setattr(visit_button, "customers_choose", lambda *_: True)
    monkeypatch.setattr(visit_button, "order_held", lambda *_: False)
    monkeypatch.setattr(
        visit_button, "offer_time", lambda _db, row: offered.append(row)
    )
    step = SimpleNamespace(
        order_line_id=None,
        sold_line_id=uuid.uuid4(),
        status="draft",
        scheduled_start=None,
    )
    ctx = SimpleNamespace(db=None, tenant_id=TENANT)
    visit_button._ask_time(ctx, step)  # type: ignore[arg-type]
    assert offered == []
