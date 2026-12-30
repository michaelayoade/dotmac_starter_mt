"""Money taken back holds what hasn't started, and nothing that has."""

from contextlib import nullcontext
from types import SimpleNamespace
from uuid import uuid4

import dotmac_work_orders.definitions  # noqa: F401  the visit's declaration
import pytest
from dotmac_sales.held import line_held
from dotmac_work_orders import sold, wiring
from dotmac_work_orders.held import order_held
from dotmac_work_orders.models import WorkOrder


def _visit(status: str, held: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(),
        tenant_id=uuid4(),
        status=status,
        held_why=held,
        scheduled_start=object(),
        scheduled_end=object(),
        order_line_id=None,
        customer_id=None,
    )


def _set_up(monkeypatch, visit) -> list[str]:
    kept: list[str] = []
    monkeypatch.setattr(sold, "_of_line", lambda *a: [visit])
    monkeypatch.setattr(sold, "acting", lambda *a, **k: nullcontext())
    monkeypatch.setattr(sold, "keep", lambda c, row, what, **k: kept.append(what))
    monkeypatch.setattr(sold, "_was_offered", lambda *a: False)
    monkeypatch.setattr(sold, "told_held", lambda *a: kept.append("told"))
    return kept


_DB = SimpleNamespace(
    refresh=lambda *a, **k: None, flush=lambda: None, connection=lambda: None
)


@pytest.mark.parametrize("status", ["draft", "offered", "scheduled"])
def test_what_has_not_started_is_held_once(monkeypatch, status: str) -> None:
    visit = _visit(status)
    kept = _set_up(monkeypatch, visit)
    for _ in range(2):
        sold.SoldLines().hold(_DB, visit.tenant_id, uuid4())
    assert visit.status == "draft" and visit.held_why == sold.HELD_WHY
    assert kept == ["held", "told"]


@pytest.mark.parametrize(
    "status", ["dispatched", "in_progress", "paused", "completed", "approved"]
)
def test_a_visit_that_has_begun_is_never_stopped(monkeypatch, status: str) -> None:
    visit = _visit(status)
    _set_up(monkeypatch, visit)
    sold.SoldLines().hold(_DB, visit.tenant_id, uuid4())
    assert visit.status == status and visit.held_why is None


def test_paid_again_it_is_free_to_plan(monkeypatch) -> None:
    visit = _visit("draft", sold.HELD_WHY)
    _set_up(monkeypatch, visit)
    for _ in range(2):
        sold.SoldLines().release(_DB, visit.tenant_id, uuid4())
    assert visit.held_why is None and visit.status == "draft"


def test_the_hold_is_a_declared_step_only_the_order_may_follow() -> None:
    step = {a.code: a for a in WorkOrder.__kind__.lifecycle.actions}["put_on_hold"]
    assert tuple(step.follows) == ("order_held",)


@pytest.mark.parametrize("held", [True, False])
def test_planning_asks_the_order_itself(monkeypatch, held: bool) -> None:
    monkeypatch.setattr(wiring, "object_session", lambda row: object())
    monkeypatch.setattr(wiring, "order_held", lambda *a: held)
    row = SimpleNamespace(tenant_id=uuid4(), order_line_id=uuid4(), sold_line_id=None)
    assert bool(wiring._not_held(None, row)) is held


def test_without_anybody_to_ask_nothing_is_held() -> None:
    assert order_held(None, uuid4(), uuid4()) is False


def test_an_order_held_and_paid_again_lets_the_visit_be_planned(
    monkeypatch,
) -> None:
    # `held_by` stays on the order once it was looked at; only its state counts
    order = SimpleNamespace(status="waiting_payment", held_by=uuid4())
    db = SimpleNamespace(scalar=lambda *a: order)
    monkeypatch.setattr(wiring, "object_session", lambda row: db)
    monkeypatch.setattr(wiring, "order_held", line_held)
    row = SimpleNamespace(tenant_id=uuid4(), order_line_id=uuid4(), sold_line_id=None)
    assert wiring._not_held(None, row)
    order.status = "confirmed"
    assert not wiring._not_held(None, row)


@pytest.mark.parametrize(
    ("line", "customer", "chooses", "asked"),
    [
        (uuid4(), uuid4(), True, 1),
        (None, uuid4(), True, 0),
        (uuid4(), None, True, 0),
        (uuid4(), uuid4(), False, 0),
    ],
)
def test_paid_the_sales_own_visit_asks_for_a_time_once(
    monkeypatch, line, customer, chooses: bool, asked: int
) -> None:
    visit = _visit("draft", sold.HELD_WHY)
    visit.order_line_id, visit.customer_id = line, customer
    visit.scheduled_start = None
    _set_up(monkeypatch, visit)
    offered: list[object] = []
    monkeypatch.setattr(sold, "customers_choose", lambda *a: chooses)
    monkeypatch.setattr(sold, "offer_time", lambda _db, row, **k: offered.append(k))
    for _ in range(2):
        sold.SoldLines().release(_DB, visit.tenant_id, uuid4())
    assert offered == [{"cause": "order_paid"}] * asked
