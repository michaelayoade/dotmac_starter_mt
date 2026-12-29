"""An order says it was cancelled before its service began, on each road that
cancels, and takes it back. New tests, unrun."""

from __future__ import annotations

from importlib import import_module
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from dotmac_kernel.audit_record import _steps_by_action
from dotmac_sales import definitions
from dotmac_sales.models import SalesOrder, SalesOrderLine
from dotmac_sales.stands import note_cancelled


@pytest.fixture(autouse=True)
def _as_in_a_command() -> Any:
    """The steps run inside their own command, which holds the tables open."""
    with _steps_by_action([SalesOrder.__table__, SalesOrderLine.__table__]):
        yield


def _line(status: str = "open") -> Any:
    return SimpleNamespace(id=uuid4(), status=status, order_id=None)


def _order(status: str, *lines: Any) -> Any:
    return SimpleNamespace(
        id=uuid4(),
        status=status,
        held_by=None,
        lines=list(lines),
        cancelled_before_service=False,
        tenant_id=uuid4(),
        lead_id=uuid4(),
    )


def _db(lead: Any, *others: bool) -> Any:
    return SimpleNamespace(
        get=lambda _model, _key, **_k: lead,
        scalars=lambda _query: list(others),
        flush=lambda: None,
    )


def _lead() -> Any:
    return SimpleNamespace(cancelled_before_service=False)


@pytest.fixture
def ctx(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(definitions, "LINE_CHARGED", [])
    monkeypatch.setattr(definitions, "let_go", lambda *a: None)
    monkeypatch.setattr(definitions, "_cancel_right", lambda _model: "made.up")
    monkeypatch.setattr(definitions, "started", lambda *a: False)
    monkeypatch.setattr(
        definitions.service,
        "KernelOutboxOutput",
        lambda: SimpleNamespace(stage=lambda *a, **k: None),
    )
    return SimpleNamespace(tenant_id=uuid4(), db=_db(_lead()))


@pytest.mark.parametrize(("running", "expected"), [(False, True), (True, False)])
def test_cancelling_an_order(
    ctx: Any, monkeypatch: pytest.MonkeyPatch, running: bool, expected: bool
) -> None:
    first, second = _line(), _line()
    order = _order("confirmed", first, second)
    monkeypatch.setattr(definitions, "_own", lambda *a: order)
    monkeypatch.setattr(
        definitions, "started", lambda _d, _t, line: running and line == first.id
    )
    definitions._cancel(ctx, order.id, "made up", {})
    assert order.cancelled_before_service is expected


def test_an_unpaid_order_that_lapses(ctx: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    order = _order("waiting_payment", _line(), _line("cancelled"))
    monkeypatch.setattr(definitions, "_own", lambda *a: order)
    definitions._lapse(ctx, order.id, "made up", {})
    assert order.cancelled_before_service is True


def test_cancelling_one_line_leaves_the_order_standing(
    ctx: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = _line(), _line()
    order = _order("confirmed", first, second)
    monkeypatch.setattr(definitions, "_own", lambda *a: first)
    ctx.db.scalar = lambda _query: order
    definitions._cancel_line(ctx, first.id, "made up", {})
    assert first.status == "cancelled"
    assert order.cancelled_before_service is False


def test_the_way_back_takes_it_back() -> None:
    order, lead = _order("cancelled", _line("cancelled")), _lead()
    note_cancelled(_db(lead), order)
    assert order.cancelled_before_service and lead.cancelled_before_service
    order.status, order.lines[0].status = "confirmed", "open"
    note_cancelled(_db(lead), order)
    assert not order.cancelled_before_service and not lead.cancelled_before_service


@pytest.mark.parametrize(("others", "expected"), [((True,), True), ((False,), False)])
def test_the_lead_has_it_while_every_order_of_it_has(
    others: tuple[bool, ...], expected: bool
) -> None:
    order, lead = _order("cancelled", _line("cancelled")), _lead()
    note_cancelled(_db(lead, *others), order)
    assert lead.cancelled_before_service is expected


def test_the_app_may_write_what_it_changes_on_a_kept_row() -> None:
    """Orders and enquiries give UPDATE column by column."""
    step = import_module(
        "dotmac_sales.migrations.versions.sa_0026_cancelled_before_service"
    )
    granted = {table: columns.split(", ") for table, columns in step._CHANGED}
    assert granted["sales_orders"] == ["cancelled_before_service"]
    assert {"yes_asked_email", "yes_asked_phone", "yes_asked_at"} <= set(
        granted["lead_enquiries"]
    )
